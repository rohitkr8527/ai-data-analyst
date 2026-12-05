import json
import os
import subprocess
import sqlite3
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.exceptions import QueryFailed
from app.main import create_app
from app.schemas import DecomposeRevenue, Evidence, RunPython
from app.services.sandbox import SandboxError, SandboxUnavailable, run_python
from app.services.db import MAX_ROWS, validate_sql


class FixtureDatabase:
    def __init__(self, connection):
        self.connection = connection

    def catalog(self):
        tables = {}
        for (name,) in self.connection.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            columns = self.connection.execute("SELECT name, type FROM pragma_table_info(?)", (name,))
            tables[name] = {"columns": dict(columns)}
        return {"database": "analytics", "tables": tables}

    def execute(self, sql, title, evidence_id, allowed):
        sql = validate_sql(sql, "analytics", allowed)
        try:
            result = self.connection.execute(sql)
            rows = result.fetchmany(MAX_ROWS + 1)
        except sqlite3.OperationalError as exc:
            raise QueryFailed("Check the columns.") from exc
        if len(rows) > MAX_ROWS:
            raise QueryFailed("Too many rows.")
        return Evidence(id=evidence_id, title=title, sql=sql,
                        columns=[column[0] for column in result.description],
                        rows=[list(row) for row in rows])


@pytest.fixture
def db():
    with sqlite3.connect(":memory:", check_same_thread=False) as connection:
        connection.executescript("""
            CREATE TABLE clinics (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE visits (clinic_id INTEGER, period TEXT, visits INTEGER);
            INSERT INTO clinics VALUES (1,'North'), (2,'South');
            INSERT INTO visits VALUES (1,'Jan',50),(2,'Jan',50),(1,'Feb',30),(2,'Feb',55);
        """)
        yield FixtureDatabase(connection)


def query(sql):
    return "run_query", {"title": "Visits", "sql": sql}


def delegate(objective, delivery="investigate", evidence_ids=()):
    return "request_data", {"objective": objective, "delivery": delivery, "evidence_ids": evidence_ids}


def stop(reason, status="partial"):
    return "stop", {"status": status, "reason": reason}


def ask(db, steps, *, history=(), question="What changed?", status=200, provider_status=200, sandbox=None):
    calls = iter(steps)

    def provider(request):
        assert request.url.host == "api.openai.com"
        assert request.headers["Authorization"] == "Bearer test-key"
        if provider_status != 200:
            return httpx.Response(provider_status)
        body = json.loads(request.content)
        context = json.loads(body["messages"][1]["content"])
        assert context["question"] == question
        if "history" in context:
            assert context["history"] == list(history)
        offered = {tool["function"]["name"] for tool in body["tools"]}
        decision = next(calls)
        step, args = decision(context) if callable(decision) else decision
        assert step in offered
        if "run_query" in offered:
            assert body["model"] == "sql-model"
            assert offered == {"run_query", "unavailable"} and context["objective"]
        elif "run_python" in offered:
            assert body["model"] == "python-model"
            assert offered == {"run_python", "unavailable"} and context["objective"]
        else:
            assert body["model"] == "lead-model"
            assert offered == {"review"} or offered <= {
                "request_data", "request_analysis", "stop", "compare_periods", "decompose_revenue", "submit_answer"}
        if callable(args):
            args = args(context)
        tool = {"id": "call", "type": "function", "function": {"name": step, "arguments": json.dumps(args)}}
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [tool]}}], "usage": {"total_tokens": 10}})

    settings = Settings("", "test-key", "lead-model", "sql-model", python_model="python-model")
    options = {"sandbox": sandbox} if sandbox else {}
    with TestClient(create_app(settings, db, httpx.MockTransport(provider), **options)) as client:
        result = client.post("/api/v1/questions", json={"question": question, "history": list(history)})
        assert result.status_code == status
        assert next(calls, None) is None
        return result.json()


@pytest.fixture
def demo(db):
    path = Path(__file__).resolve().parents[2] / "scripts" / "demo.sql"
    db.connection.executescript(path.read_text(encoding="utf8"))
    return db


def calculation(objective, *ids):
    return "request_analysis", {"objective": objective, "datasets": ids}


def python(code):
    return "run_python", {"title": "Calculated results", "code": code}


def draft(*paragraphs):
    return "submit_answer", {"findings": [{"statement": statement, "evidence_ids": ids}
                                          for statement, *ids in paragraphs]}


def review(decision, reason, *supported, next_check=None):
    return "review", {"decision": decision, "reason": reason, "supported": supported, "next_check": next_check}


