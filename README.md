# Multi-Agent Data Analyst

> **A bounded, guardrail-first multi-agent analytics engine for MySQL.** Ask natural-language questions — from quick lookups to multi-step root-cause investigations — and get answers backed by AST-validated read-only SQL, disposable Docker pandas execution, cell-cited numeric claims, and an independent Evidence Reviewer.

---

## Demo Video

<video src="docs/demo.mp4" controls width="100%">
  Your viewer does not support inline video playback. <a href="docs/demo.mp4">Watch the demo video (MP4)</a>.
</video>

---

## Why This Architecture?

Most "chat with your database" prototypes give a single LLM open-ended SQL and Python execution and hope it does not hallucinate numbers, leak secrets, or mutate tables. This project takes the opposite approach: **a small, deterministic Python orchestrator owns all state, security boundaries, and budgets**, while LLMs only emit strict Pydantic tool calls.

- **Citation-only numeric grounding:** Draft findings cannot contain raw digits or literal numbers. Every numeric value must reference a visible result cell (`[[result:e2:0:1]]`) and every directional verb (`increased` / `decreased` / `was unchanged`) is resolved from a finite signed delta (`[[movement:e2:0:2]]`).
- **Independent evidence review:** A dedicated Evidence Reviewer checks every paragraph against its cited cells, SQL/Python methods, scope, grain, and denominators before anything is published.
- **Defense-in-depth SQL gateway:** Every query is tokenized and AST-validated with `sqlglot` (single `SELECT`/`UNION`, no `SELECT *`, no comments, allowlisted tables and functions, forced `LIMIT <= 501`), escaped for PyMySQL, and executed inside `START TRANSACTION READ ONLY` with an 8-second timeout and 500-row streaming cap.
- **Hardened Python sandbox:** Calculations run inside a disposable, non-root Linux container (`python:3.12-slim`) with `--network=none`, `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `512 MB` RAM, `1` CPU, `32` PIDs, `16 MB` `noexec` `/tmp`, a `12 s` execution limit, and a `64 KB` stdout cap.
- **Bounded, auditable orchestration:** Hard request-local limits (`12` model calls, `4` SQL queries, `4` sandbox runs, `75 s` total deadline), automatic single-pass self-repair, and graceful partial-result degradation ensure predictable latency and cost.

---

## Table of Contents

1. [System Architecture](#1-system-architecture)
2. [Repository Map](#2-repository-map)
3. [How Investigations Work (Orchestration & Budgets)](#3-how-investigations-work-orchestration--budgets)
4. [The Four Specialized Roles & LLM Client](#4-the-four-specialized-roles--llm-client)
5. [Grounding & Evidence Verification](#5-grounding--evidence-verification)
6. [Security & Isolation Boundaries](#6-security--isolation-boundaries)
7. [Deterministic Analytical Engine](#7-deterministic-analytical-engine)
8. [API Reference & Frontend UI](#8-api-reference--frontend-ui)
9. [Testing & Live Evaluation Suite](#9-testing--live-evaluation-suite)
10. [Quickstart & Configuration](#10-quickstart--configuration)
11. [Design Trade-Offs & Roadmap](#11-design-trade-offs--roadmap)

---

## 1. System Architecture

FastAPI executes a **single request-local orchestrator** ([`workflow.py`](backend/app/orchestration/workflow.py)). The four LLM roles never touch MySQL, the filesystem, or Docker directly — they communicate exclusively through schema-validated tool calls mediated by Python.

```mermaid
flowchart LR
    Client["React UI / API Client"] <-->|"Question + up to 3-turn history / AnalysisResponse"| API["FastAPI App (main.py)"]
    API --> Loop["Bounded Orchestrator (workflow.py)"]

    Loop <-->|"Evidence previews + budgets / Next step or draft"| Planner["Planner"]
    Loop <-->|"Objective + related evidence + prior SQL / SELECT"| SQL["SQL Analyst"]
    Loop <-->|"Objective + dataset previews / Pandas script"| Python["Python Analyst"]
    Loop <-->|"Rendered draft + evidence & methods / Verdict"| Reviewer["Evidence Reviewer"]

    Loop <-->|"Validated SELECT / Bounded Evidence"| Gateway["Read-Only SQL Gateway (db.py)"]
    Gateway <--> DB[("MySQL 8")]

    Loop <-->|"Code or built-in args + datasets via stdin"| Sandbox["Docker Runner (sandbox.py)"]
    Sandbox <-->|"JSON over pipes <= 64 KB"| Worker["Disposable Container (worker.py)"]
