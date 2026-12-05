"""Bounded, request-local investigation and evidence review."""
import json
import re
import time
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel

from app.agents.analysts import PLANNER, PYTHON, REVIEWER, SQL
from app.exceptions import AppError, QueryFailed, QueryRejected
from app.schemas import (AnalysisResponse, ComparePeriods, DecomposeRevenue, Evidence, Finding, RequestAnalysis,
                         RequestData, Review, RunPython, RunQuery, Step, Stop, SubmitAnswer, Unavailable)
from app.services.sandbox import SandboxError, SandboxUnavailable, run_python

MAX_SQL_ATTEMPTS = 4
MAX_MODEL_CALLS = 12
MAX_SECONDS = 75
MAX_SANDBOX_RUNS = 4
CELL = re.compile(r"\[\[(result|movement):(e[0-9]+):([0-9]+):([0-9]+)\]\]")
PREVIEW_COLUMNS = 24
CALCULATIONS = {"compare_periods": ComparePeriods, "decompose_revenue": DecomposeRevenue}


def preview_rows(item):
    indices = list(range(min(len(item.rows), 12)))
    if item.code and len(item.rows) > 12:
        indices[-1] = len(item.rows) - 1
    return {i: item.rows[i][:PREVIEW_COLUMNS] for i in indices}


def preview(item, include_method=False):
    excluded = {"columns", "rows", "duration_ms"}
    if not include_method:
        excluded.update(("code", "sql"))
    return {**item.model_dump(exclude=excluded, exclude_none=True), "columns": item.columns[:PREVIEW_COLUMNS],
            "column_count": len(item.columns), "row_count": len(item.rows), "rows": preview_rows(item)}


def render_finding(draft, evidence):
    ids = list(dict.fromkeys(draft.evidence_ids))
    if any(key not in evidence for key in ids):
        raise ValueError("Cite only evidence IDs collected for this question.")
    template = draft.statement.strip()
    prose = CELL.sub("", template)
    if "[[" in prose or "]]" in prose or any(c.isnumeric() for c in prose):
        raise ValueError("Reference digit-containing values with [[result:e1:0:1]].")
    visible = {key: preview_rows(evidence[key]) for key in ids}

    def replace(match):
        op, evidence_id, row, col = match.groups()
        try:
            value = visible[evidence_id][int(row)][int(col)]
        except (KeyError, IndexError) as exc:
            raise ValueError("Reference visible cells in the paragraph's cited evidence.") from exc
        if op == "movement":
            try:
                delta = Decimal(str(value))
                if not delta.is_finite():
                    raise InvalidOperation
            except InvalidOperation as exc:
                raise ValueError("Use movement on a finite, signed change.") from exc
            return "increased" if delta > 0 else "decreased" if delta < 0 else "was unchanged"
        return "unavailable" if value is None else str(value)

    statement = CELL.sub(replace, template)
    if not 3 <= len(statement) <= 1600:
        raise ValueError("Keep the finding concise.")
    return Finding(statement=statement, evidence_id=ids[0], evidence_ids=ids)


def table_answer(item):
    if not item.rows:
        return "The query returned no matching rows."
    lines = []
    for row in item.rows[:10]:
        lines.append(", ".join(f"{col}: {val if val is not None else 'unavailable'}"
                               for col, val in zip(item.columns, row)))
    text = "\n".join(lines)
    return text if len(text) <= 1800 else "See the returned table for the requested values."


