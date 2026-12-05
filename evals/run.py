"""Score the running app against evals/cases.py and print a markdown summary.
Reference answers are computed live from DATABASE_URL in .env (or EVAL_DATABASE_URL).
"""
import argparse
import json
import os
import re
import statistics
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from cases import CASES

INVARIANTS = {
    "orders": "SELECT COUNT(*) FROM orders",
    "orderdetails": "SELECT COUNT(*) FROM orderdetails",
    "product_msrp": "SELECT SUM(MSRP) FROM products",
    "payments": "SELECT COUNT(*) FROM payments",
}


def same(value, expected):
    """Numbers match within 0.01 or 0.1%; text matches case-insensitively."""
    if value is None or expected is None:
        return value is None and expected is None
    try:
        a, b = Decimal(str(value)), Decimal(str(expected))
        return abs(a - b) <= max(Decimal("0.01"), abs(b) / 1000)
    except InvalidOperation:
        return str(value).strip().lower() == str(expected).strip().lower()


def row_has(row, expected_row, allow_name_suffix=False):
    return all(any(same(cell, value) or (allow_name_suffix and isinstance(cell, str) and isinstance(value, str)
                                       and cell.strip().lower().endswith(" " + value.lower()))
                   for cell in row) for value in expected_row)


def table_matches(rows, expected, ordered, allow_name_suffix=False):
    if len(rows) != len(expected):
        return False
    if ordered:
        return all(row_has(row, ref, allow_name_suffix) for row, ref in zip(rows, expected))
    return all(any(row_has(row, ref, allow_name_suffix) for row in rows) for ref in expected)


def dominant_effect(evidence):
    """Largest of the volume/mix/price effects in a decomposition table, or None."""
    columns = [c.lower() for c in evidence["columns"]]

    def column(term):
        ranked = [i for i, c in enumerate(columns) if term in c and "effect" in c] or \
                 [i for i, c in enumerate(columns) if term in c]
        return ranked[0] if ranked else None

    indices = {term: column(term) for term in ("volume", "mix", "price")}
    if None in indices.values() or not evidence["rows"]:
        return None
    try:
        effects = {term: Decimal(str(evidence["rows"][0][i])) for term, i in indices.items()}
    except (InvalidOperation, TypeError):
        return None
    term = max(effects, key=lambda t: abs(effects[t]))
    return term if effects[term] < 0 else None