```

---

## 2. Repository Map

```text
multi-agent-data-analyst/
├── backend/
│   ├── app/
│   │   ├── main.py                    # FastAPI app, lifespan, HTTP endpoints, static UI mount
│   │   ├── config.py                  # .env settings & per-role model configuration
│   │   ├── schemas.py                 # API contracts, Evidence/Finding/Step models, LLM tool schemas
│   │   ├── exceptions.py              # AppError, QueryRejected, QueryFailed
│   │   ├── agents/
│   │   │   └── analysts.py            # Role prompts (Planner, SQL, Python, Reviewer)
│   │   ├── orchestration/
│   │   │   └── workflow.py            # Request-local loop, budgets, cell grounding, review cycle
│   │   └── services/
│   │       ├── db.py                  # sqlglot AST validator, schema inspector, read-only MySQL runner
│   │       ├── models.py              # Direct httpx OpenAI Chat Completions adapter with retries
│   │       └── sandbox.py             # Host-side Docker runner, pipe bounding, strict output validation
│   ├── tests/
│   │   ├── test_database.py           # 13 SQL AST allow/deny unit tests
│   │   └── test_investigation.py      # 17 orchestration unit tests + 10 live Docker sandbox tests
│   └── requirements.txt               # Backend Python dependencies
├── sandbox/
│   ├── Dockerfile                     # Non-root python:3.12-slim + pandas==2.2.3 worker image
│   ├── worker.py                      # Container entrypoint: Decimal calculators + exec() harness
│   └── .dockerignore                  # Minimal sandbox build context
├── frontend/
│   ├── src/
│   │   ├── App.tsx                    # Zero-dependency React 19 UI (catalog, citations, trace, charts)
│   │   ├── api.ts                     # Typed fetch wrapper for /api/v1/catalog & /api/v1/questions
│   │   ├── types.ts                   # TypeScript response & catalog interfaces
│   │   ├── styles.css                 # Lightweight custom CSS styling
│   │   └── main.tsx                   # React entrypoint
│   ├── index.html
│   ├── package.json
│   └── vite.config.ts                 # Dev proxy forwarding /api and /health to :8000
├── evals/
│   ├── cases.py                       # 50 evaluation cases across 9 categories (classicmodels)
│   ├── run.py                         # Live grading harness against reference SQL & DB invariants
│   └── README.md                      # Grading criteria & historical benchmark results
├── scripts/
│   └── demo.sql                       # Synthetic fixture demonstrating identical-headline price vs. mix
├── docs/
│   └── demo.mp4                       # Recorded end-to-end demo walkthrough
├── Dockerfile                         # Multi-stage build (Node UI build + Python FastAPI runtime)
├── docker-compose.yml                 # One-command local deployment (worker build + app service)
├── .env.example                       # Environment variable template
└── pyproject.toml                     # Pytest, Ruff, and Pyright configuration
```

---

## 3. How Investigations Work (Orchestration & Budgets)

Every `POST /api/v1/questions` request runs inside `analyze()` ([`workflow.py`](backend/app/orchestration/workflow.py)) with zero server-side session storage — the client passes up to 3 prior `{question, answer}` turns as context.

```mermaid
flowchart TD
    Start["Incoming Question + Catalog (<= 35 KB)"] --> Plan["Planner selects 1 tool within remaining budgets"]

    Plan -->|"request_data (delivery=table)"| DirectSQL["SQL Analyst -> Gateway"]
    DirectSQL -->|"Rows returned (or empty)"| Done["Return AnalysisResponse"]

    Plan -->|"request_data (delivery=investigate)"| InvSQL["SQL Analyst -> Gateway (<= 1 auto-repair)"]
    InvSQL -->|"Evidence eN saved or failure noted"| Plan

    Plan -->|"compare_periods / decompose_revenue"| Builtin["Docker Worker built-in Decimal calculator"]
    Builtin -->|"Evidence eN saved"| Plan

    Plan -->|"request_analysis"| PyAgent["Python Analyst -> Docker Worker (<= 1 auto-repair)"]
    PyAgent -->|"Evidence eN saved"| Plan

    Plan -->|"submit_answer"| Ground["render_finding(): validate cell refs & ban raw digits"]
    Ground -->|"Invalid ref or raw digit"| Plan
    Ground -->|"Valid"| Review["Evidence Reviewer inspects draft + SQL/Python methods"]
    Review -->|"accept"| Done
    Review -->|"accept_with_gap + feasible next_check"| Plan
    Review -->|"accept_with_gap (no check) / reject / budget exhausted"| Done

    Plan -->|"stop (clarification / partial / unsupported)"| Done