def test_ranked_vendors_use_only_sql(demo):
    result = ask(demo, [
        delegate("Rank the top ten vendors by revenue.", "table"),
        query("SELECT name, SUM(revenue) AS revenue FROM monthly_sales JOIN vendors ON vendor_id=id "
              "GROUP BY id,name ORDER BY revenue DESC, name LIMIT 10"),
    ], question="Give me the top 10 vendors by sales.")
    assert [row[0] for row in result["evidence"][0]["rows"]] == [
        "Aster", "Birch", "Cedar", "Dahlia", "Elm", "Fir", "Grove", "Hazel", "Iris", "Juniper"]
    assert (result["sql_attempts"], result["sandbox_runs"], result["model_calls"]) == (1, 0, 2)


def test_empty_and_clarification(db):
    assert ask(db, [delegate("Find April visits.", "table"),
                    query("SELECT visits FROM visits WHERE period='Apr'")])["status"] == "empty"
    assert ask(db, [stop("Which period should I use?", "clarification")])["status"] == "clarification"


VISIT_TOTALS = """
SELECT SUM(CASE WHEN period='Jan' THEN visits ELSE 0 END) AS before,
       SUM(CASE WHEN period='Feb' THEN visits ELSE 0 END) AS after,
       SUM(CASE WHEN period='Feb' THEN visits ELSE -visits END) AS delta
FROM visits
"""
VISIT_DETAIL = """
SELECT name, SUM(CASE WHEN period='Feb' THEN visits ELSE -visits END) AS delta
FROM visits JOIN clinics ON clinics.id = visits.clinic_id GROUP BY name ORDER BY delta, name
"""
VISIT_CHANGE = ("Visits [[movement:e1:0:2]] from [[result:e1:0:0]] to [[result:e1:0:1]].", "e1")
VISIT_GAP = "The totals show the decline, but not where visits were lost."


def test_reviewer_guides_investigation_beyond_sql_totals(db):
    def follow_up(context):
        assert context["review_feedback"]["next_check"] == "Compare the change by clinic."
        assert context["reviewed"][0]["statement"] == VISIT_CHANGE[0]
        assert any(step.get("evidence_id") == "e1" for step in context["steps"])
        return delegate("Identify where the lost visits were concentrated.", evidence_ids=("e1",))

    def related_sql(context):
        assert context["related_evidence"][0]["rows"]["0"] == [100, 85, -15]
        assert "SUM" in context["prior_queries"][0]
        return query(VISIT_DETAIL)

    def final_review(context):
        assert context["draft"][0]["evidence_ids"] == ["e2", "e1"]
        assert all(item["sql"] for item in context["evidence"])
        return review("accept", "The clinic changes reconcile with the overall decline.", 1, 0)

    result = ask(db, [
        delegate("Retrieve period totals."), query(VISIT_TOTALS), draft(VISIT_CHANGE),
        review("accept_with_gap", VISIT_GAP, 0, next_check="Compare the change by clinic."),
        follow_up, related_sql,
        draft(("Focus on [[result:e2:0:0]]. Its change of [[result:e2:0:1]] accounts for the overall decline "
               "of [[result:e1:0:2]], with an offset elsewhere.", "e2", "e1"), VISIT_CHANGE), final_review,
    ], question="Where would you look first to recover lost visits?")
    assert result["status"] == "complete" and result["sandbox_runs"] == 0
    assert result["citations"] == ["e2", "e1"] and result["findings"][0]["evidence_id"] == "e2"
    assert result["answer"].startswith("Focus on North. Its change of -20")
    assert not result["limitations"]


def test_policy_and_repair(db):
    def repair(context):
        assert "bad_column" in context["correction"]["sql"]
        return query("SELECT COUNT(*) AS visits FROM visits")

    repaired = ask(db, [delegate("Count visits.", "table"),
                        query("SELECT bad_column FROM visits"), repair])
    assert repaired["sql_attempts"] == 2 and repaired["evidence"][0]["rows"] == [[4]]

    def closed(context):
        assert context["remaining_queries"] == 0
        return stop("The requested data is unavailable.", "unsupported")

    rejected = ask(db, [delegate("Inspect notes."), query("SELECT note FROM private_notes"), closed])
    assert rejected["sql_attempts"] == 1 and not rejected["evidence"]

    def alternative(context):
        assert context["remaining_queries"] == 2
        assert "Check the columns" in context["latest_issue"]
        return delegate("Count visits using the available table.", "table")

    recovered = ask(db, [delegate("Count visits."), query("SELECT bad_column FROM visits"),
                         query("SELECT still_bad FROM visits"), alternative,
                         query("SELECT COUNT(*) FROM visits")])
    assert recovered["status"] == "complete" and recovered["sql_attempts"] == 3


