"""Typed Pydantic schemas and LangGraph state definition for the analyst agent."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field

ToolName = Literal[
    "list_tables_and_schemas",
    "run_sql",
    "run_python",
    "check_mcp_coverage",
]


class RouteDecision(BaseModel):
    """Router output classifying a question into the fast or investigation path."""

    path: Literal["fast", "investigation"]
    reason: str
    players: list[str] = Field(default_factory=list)
    start_date: str | None = None
    end_date: str | None = None
    surface: str | None = None
    tour: Literal["ATP", "WTA"] | None = None


class FastSQLPlan(BaseModel):
    """Single SQL query plan for the Tier 1 fast path."""

    sql: str
    explanation: str


class HypothesisPlan(BaseModel):
    """Next hypothesis and tool invocation inside the cyclic investigation loop."""

    hypothesis: str
    rationale: str
    tool_name: ToolName
    sql_query: str | None = None
    python_code: str | None = None
    table_filter: str | None = None
    coverage_player: str | None = None
    coverage_start_date: str | None = None
    coverage_end_date: str | None = None
    coverage_surface: str | None = None
    coverage_tour: Literal["ATP", "WTA"] | None = None


class InspectionDecision(BaseModel):
    """Evaluation of a hypothesis execution result."""

    verdict: Literal["supported", "refuted", "inconclusive", "error"]
    key_finding: str
    action: Literal["pivot", "synthesize"]
    next_angle: str | None = None


class StepRecord(BaseModel):
    """Persisted record of one investigation iteration."""

    iteration: int
    hypothesis: str
    rationale: str
    tool_name: str
    tool_args: dict[str, Any]
    tool_ok: bool
    output_summary: str
    saved_charts: list[str] = Field(default_factory=list)
    verdict: str
    key_finding: str
    action: str
    next_angle: str | None = None


class AgentResult(BaseModel):
    """Final output returned by `run_analyst()`."""

    question: str
    path: str
    answer: str
    coverage_reports: list[dict[str, Any]] = Field(default_factory=list)
    steps: list[StepRecord] = Field(default_factory=list)
    saved_charts: list[str] = Field(default_factory=list)
    trace_path: str


class AnalystState(TypedDict, total=False):
    """LangGraph state dictionary passed across nodes."""

    question: str
    max_iterations: int
    route: RouteDecision
    iteration: int
    coverage_reports: list[dict[str, Any]]
    current_plan: HypothesisPlan
    current_tool_args: dict[str, Any]
    current_tool_result: dict[str, Any]
    steps: list[StepRecord]
    saved_charts: list[str]
    last_decision: InspectionDecision
    final_answer: str