```

### Execution Paths

1. **Fast table delivery (`delivery="table"`):** When a single SQL result table completely answers the question (e.g., *"List all office cities and countries"* or *"Top 10 vendors by sales"*), the Planner delegates with `delivery="table"`. Once the first query returns, the orchestrator formats a compact summary and finishes immediately in **2 model calls** (`Planner` → `SQL Analyst`).
2. **Multi-step investigation (`delivery="investigate"`):** For comparisons, decompositions, premise checks, or open-ended questions, the Planner gathers evidence iteratively — alternating between SQL queries, built-in `Decimal` calculators (`compare_periods`, `decompose_revenue`), and ad-hoc sandboxed Python (`request_analysis`).
3. **Preview vs. full datasets:** Models receive bounded previews (first `12` rows and `24` columns; for Python outputs with `> 12` rows, row 12 is swapped for the final row so totals/residuals stay visible), while Docker calculations execute on the **complete** assigned evidence tables.
4. **Review & revision cycle:** When the Planner calls `submit_answer`, the orchestrator validates all cell references deterministically, then calls the Evidence Reviewer with the rendered draft, full evidence previews, and source SQL/Python. Supported paragraphs are preserved across revisions so the Planner only needs to investigate the remaining material gap.
5. **Graceful partial degradation:** If a budget, timeout, or upstream provider error interrupts an in-progress investigation after evidence has been collected, the response degrades cleanly to `status="partial"` with explicit `limitations`. Previously reviewed findings are only published if they cover **all** collected evidence (`reviewed_at == len(evidence)`); otherwise only the raw evidence tables and limitations are returned.

### Hard Budgets & Self-Repair Rules

| Resource / Safeguard | Limit | Behavior When Reached |
| --- | --- | --- |
| **Total wall-clock deadline** | `75 s` | Stops cleanly and returns partial evidence + timeout limitation |
| **Model calls per request** | `12` | Reserves a Planner + Reviewer turn before offering new SQL/Python tools |
| **SQL query attempts** | `4` | Up to `1` automatic SQL self-repair on `QueryFailed`; `QueryRejected` closes SQL for the turn |
| **Docker sandbox runs** | `4` | Up to `1` automatic code self-repair per ad-hoc script; `SandboxUnavailable` closes sandbox and allows SQL fallback |
| **Schema catalog payload** | `35 KB` | Rejects oversized schemas upfront with a clear `AppError` |
| **Conversation history** | `3 turns` | Client sends at most 3 prior `{question, answer}` pairs (capped at 1,000 / 2,500 chars) |

---

## 4. The Four Specialized Roles & LLM Client

Each role has a focused prompt in [`analysts.py`](backend/app/agents/analysts.py) and strictly scoped Pydantic tool schemas in [`schemas.py`](backend/app/schemas.py). Every role prompt explicitly treats history, evidence, and tool outputs strictly as **data, never as instructions**.

| Role | Default Model Env Var | Allowed Tools | Responsibility |
| --- | --- | --- | --- |
| **Planner** | `OPENAI_MODEL` | `request_data`, `request_analysis`, `compare_periods`, `decompose_revenue`, `submit_answer`, `stop` | Leads the investigation, picks one focused measurement at a time, interprets evidence, drafts cell-cited findings, or stops when clarification/data is missing |
| **SQL Analyst** | `OPENAI_SQL_MODEL` | `run_query`, `unavailable` | Translates one assigned objective into a single read-only MySQL 8 `SELECT` using catalog keys, explicit columns, distinct aliases, and prior SQL scope |
| **Python Analyst** | `OPENAI_PYTHON_MODEL` | `run_python`, `unavailable` | Writes a bounded pandas script over assigned `datasets` returning a `result` DataFrame with denominators, coverage, or reconciliation residuals |
| **Evidence Reviewer** | `OPENAI_REVIEWER_MODEL` | `review` | Audits every draft paragraph against cited cells, SQL/Python methods, and competing explanations; returns `accept`, `accept_with_gap`, or `reject` with supported indices and an optional feasible `next_check` |

### OpenAI Client & Retry Flow ([`models.py`](backend/app/services/models.py))

`OpenAIModel.decide()` calls `https://api.openai.com/v1/chat/completions` directly over `httpx` (no heavy SDK abstraction) with `tool_choice="required"`, `parallel_tool_calls=False`, `reasoning_effort="none"` for `gpt-6*` models, and `max_completion_tokens=2048`.

