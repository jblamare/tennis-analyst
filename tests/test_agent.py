"""Offline unit tests for the LangGraph tennis analyst workflow and JSONL tracing."""

from __future__ import annotations

import json
from collections import deque
from datetime import date
from pathlib import Path
from typing import Any, TypeVar

import duckdb
from pydantic import BaseModel

from tennis_analyst.agent.graph import run_analyst
from tennis_analyst.agent.state import (
    FastSQLPlan,
    HypothesisPlan,
    InspectionDecision,
    RouteDecision,
)
from tennis_analyst.config import Settings
from tennis_analyst.players import (
    build_player_resolution,
    compact_player_name,
    normalize_player_name,
)

T = TypeVar("T", bound=BaseModel)


class FakeLLMClient:
    """Scripted LLMClient for deterministic LangGraph workflow tests."""

    provider = "fake"
    model = "fake-model"

    def __init__(
        self,
        *,
        structured: list[BaseModel],
        texts: list[str],
    ) -> None:
        self._structured: deque[BaseModel] = deque(structured)
        self._texts: deque[str] = deque(texts)

    def generate_text(
        self,
        prompt: str,
        *,
        system_instruction: str | None = None,
        temperature: float | None = None,
    ) -> str:
        assert prompt
        return self._texts.popleft()

    def generate_structured(
        self,
        prompt: str,
        schema: type[T],
        *,
        system_instruction: str | None = None,
        temperature: float | None = None,
    ) -> T:
        assert prompt
        item = self._structured.popleft()
        assert isinstance(item, schema), f"Expected {schema}, got {type(item)}"
        return item