def test_query_budget(db):
    def budget(context):
        assert context["remaining_queries"] == 0
        return stop("Additional inputs were unavailable.")

    result = ask(db, [delegate("Read visit counts."), query("SELECT visits FROM visits")] * 4 + [budget])
    assert result["sql_attempts"] == 4


@pytest.mark.parametrize("statement, ids", [
    ("Visits fell by 15.", ("e1",)),
    ("Visits fell by [[result:e1:22:2]].", ("e1",)),
    ("Visits fell by [[result:e1:0:2]].", ("e2",)),
    ("Visits fell by [[result:e2:0:2]].", ("e1",)),
])
def test_invalid_draft_is_not_reviewed_or_published(db, statement, ids):
    def revise(context):
        assert context["latest_issue"]
        return draft(VISIT_CHANGE)

    result = ask(db, [delegate("Check the totals."), query(VISIT_TOTALS), draft((statement, *ids)), revise,
                      review("accept", "The totals support the revised conclusion.", 0)])
    assert result["answer"] == "Visits decreased from 100 to 85."


def test_draft_can_cite_wider_results(db):
    def cite(context):
        item = context["evidence"][0]
        assert len(item["columns"]) == len(item["rows"]["0"]) == 24
        assert item["column_count"] == 25
        return draft(("The last visible measure is [[result:e1:0:23]].", "e1"))

    columns = ", ".join(f"visits + {i} AS measure_{i}" for i in range(25))
    result = ask(db, [delegate("Retrieve the separate measures."),
                      query(f"SELECT {columns} FROM visits WHERE clinic_id=1 AND period='Jan'"), cite,
                      review("accept", "The cited measure is supported.", 0)])
    assert result["answer"] == "The last visible measure is 73."


@pytest.mark.parametrize("add_evidence", [False, True])
def test_budget_exhaustion_only_keeps_reviewed_current_evidence(db, monkeypatch, add_evidence):
    monkeypatch.setattr("app.orchestration.workflow.MAX_MODEL_CALLS", 8 if add_evidence else 6)
    follow_up = [delegate("Compare the clinics."), query(VISIT_DETAIL)] if add_evidence else []
    result = ask(db, [delegate("Check the totals."), query(VISIT_TOTALS), draft(VISIT_CHANGE),
                      review("accept_with_gap", VISIT_GAP, 0, next_check="Compare the change by clinic."),
                      *follow_up, draft(VISIT_CHANGE), review("accept", "Invalid paragraph index.", 1)])
    assert result["status"] == "partial"
    assert result["model_calls"] == (8 if add_evidence else 6)
    assert bool(result["findings"]) is not add_evidence
    assert len(result["evidence"]) == (2 if add_evidence else 1)


@pytest.mark.parametrize(("provider_status", "status"), [(401, 503), (429, 429)])
def test_provider_errors(db, provider_status, status):
    assert ask(db, [], status=status, provider_status=provider_status)["detail"]


BASELINE = """
frame = datasets["e1"].sort_values("sales_month")
before, after = map(float, frame["revenue"])
result = pd.DataFrame([[before, after, after-before]], columns=["Previous","Current","Change"])
"""

BASELINE_FINDING = ("Revenue [[movement:e2:0:2]] from [[result:e2:0:0]] to [[result:e2:0:1]].", "e2")

DRIVERS = """
frame = datasets["e3"].pivot(index="product", columns="sales_month", values=["units","revenue"]).astype(float)
before, after = "2025-01", "2025-02"
q0, q1 = frame["units"][before], frame["units"][after]
p0, p1 = frame["revenue"][before] / q0, frame["revenue"][after] / q1
price = ((p1-p0)*q1).sum()
mix = ((q1-q0)*p0).sum()
net = datasets["e2"].iloc[0]["Change"]
result = pd.DataFrame([[price,mix,net-price-mix]], columns=["Price effect","Mix effect","Residual"])
"""


def baseline(market):
    return [delegate("Retrieve comparable market totals."),
            query(f"SELECT sales_month, units, revenue FROM market_totals WHERE market='{market}' "
                  "ORDER BY sales_month"),
            calculation("Measure the headline change.", "e1"), python(BASELINE)]


@pytest.fixture
def docker_runner():
    if os.getenv("ANALYST_TEST_DOCKER") != "1":
        pytest.skip("Set ANALYST_TEST_DOCKER=1 to test the built worker image.")
    return run_python