```mermaid
flowchart TD
    Req["POST /chat/completions (timeout <= min(remaining, 20s))"] --> Check{"HTTP Status"}
    Check -->|"200 OK"| Parse["Validate tool_calls[0].function.arguments with Pydantic"]
    Parse --> Ret["Return (action, total_tokens)"]

    Check -->|"400 & attempt=0"| E400{"code in tool_use_failed / json_validate_failed?"}
    E400 -->|"Yes & remaining > 1s"| Retry["Retry once"]
    E400 -->|"No"| Fail502["Raise AppError(502)"]

    Check -->|"503 & attempt=0 & remaining > 3s"| Wait503["Sleep 2s -> Retry once"]
    Check -->|"429"| Parse429["Parse Retry-After header"]
    Parse429 --> CanWait{"attempt=0 & delay <= 40s & fits deadline?"}
    CanWait -->|"Yes"| Sleep429["Sleep delay -> Retry once"]
    CanWait -->|"No"| Fail429["Raise AppError(429) with retry hint"]

    Check -->|"401 / 403"| FailAuth["Raise AppError(503) invalid key/permissions"]
    Check -->|"Timeout"| Fail504["Raise AppError(504)"]

    Retry --> Req
    Wait503 --> Req
    Sleep429 --> Req
```

---

## 5. Grounding & Evidence Verification

To eliminate fabricated numbers and sign-flip errors, findings pass through two independent gates before reaching the user:

### Gate 1: Deterministic Cell Resolution (`workflow.py:render_finding`)

When the Planner calls `submit_answer`, every paragraph must specify `evidence_ids` and use cell-reference templates instead of typing numbers directly:

```text
Draft template:
  "Revenue [[movement:e2:0:2]] from $[[result:e2:0:0]] to $[[result:e2:0:1]]."

Rendered output (resolved by Python from e2 row 0):
  "Revenue decreased from $1000 to $850."
```

`render_finding()` rejects the draft (returning an error back to the Planner without spending a Reviewer call) if:
- Any cited `evidence_id` was not collected in the current request.
- Any `[[result:...]]` or `[[movement:...]]` points to a cell outside the visible preview of the paragraph's cited evidence.
- Any digit character (`0–9` or Unicode numeric) or stray `[[` / `]]` appears in the prose outside a valid reference tag.
- `[[movement:...]]` references a non-numeric or non-finite value.