def _make_settings(tmp_path: Path) -> Settings:
    db_path = tmp_path / "tennis.duckdb"
    with duckdb.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE tml_players (
                tour VARCHAR,
                player_id VARCHAR,
                player VARCHAR,
                atpname VARCHAR,
                canonical_name VARCHAR,
                norm_name VARCHAR,
                compact_name VARCHAR,
                atp_norm_name VARCHAR,
                player_norm_name VARCHAR
            )
            """
        )
        for pid, name in [("A0E2", "Carlos Alcaraz"), ("S0AG", "Jannik Sinner")]:
            conn.execute(
                "INSERT INTO tml_players VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    "ATP",
                    pid,
                    name,
                    name,
                    name,
                    normalize_player_name(name),
                    compact_player_name(name),
                    normalize_player_name(name),
                    normalize_player_name(name),
                ],
            )
        conn.execute(
            """
            CREATE TABLE tml_matches (
                tour VARCHAR,
                tourney_id VARCHAR,
                match_num INTEGER,
                surface VARCHAR,
                tourney_date_dt DATE,
                season INTEGER,
                winner_id VARCHAR,
                winner_name VARCHAR,
                winner_norm_name VARCHAR,
                loser_id VARCHAR,
                loser_name VARCHAR,
                loser_norm_name VARCHAR
            )
            """
        )
        conn.execute(
            "INSERT INTO tml_matches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                "ATP",
                "2026-580",
                1,
                "Hard",
                date(2026, 1, 12),
                2026,
                "A0E2",
                "Carlos Alcaraz",
                "carlos alcaraz",
                "S0AG",
                "Jannik Sinner",
                "jannik sinner",
            ],
        )
        conn.execute(
            """
            CREATE TABLE mcp_matches (
                tour VARCHAR,
                match_id VARCHAR,
                player_1 VARCHAR,
                player_2 VARCHAR,
                player_1_norm_name VARCHAR,
                player_2_norm_name VARCHAR,
                surface VARCHAR,
                match_date DATE,
                season INTEGER
            )
            """
        )
        conn.execute(
            "INSERT INTO mcp_matches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                "ATP",
                "20260115-M-AO-R32-Carlos_Alcaraz-Jannik_Sinner",
                "Carlos Alcaraz",
                "Jannik Sinner",
                "carlos alcaraz",
                "jannik sinner",
                "Hard",
                date(2026, 1, 15),
                2026,
            ],
        )
        build_player_resolution(conn)

    return Settings(
        GEMINI_API_KEY="test-key",
        TENNIS_ANALYST_DB_PATH=db_path,
        TENNIS_ANALYST_RAW_DIR=tmp_path / "raw",
        TENNIS_ANALYST_OUTPUTS_DIR=tmp_path / "outputs",
        TENNIS_ANALYST_TRACES_DIR=tmp_path / "traces",
    )


def _read_trace(path: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


def test_fast_path_and_single_retry(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    llm = FakeLLMClient(
        structured=[
            RouteDecision(path="fast", reason="simple match count", players=["Carlos Alcaraz"]),
            FastSQLPlan(sql="SELECT nonexistent_col FROM tml_matches", explanation="bad first try"),
            FastSQLPlan(
                sql="SELECT COUNT(*) AS matches FROM tml_matches WHERE season = 2026",
                explanation="fixed query",
            ),
        ],
        texts=["Alcaraz played 1 match in 2026."],
    )

    result = run_analyst("How many matches did Alcaraz play in 2026?", settings=settings, llm=llm)
    assert result.path == "fast"
    assert "1 match" in result.answer

    events = [r["event"] for r in _read_trace(result.trace_path)]
    assert events == ["run_start", "route", "fast_sql", "fast_sql", "synthesize", "run_end"]


def test_investigation_loop_pivots_and_saves_chart(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    llm = FakeLLMClient(
        structured=[
            RouteDecision(
                path="investigation",
                reason="tactical question",
                players=["Carlos Alcaraz"],
                start_date="2026-01-01",
                end_date="2026-12-31",
                surface="Hard",
            ),
            HypothesisPlan(
                hypothesis="Check total matches first",
                rationale="baseline check",
                tool_name="run_sql",
                sql_query="SELECT COUNT(*) AS n FROM tml_matches",
            ),
            InspectionDecision(
                verdict="refuted",
                key_finding="Only 1 match found; need deeper Python analysis",
                action="pivot",
                next_angle="plot breakdown with python",
            ),
            HypothesisPlan(
                hypothesis="Generate chart summarizing match count",
                rationale="visual evidence",
                tool_name="run_python",
                python_code=(
                    "plt.figure(figsize=(3, 2))\n"
                    "plt.bar(['Hard'], [1])\n"
                    "save_chart('summary.png')\n"
                ),
            ),
            InspectionDecision(
                verdict="supported",
                key_finding="Generated summary chart",
                action="synthesize",
            ),
        ],
        texts=["Synthesized finding with 1/1 (100.0%) coverage and summary.png."],
    )

    result = run_analyst("Why did Alcaraz win on Hard in 2026?", settings=settings, llm=llm)
    assert result.path == "investigation"
    assert len(result.coverage_reports) == 1
    assert result.coverage_reports[0]["mcp_matches_linked_to_tml"] == 1
    assert len(result.steps) == 2
    assert result.steps[0].verdict == "refuted"
    assert result.steps[1].verdict == "supported"
    assert len(result.saved_charts) == 1
    assert Path(result.saved_charts[0]).exists()

    events = [r["event"] for r in _read_trace(result.trace_path)]
    assert events == [
        "run_start",
        "route",
        "coverage_check",
        "hypothesize",
        "execute",
        "inspect_and_pivot",
        "hypothesize",
        "execute",
        "inspect_and_pivot",
        "synthesize",
        "run_end",
    ]


def test_investigation_loop_respects_max_iterations(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    llm = FakeLLMClient(
        structured=[
            RouteDecision(path="investigation", reason="open-ended", players=["Alcaraz"]),
            HypothesisPlan(
                hypothesis="H1",
                rationale="R1",
                tool_name="run_sql",
                sql_query="SELECT 1 AS a",
            ),
            InspectionDecision(verdict="inconclusive", key_finding="K1", action="pivot", next_angle="A2"),
            HypothesisPlan(
                hypothesis="H2",
                rationale="R2",
                tool_name="run_sql",
                sql_query="SELECT 2 AS a",
            ),
            InspectionDecision(verdict="inconclusive", key_finding="K2", action="pivot", next_angle="A3"),
        ],
        texts=["Reached max iterations and synthesized."],
    )

    result = run_analyst(
        "Explain tactical patterns",
        settings=settings,
        llm=llm,
        max_iterations=2,
    )
    assert len(result.steps) == 2
    assert result.answer == "Reached max iterations and synthesized."
