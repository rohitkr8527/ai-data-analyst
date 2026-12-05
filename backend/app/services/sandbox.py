"""Host side of a one-shot Docker worker. The only data channel is stdin/stdout."""
import json
import math
import subprocess
import time
from threading import Thread
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.schemas import Cell, ComparePeriods, DecomposeRevenue, Evidence, RunPython


IMAGE = "analyst-worker:local"
MAX_OUTPUT = 65536


class SandboxUnavailable(Exception):
    """The isolation runtime is unavailable."""


class SandboxError(Exception):
    """The calculation failed or its output exceeded the contract."""


class WorkerResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    columns: list[str] = Field(min_length=1, max_length=24)
    rows: list[list[Cell]] = Field(max_length=200)

    @model_validator(mode="after")
    def rectangular(self):
        if len(set(self.columns)) != len(self.columns) or any(not c or len(c) > 100 for c in self.columns):
            raise ValueError("Supply short, distinct column names.")
        for row in self.rows:
            if len(row) != len(self.columns):
                raise ValueError("Invalid row width.")
            if any(isinstance(v, str) and len(v) > 300 or isinstance(v, float) and not math.isfinite(v) for v in row):
                raise ValueError("Invalid result cell.")
        return self


def exchange(command, payload, timeout):
    """Bound the CLI pipes even if the worker writes continuously or never reads stdin."""
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as process:
        output = bytearray()

        def read():
            output.extend(process.stdout.read(MAX_OUTPUT + 1))
            if len(output) > MAX_OUTPUT:
                process.kill()

        def write():
            try:
                with process.stdin:
                    process.stdin.write(payload)
            except (BrokenPipeError, OSError):
                pass  # The worker exited before consuming all input.

        reader, writer = Thread(target=read), Thread(target=write)
        reader.start()
        writer.start()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            raise SandboxError("The Python calculation timed out.") from exc
        finally:
            process.wait()
            reader.join()
            writer.join()
        if len(output) > MAX_OUTPUT:
            raise SandboxError("The worker exceeded its output limit.")
        if process.returncode:
            detail = output.decode(errors="replace").strip().splitlines()
            raise SandboxError(detail[-1][:400] if detail else "The worker exited without a result.")
        return bytes(output)


def run_python(spec: RunPython | ComparePeriods, inputs: dict[str, Evidence], result_id: str, timeout: float) -> Evidence:
    start = time.monotonic()
    name = "analyst-" + uuid4().hex
    if isinstance(spec, RunPython):
        operation = {"code": spec.code}
        title = spec.title
    else:
        title = "Revenue decomposition" if isinstance(spec, DecomposeRevenue) else "Period comparison"
        operation = {"calculation": title, "arguments": spec.model_dump()}
    payload = json.dumps({**operation, "datasets": {
        key: {"columns": item.columns, "data": item.rows} for key, item in inputs.items()
    }}, allow_nan=False).encode()
    command = ["docker", "create", "--pull=never", "--name", name, "--interactive", "--rm",
               "--network=none", "--read-only", "--user=65534:65534", "--cap-drop=ALL",
               "--security-opt=no-new-privileges", "--memory=512m", "--memory-swap=512m",
               "--cpus=1", "--pids-limit=32", "--log-driver=none",
               "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m", IMAGE]
    try:
        created = subprocess.run(command, capture_output=True, timeout=min(10, timeout))
        if created.returncode:
            raise SandboxUnavailable("Start Docker and build the analyst-worker:local image.")
        remaining = timeout - (time.monotonic() - start)
        if remaining <= 0:
            raise SandboxError("The calculation reached its time limit.")
        output = exchange(["docker", "start", "--attach", "--interactive", name], payload, min(12, remaining))
        try:
            table = WorkerResult.model_validate_json(output)
        except ValidationError as exc:
            raise SandboxError("Return one bounded DataFrame; avoid printing.") from exc
        return Evidence(id=result_id, title=title, code=operation.get("code"),
                        calculation=operation.get("calculation"), sources=list(inputs),
                        columns=table.columns, rows=table.rows,
                        duration_ms=round(1000 * (time.monotonic() - start)))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SandboxUnavailable("The Docker CLI or Linux engine is unavailable.") from exc
    finally:
        # Auto-removal covers normal exit; a timed-out attached CLI can leave the container running.
        try:
            subprocess.run(["docker", "rm", "--force", name], capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