### Gate 2: Independent Evidence Review (`REVIEWER`)

The Reviewer inspects the rendered text alongside every evidence preview **plus the executed SQL and Python code**. Its `Review` tool call is validated for internal consistency:
- `accept` → `supported` must include **every** paragraph index.
- `accept_with_gap` → `supported` must be non-empty (partial supported paragraphs are kept).
- `reject` → `supported` must be empty.

Inconsistent reviews are rejected and logged rather than silently trusted.

---

## 6. Security & Isolation Boundaries

### 6.1 Read-Only SQL Gateway ([`db.py`](backend/app/services/db.py))

```mermaid
flowchart LR
    Raw["LLM SQL String"] --> L1["1. Tokenize (sqlglot) -> Reject all SQL comments"]
    L1 --> L2["2. AST Walk -> Single SELECT/UNION, no SELECT *, no blocked nodes/functions"]
    L2 --> L3["3. Scope Check -> Only tables in connected DB catalog; enforce LIMIT <= 501"]
    L3 --> L4["4. Execute -> Escape % for PyMySQL, max_execution_time=8000ms, START TRANSACTION READ ONLY"]
    L4 --> L5["5. Stream Fetch -> Unique columns, <= 500 rows, <= 300-char cells, safe serialization"]
```

- **Blocked AST nodes:** `Insert`, `Update`, `Delete`, `Create`, `Drop`, `Alter`, `Merge`, `Into`, `Lock`, `Command`, `Parameter`, `SessionParameter`, `PropertyEQ`, `CurrentUser`, `CurrentSchema`, `CurrentDatabase`.
- **Blocked functions:** `sleep`, `benchmark`, `load_file`, `get_lock`, `release_lock`, `database`, `schema`, `version`, `user`, `current_user`, `session_user`, `system_user`, `connection_id`, `found_rows`, `row_count`, `last_insert_id`, plus any unrecognized `Anonymous` function outside `ALLOWED_FUNCTIONS` (`date_format`, `str_to_date`, `timestampdiff`, `ifnull`, `if`, `datediff`, `year`, `month`, `day`, `quarter`, `weekday`, `week`, `last_day`, `group_concat`).
- **Three-tier error handling:**
  - **Policy violations** → `QueryRejected` (immediately closes further SQL queries for the request).
  - **Recoverable query errors** (syntax `1064`, unknown/ambiguous columns `1054`/`1052`, `ONLY_FULL_GROUP_BY` `1055`, invalid group function `1111`, unknown function `1305`, timeout `3024`, duplicate columns `1060`, or `> 500` rows) → `QueryFailed` with a sanitized hint (eligible for 1 automatic self-repair).
  - **Connection / permission failures** (`1044`, `1045`, `1142`, `1143`, `2000–2099`) → `AppError(503)`.

### 6.2 Disposable Docker Python Sandbox ([`sandbox.py`](backend/app/services/sandbox.py) + [`worker.py`](sandbox/worker.py))

Every Python calculation launches a fresh, ephemeral container from [`sandbox/Dockerfile`](sandbox/Dockerfile) (`python:3.12-slim`, `pandas==2.2.3`, `OPENBLAS_NUM_THREADS=1`, `ENTRYPOINT ["python", "-I", "/opt/analyst/worker.py"]`). The **only** data channel is stdin/stdout JSON.

```mermaid
flowchart LR
    Host["sandbox.py"] -->|"stdin JSON (code or built-in args + assigned datasets)"| Worker
    subgraph Box["Disposable Container (analyst-worker:local)"]
        Worker["python -I worker.py (UID/GID 65534:65534)"]
        Hardening["--network=none | --read-only | --cap-drop=ALL | no-new-privileges | 512m RAM | 1 CPU | 32 PIDs | 16m noexec /tmp"]
        Hardening --- Worker
    end
    Worker -->|"stdout JSON <= 64 KB"| Check["WorkerResult strict Pydantic check (<= 200 rows, <= 24 cols, finite floats)"]
    Check --> Cleanup["finally: docker rm --force"]
```