@pytest.mark.parametrize(("market", "price", "mix"), [("East", -150, 0), ("West", 0, -150)])
def test_builtin_decomposition(demo, docker_runner, market, price, mix):
    def retrieve(context):
        assert "units and revenue" in context["calculation_options"]["decompose_revenue"]
        return delegate("Retrieve product revenue and quantities.")

    result = ask(demo, [
        retrieve,
        query(f"SELECT product, sales_month, units, revenue FROM product_sales WHERE market='{market}'"),
        ("decompose_revenue", {
            "dataset": "e1", "period_column": "sales_month", "baseline": "2025-01",
            "comparison": "2025-02", "metric_column": "revenue",
            "product_column": "product", "units_column": "units",
        }),
        draft(("The volume effect was [[result:e2:0:5]], the mix effect was [[result:e2:0:6]], "
               "and the price effect was [[result:e2:0:7]].", "e2")),
        review("accept", "The effects reconcile to the observed decline.", 0),
    ], question=f"Decompose the revenue change in the {market} market into volume, mix and price.",
        sandbox=docker_runner)
    evidence = result["evidence"][-1]
    assert result["status"] == "complete" and result["model_calls"] == 5
    assert evidence["calculation"] == "Revenue decomposition"
    assert evidence["code"] is None and evidence["sources"] == ["e1"]
    assert evidence["rows"][0][2:] == ["1000", "850", "-150", "0", str(mix), str(price), "0"]


def test_builtin_comparison_respects_reversed_periods(demo, docker_runner):
    result = ask(demo, [
        *baseline("East")[:2],
        ("compare_periods", {
            "dataset": "e1", "period_column": "sales_month", "baseline": "2025-02",
            "comparison": "2025-01", "metric_column": "revenue",
        }),
        draft(("Revenue [[movement:e2:0:4]] from [[result:e2:0:2]] in [[result:e2:0:0]] "
               "to [[result:e2:0:3]] in [[result:e2:0:1]].", "e2")),
        review("accept", "The observed increase refutes the premise.", 0),
    ], question="Why did revenue fall from February to January 2025?", sandbox=docker_runner)
    assert result["status"] == "complete" and result["model_calls"] == 5
    assert "increased from 850 in 2025-02 to 1000 in 2025-01" in result["answer"]


def test_builtin_decomposition_reconciles_when_all_effects_change(docker_runner):
    data = Evidence(id="e1", title="Product sales", columns=["period", "product", "units", "revenue"],
                    rows=[["prior", "A", 50, 250], ["prior", "B", 50, 750],
                          ["current", "A", 72, 432], ["current", "B", 48, 768]])
    spec = DecomposeRevenue(dataset="e1", period_column="period", baseline="prior", comparison="current",
                            metric_column="revenue", product_column="product", units_column="units")
    result = docker_runner(spec, {"e1": data}, "e2", 10)
    assert result.rows[0][2:] == ["1000", "1200", "200", "200", "-120", "120", "0"]


@pytest.mark.parametrize(("market", "effects"), [("East", [-150, 0, 0]), ("West", [0, -150, 0])])
def test_decline_requires_a_second_dataset(demo, docker_runner, market, effects):
    def follow_up(context):
        assert "product-level" in context["review_feedback"]["next_check"]
        assert context["reviewed"][0]["statement"] == BASELINE_FINDING[0]
        return delegate("Retrieve product-level revenue and units.")

    def synthesize(context):
        assert context["remaining_calls"] == 1
        assert context["evidence"][-1]["rows"]["0"] == pytest.approx(effects)
        driver, col = ("Within-product price changes", 0) if market == "East" else ("Product mix", 1)
        return draft(BASELINE_FINDING,
                     (f"{driver} account for [[result:e4:0:{col}]] of the decline, with a reconciliation "
                      "residual of [[result:e4:0:2]].", "e4", "e2"))

    result = ask(demo, [*baseline(market), draft(BASELINE_FINDING),
                        review("accept_with_gap", "The revenue change alone cannot distinguish price and mix.", 0,
                               next_check="Retrieve product-level units and revenue to distinguish price and mix."),
                        follow_up, query(f"SELECT product, sales_month, units, revenue FROM product_sales "
                                         f"WHERE market='{market}'"),
                        calculation("Separate price from mix and reconcile.", "e2", "e3"), python(DRIVERS),
                        synthesize,
                        review("accept", "The dominant effect reconciles with the independently measured decline.", 0, 1)],
                 question=f"Why did revenue fall in the {market} market?", sandbox=docker_runner)
    assert result["status"] == "complete"
    assert result["evidence"][-1]["rows"][0] == pytest.approx(effects)
    assert len(result["findings"]) == 2
    assert result["citations"] == ["e2", "e4"]


