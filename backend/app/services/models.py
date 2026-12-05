"""OpenAI Chat Completions client for typed, role-scoped tool calls."""
import json
import math
import time

import httpx
from pydantic import BaseModel

from app.config import OPENAI_URL
from app.exceptions import AppError

MAX_RETRY_WAIT = 40


class OpenAIModel:
    def __init__(self, client: httpx.Client, key: str, model: str):
        self.client = client
        self.key = key
        self.model = model

    def decide(self, instructions: str, context: dict, actions: dict[str, type[BaseModel]],
               timeout: float) -> tuple[BaseModel, int]:
        messages = [
            {"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False, separators=(",", ":"))},
        ]
        tools = [
            {"type": "function", "function": {
                "name": name, "description": schema.__doc__, "parameters": schema.model_json_schema(),
            }}
            for name, schema in actions.items()
        ]
        parameters: dict = {"tools": tools, "tool_choice": "required", "parallel_tool_calls": False}
        if self.model.startswith("gpt-6"):
            parameters["reasoning_effort"] = "none"
        completion_budget = 2048
        deadline = time.monotonic() + timeout
        try:
            for attempt in range(2):
                response = self.client.post(
                    OPENAI_URL,
                    headers={"Authorization": f"Bearer {self.key}"},
                    json={
                        "model": self.model, "messages": messages, **parameters,
                        "max_completion_tokens": completion_budget,
                    },
                    timeout=min(max(deadline - time.monotonic(), 0.01), 20),
                )
                if response.status_code == 400 and attempt == 0 and deadline - time.monotonic() > 1:
                    if self._error_code(response) in ("tool_use_failed", "json_validate_failed"):
                        completion_budget = max(completion_budget, 2048)
                        continue
                if response.status_code == 503 and attempt == 0 and deadline - time.monotonic() > 3:
                    time.sleep(2)
                    continue
                if response.status_code != 429:
                    break
                header = response.headers.get("retry-after", "").strip()
                try:
                    delay = math.ceil(float(header)) if header and len(header) < 10 else None
                except ValueError:
                    delay = None
                if delay is not None and delay < 0:
                    delay = None
                if (attempt == 0 and delay is not None and delay <= MAX_RETRY_WAIT
                        and delay + 1 < deadline - time.monotonic()):
                    time.sleep(delay)
                    continue
                wait = f" Try again in {delay} seconds." if delay is not None else " Try again shortly."
                raise AppError("OpenAI rate limit reached." + wait, 429)
            if response.status_code in (401, 403):
                raise AppError("OpenAI rejected the API key or model permissions. Check .env.")
            if response.status_code in (400, 404):
                code = self._error_code(response)
                suffix = f" ({code})" if code else ""
                raise AppError(f"OpenAI could not run this tool request{suffix}. Check the configured models.", 502)
            response.raise_for_status()
            body = response.json()
            call = body["choices"][0]["message"]["tool_calls"][0]
            function = call["function"]
            action = actions[function["name"]].model_validate_json(function["arguments"])
            tokens = int((body.get("usage") or {}).get("total_tokens") or 0)
            return action, tokens
        except httpx.TimeoutException as exc:
            raise AppError("OpenAI timed out. Try again with a narrower question.", 504) from exc
        except (httpx.HTTPError, ValueError, IndexError, KeyError, TypeError, AttributeError) as exc:
            raise AppError("OpenAI returned an unavailable or invalid response. Try again.", 502) from exc

    @staticmethod
    def _error_code(response: httpx.Response):
        try:
            body = response.json()
            err = body.get("error") if isinstance(body, dict) else None
            return err.get("code") if isinstance(err, dict) else None
        except ValueError:
            return None