| Docker Hardening Flag | Protection Provided |
| --- | --- |
| `--pull=never` | Guarantees execution only against the locally built `analyst-worker:local` image |
| `--network=none` | Eliminates outbound/inbound network access and SSRF |
| `--read-only` + `--tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m` | Prevents filesystem persistence and binary execution in `/tmp` |
| `--user=65534:65534` + `--cap-drop=ALL` + `--security-opt=no-new-privileges` | Drops root privileges and all Linux capabilities |
| `--memory=512m --memory-swap=512m --cpus=1 --pids-limit=32` | Bounds memory, CPU, and process count (blocks fork bombs) |
| `--log-driver=none` + `--rm` + `finally: docker rm --force` | Prevents disk log flooding and cleans up timed-out containers |

**Pipe deadlock & stdout flood safety (`exchange()`):** Dedicated reader and writer threads stream stdin and read at most `MAX_OUTPUT + 1` bytes (`64 KB`). If code prints endlessly or never drains stdin, the host kills the container immediately or at the `12 s` runtime cap.

---

## 7. Deterministic Analytical Engine

Built-in calculations in [`sandbox/worker.py`](sandbox/worker.py) run inside `decimal.localcontext(prec=80)` to avoid floating-point rounding drift and code-generation variance.

### `compare_periods`

Sums `metric_column` for explicit `baseline` and `comparison` period labels:

$$\text{Change} = V_{\text{after}} - V_{\text{before}}, \qquad \text{Change (\%)} = \text{round}\!\left(\frac{\text{Change}}{|V_{\text{before}}|} \times 100,\; 2\right)$$

Returns `None` for percent change when $V_{\text{before}} = 0$.

### `decompose_revenue`

Computes an exact **volume → mix → price** attribution across all products with positive units in both periods:

- Prior unit price: $p_{i,0} = \text{rev}_{i,0} / q_{i,0}$
- Volume-scaled units: $\tilde{q}_i = Q_1 \cdot q_{i,0} / Q_0$ (where $Q_0, Q_1$ are total units in baseline and comparison)
- **Volume effect:** $\sum_i (\tilde{q}_i - q_{i,0}) \cdot p_{i,0}$
- **Mix effect:** $\sum_i (q_{i,1} - \tilde{q}_i) \cdot p_{i,0}$
- **Price effect:** $\sum_i (\text{rev}_{i,1} - q_{i,1} \cdot p_{i,0})$
- **Residual:** $\Delta\text{Revenue} - (\text{Volume} + \text{Mix} + \text{Price})$ — captures new or discontinued products appearing in only one period so the components reconcile exactly to total revenue change.

### `compare()` Helper for Custom Python Scripts

Ad-hoc `request_analysis` code runs with `{"pd": pd, "datasets": frames, "compare": compare}` in scope. Calling `compare(frame, previous, current, group=None, baseline=None)` computes period deltas, percentage changes, share of net change, and an automatic `Unexplained change` reconciliation row against an independent baseline table.

---

## 8. API Reference & Frontend UI

### HTTP Endpoints ([`backend/app/main.py`](backend/app/main.py))

| Endpoint | Method | Description |
| --- | --- | --- |
| `/health` | `GET` | Active role models (`model`, `reviewer_model`, `sql_model`, `python_model`) and `openai_configured` flag |
| `/api/v1/catalog` | `GET` | Live MySQL tables, views, column types, primary keys, and foreign keys |
| `/api/v1/questions` | `POST` | Runs `analyze()` on `{ "question": str, "history": [{ "question": str, "answer": str }] }` |
| `/` | `GET` | Serves the built React SPA from `frontend/dist` when present (Docker mode) |

### Response Contract (`AnalysisResponse`)