def test_missing_detail_returns_reviewed_partial(demo, docker_runner):
    demo.connection.execute("DROP TABLE product_sales")

    def missing(context):
        assert "product_sales" not in context["catalog"]["tables"]
        return "unavailable", {"reason": "Product detail is withheld."}

    result = ask(demo, [*baseline("East"), draft(BASELINE_FINDING),
                        review("accept_with_gap", "Need product-level units and revenue.", 0,
                               next_check="Check whether product detail is available."),
                        delegate("Retrieve product detail."), missing,
                        stop("Price and mix cannot be separated from market totals.")],
                 sandbox=docker_runner)
    assert result["status"] == "partial" and len(result["findings"]) == 1


def test_false_decline_stops_at_baseline(demo):
    demo.connection.execute("UPDATE market_totals SET revenue=1200 WHERE market='East' AND sales_month='2025-02'")

    def check_candidate(context):
        assert context["draft"][0]["statement"] == "Revenue increased from 1000 to 1200."
        return review("accept", "The observed increase disproves the premise.", 0)

    result = ask(demo, [delegate("Check both totals."),
                        query("SELECT b.revenue AS baseline, c.revenue AS comparison, c.revenue-b.revenue AS delta "
                              "FROM market_totals b JOIN market_totals c ON b.market=c.market "
                              "WHERE b.market='East' AND b.sales_month='2025-01' AND c.sales_month='2025-02'"),
                        draft(("Revenue [[movement:e1:0:2]] from [[result:e1:0:0]] to [[result:e1:0:1]].", "e1")),
                        check_candidate], question="Why did East revenue fall from Jan to Feb?")
    assert result["status"] == "complete"
    assert (result["sql_attempts"], result["sandbox_runs"]) == (1, 0)


def test_reviewer_blocks_unsupported_claim(db):
    result = ask(db, [delegate("Measure the decline."), query(VISIT_TOTALS),
                      draft(VISIT_CHANGE, ("Advertising drove the loss.", "e1")),
                      review("accept_with_gap", "Advertising is unmeasured in this data.", 0)])
    assert result["status"] == "partial"
    assert result["answer"] == "Visits decreased from 100 to 85."
    assert "advertising" not in result["answer"]


def test_missing_docker_can_recover_with_sql(demo):
    def unavailable(*args):
        raise SandboxUnavailable("Start Docker and build the worker.")

    def alternative(context):
        assert context["remaining_calculations"] == 0
        assert "Docker" in context["latest_issue"]
        return delegate("Retrieve a database calculation of the change.")

    result = ask(demo, [*baseline("East"), alternative,
                        query("SELECT SUM(CASE WHEN sales_month='2025-02' THEN revenue ELSE -revenue END) "
                              "AS delta FROM market_totals WHERE market='East'"),
                        draft(("Revenue [[movement:e2:0:0]] by [[result:e2:0:0]] in signed terms.", "e2")),
                        review("accept", "The SQL result supports the measured change.", 0)], sandbox=unavailable)
    assert result["status"] == "complete"
    assert len(result["evidence"]) == 2 and result["citations"] == ["e2"]


def test_worker_receives_only_assigned_data(docker_runner, monkeypatch):
    monkeypatch.setenv("ANALYST_TEST_HOST_ONLY", "fixture")
    code = """
import os
assert os.getuid() == 65534
assert "ANALYST_TEST_HOST_ONLY" not in os.environ
assert not os.path.exists("/var/run/docker.sock")
assert os.listdir("/sys/class/net") == ["lo"]
assert os.statvfs("/").f_flag & os.ST_RDONLY
assert list(datasets) == ["e1"]
result = datasets["e1"]
"""
    item = Evidence(id="e1", title="Input", columns=["value"], rows=[[42]])
    result = docker_runner(RunPython(title="Check input", code=code), {"e1": item}, "e2", 10)
    assert result.rows == [[42]] and result.sources == ["e1"]


@pytest.mark.parametrize(("code", "error"), [
    ('print("x" * 70000, flush=True)', "output limit"),
    ("import time\ntime.sleep(10)", "timed out"),
])
def test_worker_bounds_and_cleanup(docker_runner, code, error, monkeypatch):
    worker_id = uuid4()
    monkeypatch.setattr("app.services.sandbox.uuid4", lambda: worker_id)
    with pytest.raises(SandboxError, match=error):
        docker_runner(RunPython(title="Check limits", code=code), {}, "e1", 4)
    result = subprocess.run(["docker", "ps", "-a", "--filter", f"name=analyst-{worker_id.hex}",
                             "--format", "{{.Names}}"], check=True, capture_output=True)
    assert not result.stdout.strip()


