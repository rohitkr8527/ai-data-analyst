from typing import Literal

from pydantic import BaseModel, Field


Cell = str | int | float | bool | None


class Turn(BaseModel):
    question: str = Field(max_length=1000)
    answer: str = Field(max_length=2500)


class QuestionRequest(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    history: list[Turn] = Field(default_factory=list, max_length=3)


class Evidence(BaseModel):
    id: str
    title: str
    objective: str | None = None
    sql: str | None = None
    code: str | None = None
    calculation: str | None = None
    columns: list[str]
    rows: list[list[Cell]]
    duration_ms: int = 0
    sources: list[str] = Field(default_factory=list)


class Finding(BaseModel):
    statement: str
    evidence_id: str
    evidence_ids: list[str] = Field(default_factory=list)


class Step(BaseModel):
    agent: Literal["planner", "sql", "python", "reviewer"]
    detail: str
    evidence_id: str | None = None


class AnalysisResponse(BaseModel):
    status: Literal["complete", "partial", "clarification", "empty", "unsupported"] = "partial"
    answer: str = ""
    findings: list[Finding] = Field(default_factory=list)
    steps: list[Step] = Field(default_factory=list)
    sandbox_runs: int = 0
    evidence: list[Evidence] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    sql_attempts: int = 0
    model_calls: int = 0
    model_tokens: int = 0


class RequestData(BaseModel):
    """Delegate one analytical question to the SQL analyst."""

    objective: str = Field(min_length=3, max_length=1000)
    delivery: Literal["table", "investigate"]
    evidence_ids: list[str] = Field(default_factory=list, max_length=6)


class RequestAnalysis(BaseModel):
    """Assign one calculation or hypothesis test using existing evidence IDs."""
    objective: str = Field(min_length=3, max_length=1000)
    datasets: list[str] = Field(min_length=1, max_length=6)


class ComparePeriods(BaseModel):
    """Compare the totals of an additive metric using explicit period labels and metric values."""

    dataset: str
    period_column: str
    baseline: str
    comparison: str
    metric_column: str


class DecomposeRevenue(ComparePeriods):
    """Measure revenue volume, mix and price effects from one row per product and period with units and revenue."""

    product_column: str
    units_column: str


class Unavailable(BaseModel):
    """Explain which data or definition is missing for the assigned objective."""

    reason: str = Field(min_length=3, max_length=400)


class RunQuery(BaseModel):
    """Retrieve the assigned evidence with one MySQL SELECT."""

    title: str = Field(min_length=1, max_length=100)
    sql: str = Field(min_length=1, max_length=8000)


class RunPython(BaseModel):
    """Compute a pandas result table in the sandbox."""
    title: str = Field(min_length=1, max_length=100)
    code: str = Field(min_length=1, max_length=10000)


class DraftFinding(BaseModel):
    statement: str = Field(min_length=3, max_length=1400)
    evidence_ids: list[str] = Field(min_length=1, max_length=6)


class SubmitAnswer(BaseModel):
    """Submit an ordered draft of the answer for evidence review."""

    findings: list[DraftFinding] = Field(min_length=1, max_length=5)


class Review(BaseModel):
    """Review the answer and identify supported paragraphs and any remaining gap."""

    decision: Literal["accept", "accept_with_gap", "reject"]
    supported: list[int] = Field(max_length=5, description="Zero-based indices of supported paragraphs.")
    reason: str = Field(min_length=3, max_length=500)
    next_check: str | None = Field(default=None, min_length=3, max_length=500,
                                   description="One feasible check or correction, if it could materially improve the answer.")


class Stop(BaseModel):
    """Ask for clarification, state a missing input, or identify an unsupported question."""
    status: Literal["clarification", "partial", "unsupported"]
    reason: str = Field(min_length=3, max_length=500)