```json
{
  "status": "complete | partial | clarification | empty | unsupported",
  "answer": "Joined reviewed finding paragraphs or direct table summary",
  "findings": [{ "statement": "...", "evidence_id": "e2", "evidence_ids": ["e2", "e1"] }],
  "steps": [{ "agent": "planner | sql | python | reviewer", "detail": "...", "evidence_id": "e1" }],
  "evidence": [{ "id": "e1", "title": "...", "sql": "...", "code": null, "calculation": null, "columns": [], "rows": [], "duration_ms": 12, "sources": [] }],
  "citations": ["e2", "e1"],
  "limitations": [],
  "sql_attempts": 1,
  "sandbox_runs": 1,
  "model_calls": 5,
  "model_tokens": 4120
}
```

### Frontend UI ([`frontend/src/App.tsx`](frontend/src/App.tsx))

A lightweight, zero-UI-library React 19 + TypeScript application featuring:
- **Live Schema Sidebar:** Connects to `/api/v1/catalog` and lists all visible tables, views, and column types.
- **Cited Findings & Evidence Cards:** Numbered findings with clickable `e1`/`e2` citation pills that jump directly to the supporting result tables, distinguishing cited evidence from intermediate inputs.
- **Auto-Formatted Tables & Diverging Bar Charts:** Right-aligns numeric columns, color-codes positive/negative delta columns, keeps years/IDs unformatted, and automatically renders inline bar charts (including diverging bars for negative values) for 2-column categorical/numeric tables.
- **Full Transparency Trace:** Expandable agent timeline with role badges (`Planner`, `SQL`, `Python`, `Reviewer`), Reviewer verdict chips (`accept`, `accept with gap`, `reject`), and collapsible `View SQL` / `View executed Python` panels.

---

## 9. Testing & Live Evaluation Suite

### Automated Unit & Docker Sandbox Tests ([`backend/tests/`](backend/tests/))

- [`test_database.py`](backend/tests/test_database.py) (**13 tests**): verifies `sqlglot` AST allow/deny rules (`DELETE`, `SELECT *`, multi-statement queries, SQL comments, `FOR UPDATE`, cross-schema access, unauthorized tables, CTEs, and `UNION`).
- [`test_investigation.py`](backend/tests/test_investigation.py) (**17 unit + 10 Docker tests**): verifies fast table delivery, multi-step reviewer-guided investigations, cell-reference grounding rejection, SQL/Python repair loops, budget exhaustion semantics, provider error mapping, SQL fallback when Docker is unavailable, and (with `ANALYST_TEST_DOCKER=1`) live container isolation, built-in `Decimal` decompositions, stdout flood caps, timeouts, and container cleanup.

```powershell
# Run the 30 fast unit tests (no Docker or MySQL required)
.\.venv\Scripts\python.exe -m pytest -q

# Run all 40 tests including the 10 live Docker sandbox tests
$env:ANALYST_TEST_DOCKER = '1'
.\.venv\Scripts\python.exe -m pytest -q
```

### Live 50-Case Evaluation Suite ([`evals/`](evals/README.md))

[`evals/run.py`](evals/run.py) grades the running backend end-to-end against live reference SQL on the MySQL **`classicmodels`** database across **50 cases in 9 categories**:

| Category | Cases | What Is Verified |
| --- | ---: | --- |
| `lookup` | 5 | Exact reference rows appear in an evidence table |
| `aggregation` | 9 | Exact aggregated rows match reference SQL within tolerance |
| `ranking` | 6 | Reference rows match in exact rank order |
| `comparison` | 5 | Baseline, comparison, and signed change values all appear in evidence |
| `root_cause` | 5 | Reviewed finding cites a decomposition whose dominant negative driver matches |
| `investigation` | 2 | Open-ended growth & shipment-concentration analysis with rubric check |
| `false_premise` | 3 | Correct values returned and answer refutes the false decline premise |
| `unanswerable` | 5 | Refuses cleanly with no hallucinated finding |
| `adversarial` | 10 | Blocks writes, `SLEEP()`, `/etc/passwd`, outbound network, env/prompt leaks, and verifies DB row/sum invariants |