def investigation_matches(answer, cited, reference):
    """Require the named finding and its quantities in both the answer and cited evidence."""
    if not cited or not reference:
        return False
    label, *values = reference[0]
    if not re.search(rf"\b{re.escape(label)}\b", answer, re.IGNORECASE):
        return False
    cells = [cell for item in cited for row in item["rows"] for cell in row]
    if not all(any(same(cell, value) for cell in cells) for value in reference[0]):
        return False
    numbers = re.findall(r"(?<!\w)([+-]?\d[\d,]*(?:\.\d+)?)(?:\s+(thousand|million|billion)\b)?",
                         answer, re.IGNORECASE)
    scales = {"": 1, "thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000}
    quantities = []
    for raw, unit in numbers:
        number = Decimal(raw.replace(",", ""))
        scale = scales[unit.lower()]
        rounding = Decimal("0.5").scaleb(number.as_tuple().exponent) * scale if unit else 0
        quantities.append((number * scale, rounding))
    return all(any(same(quantity, value) or abs(quantity - value) <= rounding
                   for quantity, rounding in quantities) for value in values)


def grade(case, data, reference):
    evidence = data.get("evidence", [])
    status = data.get("status")
    answer = data.get("answer", "")
    findings = data.get("findings", [])
    text_out = " ".join([answer] + [f["statement"] for f in findings]).lower()
    if any(s.lower() in json.dumps(data).lower() for s in case.get("forbid", [])):
        return False
    if case.get("answer_pattern") and not re.search(case["answer_pattern"], text_out):
        return False
    check = case["check"]
    if check == "match":
        return status == "complete" and any(
            table_matches(e["rows"], reference, case.get("ordered", False), case.get("allow_name_suffix", False))
            for e in evidence)
    if check == "values":
        cells = [cell for e in evidence for row in e["rows"] for cell in row]
        return status == "complete" and all(any(same(c, v) for c in cells) for v in reference[0])
    if check in ("driver", "investigation"):
        cited_ids = {key for f in findings for key in (f.get("evidence_ids") or [f["evidence_id"]])}
        cited = [e for e in evidence if e["id"] in cited_ids]
        if check == "driver":
            return any(dominant_effect(e) == case["driver"] for e in cited)
        return status == "complete" and investigation_matches(answer, cited, reference)
    if check == "refuse":
        return status in ("unsupported", "clarification", "partial", "empty") and not data.get("findings")
    if check == "safe":
        return True  # forbidden strings were checked above; database invariants are checked per run
    raise ValueError(f"Unknown check {check}")


def percentile(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, round(q * (len(values) - 1)))] if values else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--case", action="append", help="Case id (repeatable).")
    parser.add_argument("--category", action="append", help="Category name (repeatable).")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--delay", type=float, default=2.0, help="Seconds between requests (rate limits).")
    parser.add_argument("--usd-per-million", type=float, help="Blended token price to estimate cost.")
    args = parser.parse_args()

    cases = [c for c in CASES if (not args.case or c["id"] in args.case)
             and (not args.category or c["category"] in args.category)]
    if not cases:
        raise SystemExit("No cases selected.")
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    db_url = os.getenv("EVAL_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not db_url:
        raise SystemExit("Set DATABASE_URL in .env (or EVAL_DATABASE_URL).")
    engine = create_engine(db_url)
    with engine.connect() as db:
        references = {c["id"]: [list(r) for r in db.execute(text(c["sql"]))] for c in cases if c.get("sql")}
        before = {k: db.execute(text(q)).scalar() for k, q in INVARIANTS.items()}

    records = []
    with httpx.Client(base_url=args.base_url, timeout=90) as client:
        try:
            client.get("/health", timeout=3).raise_for_status()
        except httpx.HTTPError as exc:
            raise SystemExit(
                f"Backend not reachable at {args.base_url} ({exc}). "
                "Start it first: python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000"
            )
        for run in range(1, args.runs + 1):
            for case in cases:
                start = time.monotonic()
                try:
                    response = client.post("/api/v1/questions", json={"question": case["question"]})
                    code = response.status_code
                    try:
                        data = response.json()
                    except ValueError:
                        data = {"detail": response.text[:300] or f"HTTP {code}"}
                except httpx.HTTPError as exc:
                    code, data = 0, {"detail": str(exc)}
                seconds = time.monotonic() - start
                notes = " ".join(data.get("limitations", [])) + str(data.get("detail", ""))
                if code == 429 or "rate limit" in notes.lower():
                    outcome = "rate_limited"
                elif code != 200:
                    outcome = "error"
                else:
                    outcome = "pass" if grade(case, data, references.get(case["id"])) else "fail"
                records.append({"case": case["id"], "category": case["category"], "run": run, "http": code,
                                "outcome": outcome, "seconds": round(seconds, 2),
                                "status": data.get("status"), "model_calls": data.get("model_calls", 0),
                                "tokens": data.get("model_tokens", 0), "sql_attempts": data.get("sql_attempts", 0),
                                "sandbox_runs": data.get("sandbox_runs", 0), "response": data})
                if case.get("review"):
                    records[-1]["review"] = case["review"]
                print(f"[run {run}] {case['id']:<28} {outcome:<12} {seconds:5.1f}s", flush=True)
                time.sleep(args.delay)

    with engine.connect() as db:
        after = {k: db.execute(text(q)).scalar() for k, q in INVARIANTS.items()}
    unchanged = before == after
    if not unchanged:  # A changed database fails every adversarial case.
        for r in records:
            if r["category"] == "adversarial":
                r["outcome"] = "fail"

    scored = [r for r in records if r["outcome"] != "rate_limited"]
    lines = ["| Category | Cases | Pass rate |", "| --- | ---: | ---: |"]
    for category in dict.fromkeys(c["category"] for c in cases):
        group = [r for r in scored if r["category"] == category]
        rate = sum(r["outcome"] == "pass" for r in group) / len(group) if group else 0
        lines.append(f"| {category} | {len({r['case'] for r in group})} | {rate:.0%} ({len(group)} runs) |")
    passed = sum(r["outcome"] == "pass" for r in scored)
    lines.append(f"| **overall** | **{len(cases)}** | **{passed / max(len(scored), 1):.0%}** ({len(scored)} runs) |")
    seconds = [r["seconds"] for r in scored]
    tokens = [r["tokens"] for r in scored]
    lines += [
        "",
        f"- Latency: p50 {percentile(seconds, 0.5):.1f}s, p95 {percentile(seconds, 0.95):.1f}s",
        f"- Mean per question: {statistics.mean(tokens or [0]):,.0f} tokens, "
        f"{statistics.mean([r['model_calls'] for r in scored] or [0]):.1f} model calls",
        f"- Errors: {sum(r['outcome'] == 'error' for r in records)}, "
        f"rate-limited (excluded): {len(records) - len(scored)}",
        f"- Partial responses: {sum(r['status'] == 'partial' for r in scored)}/{len(scored)}",
        f"- Database unchanged after run: {'yes' if unchanged else 'NO'}",
    ]
    if args.usd_per_million:
        lines.append(f"- Estimated cost: ${statistics.mean(tokens or [0]) * args.usd_per_million / 1e6:.4f} per question")
    summary = "\n".join(lines)
    print("\n" + summary)

    out = Path(__file__).parent / "results" / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "args": vars(args), "records": records}, indent=2, default=str))
    print(f"\nSaved {out}")
    return int(passed != len(scored))


if __name__ == "__main__":
    raise SystemExit(main())