def analyze(request, catalog, gateway, model, sql_model, python_model, sandbox=run_python, reviewer_model=None):
    if len(json.dumps(catalog)) > 35000:
        raise AppError("The connected schema is too large for one request.")
    context = {**request.model_dump(), "catalog": catalog}
    response = AnalysisResponse()
    evidence: dict[str, Evidence] = {}
    providers = {"planner": model, "reviewer": reviewer_model or model, "sql": sql_model, "python": python_model}
    deadline = time.monotonic() + MAX_SECONDS
    queries_closed = False
    repaired_sql = False
    sandbox_closed = False
    reviewed_at = 0
    reviewed_templates = []
    review_feedback: dict = {}
    gap = ""

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("The investigation reached its time limit.")
        return seconds

    def ask(role, instructions, briefing, tools):
        if response.model_calls >= MAX_MODEL_CALLS:
            raise TimeoutError("The investigation reached its model-call limit.")
        response.model_calls += 1
        provider = providers[role]
        action, tokens = provider.decide(instructions, briefing, tools, remaining())
        response.model_tokens += tokens
        remaining()
        return action

    def record(role, detail, item=None):
        response.steps.append(Step(agent=role, detail=detail, evidence_id=item.id if item else None))

    def save(item, task, role):
        item.objective = getattr(task, "objective", item.title)
        evidence[item.id] = item
        record(role, item.title, item)

    try:
        while True:
            tools: dict[str, type[BaseModel]] = {"stop": Stop}
            calls_left = MAX_MODEL_CALLS - response.model_calls - 1
            if evidence and calls_left < 1:
                raise TimeoutError("The investigation reached its model-call limit.")
            # Reserve a planner turn and a reviewer call after any evidence-producing action.
            if calls_left >= 3 and not queries_closed and response.sql_attempts < MAX_SQL_ATTEMPTS:
                tools["request_data"] = RequestData
            if calls_left >= 1 and evidence:
                tools["submit_answer"] = SubmitAnswer
            if calls_left >= 2 and evidence and not sandbox_closed and response.sandbox_runs < MAX_SANDBOX_RUNS:
                tools.update(CALCULATIONS)
                if calls_left >= 3:
                    tools["request_analysis"] = RequestAnalysis
            task = ask("planner", PLANNER, {
                **context, "evidence": [preview(i) for i in evidence.values()],
                "calculation_options": {name: spec.__doc__ for name, spec in CALCULATIONS.items()}
                if not evidence else {},
                "steps": [step.model_dump(exclude_none=True) for step in response.steps],
                "reviewed": [f.model_dump() for f in reviewed_templates],
                "review_feedback": review_feedback, "latest_issue": gap,
                "remaining_queries": 0 if queries_closed else MAX_SQL_ATTEMPTS - response.sql_attempts,
                "remaining_calculations": 0 if sandbox_closed else MAX_SANDBOX_RUNS - response.sandbox_runs,
                "remaining_calls": calls_left,
            }, tools)
            if isinstance(task, Stop):
                record("planner", task.reason)
                response.status = "partial" if evidence else task.status
                if response.status == "partial":
                    response.limitations.append(task.reason)
                else:
                    response.answer = task.reason
                break
            if isinstance(task, SubmitAnswer):
                try:
                    draft = [render_finding(finding, evidence) for finding in task.findings]
                except ValueError as exc:
                    gap = str(exc)
                    record("planner", gap)
                    continue
                record("planner", "Submitted an answer for evidence review.")
                review = ask("reviewer", REVIEWER, {
                    "question": request.question, "history": context["history"],
                    "draft": [f.model_dump() for f in draft],
                    "evidence": [preview(i, include_method=True) for i in evidence.values()],
                }, {"review": Review})
                supported = set(review.supported)
                indices = set(range(len(draft)))
                if (not supported <= indices or (review.decision == "accept" and supported != indices)
                        or (review.decision == "accept_with_gap" and not supported)
                        or (review.decision == "reject" and supported)):
                    gap = "The review did not consistently identify the supported paragraphs."
                    record("reviewer", gap)
                    continue
                response.findings = [finding for i, finding in enumerate(draft) if i in supported]
                reviewed_templates = [finding for i, finding in enumerate(task.findings) if i in supported]
                reviewed_at = len(evidence)
                review_feedback = review.model_dump(exclude_none=True)
                gap = ""
                record("reviewer", f"{review.decision}: {review.reason}")
                if review.decision == "accept":
                    response.status = "complete"
                    break
                if not review.next_check:
                    break
                if MAX_MODEL_CALLS - response.model_calls < 2:
                    response.limitations.append("The investigation reached its model-call limit.")
                    break
                continue

            builtin = isinstance(task, ComparePeriods)
            objective = (f"{type(task).__name__} of {task.metric_column} in {task.dataset} "
                         f"from {task.baseline} to {task.comparison}.") if builtin else task.objective
            record("planner", objective)
            result_id = f"e{len(evidence) + 1}"
            if isinstance(task, RequestData):
                if any(key not in evidence for key in task.evidence_ids):
                    gap = "Use only evidence IDs already collected."
                    record("planner", gap)
                    continue
                briefing = {**context, "objective": task.objective,
                            "related_evidence": [preview(evidence[key]) for key in dict.fromkeys(task.evidence_ids)],
                            "prior_queries": [i.sql for i in evidence.values() if i.sql]}
                while True:
                    action = ask("sql", SQL, briefing, {"run_query": RunQuery, "unavailable": Unavailable})
                    if isinstance(action, Unavailable):
                        gap = action.reason
                        record("sql", gap)
                        break
                    remaining()
                    response.sql_attempts += 1
                    try:
                        item = gateway.execute(action.sql, action.title, result_id, set(catalog["tables"]))
                    except (QueryRejected, QueryFailed) as exc:
                        gap = str(exc)
                        record("sql", gap)
                        if (isinstance(exc, QueryFailed) and not repaired_sql
                                and response.sql_attempts < MAX_SQL_ATTEMPTS
                                and response.model_calls <= MAX_MODEL_CALLS - 3):
                            repaired_sql = True
                            briefing["correction"] = {"sql": action.sql, "error": gap}
                            continue
                        queries_closed = isinstance(exc, QueryRejected)
                        break
                    direct = task.delivery == "table" and not evidence
                    save(item, task, "sql")
                    gap = ""
                    if direct:
                        response.status = "complete" if item.rows else "empty"
                        response.citations = [item.id]
                        response.answer = table_answer(item)
                    break
                if response.answer:
                    break
                continue

            datasets = [task.dataset] if builtin else task.datasets
            if any(key not in evidence for key in datasets):
                gap = "Assign only datasets already returned."
                record("planner", gap)
                continue
            inputs = {key: evidence[key] for key in datasets}
            briefing = {"question": request.question, "objective": objective,
                        "datasets": [preview(i) for i in inputs.values()]}
            for attempt in range(1 if builtin else 2):
                script = task if builtin else ask(
                    "python", PYTHON, briefing, {"run_python": RunPython, "unavailable": Unavailable},
                )
                if isinstance(script, Unavailable):
                    gap = script.reason
                    record("python", gap)
                    break
                response.sandbox_runs += 1
                try:
                    item = sandbox(script, inputs, result_id, remaining())
                except SandboxUnavailable as exc:
                    sandbox_closed = True
                    gap = str(exc)
                    record("python", gap)
                    break
                except SandboxError as exc:
                    gap = str(exc)
                    record("python", gap)
                    if (not builtin and attempt == 0 and response.sandbox_runs < MAX_SANDBOX_RUNS
                            and response.model_calls <= MAX_MODEL_CALLS - 3):
                        briefing["correction"] = {"code": script.code, "error": gap}
                        continue
                    break
                save(item, task, "python")
                gap = ""
                break
    except TimeoutError as exc:
        response.limitations.append(str(exc))
    except AppError as exc:
        if not evidence:
            raise
        response.limitations.append(str(exc))

    response.evidence = list(evidence.values())
    if response.status == "partial":
        if response.findings and reviewed_at != len(evidence):
            response.findings = []
            response.limitations.append("The latest evidence could not be reviewed with the rest of the investigation.")
        for note in (review_feedback.get("reason"), gap):
            if note and note not in response.limitations:
                response.limitations.append(note)
    if response.findings:
        response.citations = list(dict.fromkeys(key for f in response.findings for key in f.evidence_ids))
    if not response.answer:
        response.answer = "\n\n".join(f.statement for f in response.findings)
        if not response.answer:
            response.answer = "See the retrieved data below." if evidence else "No usable evidence was collected."
    return response