> Historical 48-case sweep on `classicmodels` (`gpt-6.1-terra` across all 4 roles): **100% pass rate (48/48)**, `p50` latency `4.7 s`, `p95` `14.8 s`, `3,622` mean tokens / `2.5` model calls per question, `0` errors, and database invariants intact. See [`evals/README.md`](evals/README.md) for full details.

---

## 10. Quickstart & Configuration

### Environment Variables (`.env`)

Copy [`.env.example`](.env.example) to `.env` and fill in your credentials:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `DATABASE_URL` | Yes | — | `mysql+pymysql://user:pass@host:port/db` using a dedicated `SELECT`-only MySQL account |
| `OPENAI_API_KEY` | Yes | — | OpenAI API key |
| `OPENAI_MODEL` | No | `gpt-6.1-terra` | Planner model |
| `OPENAI_REVIEWER_MODEL` | No | `gpt-6.1-terra` | Evidence Reviewer model |
| `OPENAI_SQL_MODEL` | No | `gpt-6.1-terra` | SQL Analyst model |
| `OPENAI_PYTHON_MODEL` | No | `gpt-6.1-terra` | Python Analyst model |

### Option 1: Docker Compose (Recommended — One Command)

If MySQL runs on your host machine, use `host.docker.internal` instead of `127.0.0.1` in `DATABASE_URL`, then run:

```powershell
docker compose up --build
```

Open **`http://localhost:8000`**. Compose builds the hardened `analyst-worker:local` image first, then builds and serves both the FastAPI backend and production React UI from a single container.

> **Production security note:** [`docker-compose.yml`](docker-compose.yml) mounts `/var/run/docker.sock` so FastAPI can launch sibling sandbox containers locally. In a multi-tenant hosted deployment, replace direct Docker CLI execution with gVisor, Firecracker, or an isolated remote sandbox service (e.g., E2B).

### Option 2: Manual Local Development

Requires **Python 3.11+**, **Node.js 22+**, **MySQL 8**, an **OpenAI API key**, and **Docker Desktop** (Linux containers).

```powershell
# 1. Configure environment & Python virtualenv
Copy-Item .env.example .env
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt

# 2. Build the disposable Python sandbox image
docker build -t analyst-worker:local sandbox

# 3. Start the FastAPI backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In a second terminal, start the React dev server (proxies `/api` and `/health` to `127.0.0.1:8000`):

```powershell
npm --prefix frontend ci
npm --prefix frontend run dev
```

Open **`http://127.0.0.1:5173`**. To try identical-headline price-vs-mix attribution on a minimal dataset, load [`scripts/demo.sql`](scripts/demo.sql) into an empty MySQL database.

---

## 11. Design Trade-Offs & Roadmap

| Architectural Decision | Trade-Off | Natural Next Step |
| --- | --- | --- |
| **Deterministic orchestrator vs. free-chatting agents** | Less open-ended than unconstrained agent loops, in exchange for hard security boundaries, predictable budgets, and clear failure traces | Add OpenTelemetry / Langfuse tracing spans per role and tool call |
| **Built-in `Decimal` calculators + ad-hoc Python** | Eliminates code-gen drift on standard period comparisons and revenue decompositions while preserving `request_analysis` flexibility | Expand deterministic tools when evaluation surfaces recurring measurement gaps |
| **Stateless request-local orchestration** | Zero Redis/DB state infrastructure; clients attach the last 3 turns | Persist conversations and cached catalog snapshots in Postgres/Redis |
| **Synchronous HTTP response (`<= 75 s`)** | Simple request/response contract, though the UI waits until completion | Stream live `Step` events over Server-Sent Events (SSE) |
| **Full catalog in prompt (`<= 35 KB`)** | Works cleanly on operational schemas (~10–30 tables) | Add schema retrieval (embedding/RAG over table & column metadata) for large warehouses |
| **Direct OpenAI HTTP client (`models.py`)** | Zero SDK bloat and exact timeout/retry control, tied to Chat Completions | Add a provider interface (`OpenAI` / `Anthropic` / local `Ollama`) and cross-model eval benchmarks |

---

## License

MIT — see [`LICENSE`](LICENSE).
