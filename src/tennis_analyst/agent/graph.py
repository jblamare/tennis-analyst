"""LangGraph workflow implementing Fast Path and bounded cyclic Investigation Loop."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from langgraph.graph import END, START, StateGraph

from tennis_analyst.agent.llm import LLMClient, create_llm_client
from tennis_analyst.agent.prompts import (
    DEFAULT_COVERAGE_NOTE,
    SYSTEM_INSTRUCTION,
    build_fast_answer_prompt,
    build_fast_sql_prompt,
    build_hypothesize_prompt,
    build_inspect_prompt,
    build_router_prompt,
    build_synthesize_prompt,
)
from tennis_analyst.agent.state import (
    AgentResult,
    AnalystState,
    FastSQLPlan,
    HypothesisPlan,
    InspectionDecision,
    RouteDecision,
    StepRecord,
)
from tennis_analyst.agent.tools import AgentToolbox
from tennis_analyst.agent.trace import TraceLogger
from tennis_analyst.config import Settings, get_settings
from tennis_analyst.db import connect

EventCallback = Callable[[str, dict[str, Any]], None]


def _load_db_coverage(db_path: Any) -> tuple[str, str, str]:
    """Read `ingest_metadata` (if present) for dynamic prompt coverage & date defaults."""
    default_start = "1967-01-01"
    default_end = "2026-12-31"
    try:
        with connect(db_path, read_only=True) as conn:
            has_meta = conn.execute(
                """
                SELECT COUNT(*)
                FROM information_schema.tables
                WHERE table_schema = 'main' AND table_name = 'ingest_metadata'
                """
            ).fetchone()[0]
            if not has_meta:
                return DEFAULT_COVERAGE_NOTE, default_start, default_end
            meta = dict(conn.execute("SELECT key, value FROM ingest_metadata").fetchall())
    except Exception:  # noqa: BLE001
        return DEFAULT_COVERAGE_NOTE, default_start, default_end

    parts: list[str] = []
    for key, label in (
        ("tml_atp_years", "ATP TML"),
        ("tml_wta_years", "WTA TML"),
        ("mcp_atp_years", "ATP MCP"),
        ("mcp_wta_years", "WTA MCP"),
    ):
        if meta.get(key):
            parts.append(f"{label}: {meta[key]}")
    note = ", ".join(parts) if parts else DEFAULT_COVERAGE_NOTE
    return note, meta.get("min_match_date", default_start), meta.get("max_match_date", default_end)


def _extract_tool_args(plan: HypothesisPlan) -> dict[str, Any]:
    if plan.tool_name == "run_sql":
        return {"query": plan.sql_query or ""}
    if plan.tool_name == "run_python":
        return {"code": plan.python_code or ""}
    if plan.tool_name == "list_tables_and_schemas":
        return {"table_filter": plan.table_filter}
    if plan.tool_name == "check_mcp_coverage":
        return {
            "player": plan.coverage_player or "",
            "start_date": plan.coverage_start_date or "2024-01-01",
            "end_date": plan.coverage_end_date or "2026-12-31",
            "surface": plan.coverage_surface,
            "tour": plan.coverage_tour,
        }
    return {}


def _summarize_tool_result(tool_name: str, result: dict[str, Any]) -> str:
    if not result.get("ok"):
        err = result.get("error") or result.get("stderr") or "unknown error"
        return f"ERROR: {str(err)[:1500]}"
    if tool_name == "run_sql":
        return str(result.get("table", ""))[:2000]
    if tool_name == "run_python":
        parts: list[str] = []
        stdout = str(result.get("stdout", "")).strip()
        stderr = str(result.get("stderr", "")).strip()
        if stdout:
            parts.append(stdout[:1800])
        if stderr:
            parts.append(f"[stderr]\n{stderr[:400]}")
        charts = result.get("saved_charts") or []
        if charts:
            parts.append("Saved charts: " + ", ".join(charts))
        return "\n".join(parts) or "(no output)"
    return json.dumps(result, default=str)[:2000]


def build_analyst_graph(
    *,
    llm: LLMClient,
    toolbox: AgentToolbox,
    tracer: TraceLogger,
    on_event: EventCallback | None = None,
) -> Any:
    """Compile and return the LangGraph StateGraph for the tennis analyst agent."""

    coverage_note, default_start_date, default_end_date = _load_db_coverage(toolbox.db_path)

    def emit(event: str, payload: dict[str, Any]) -> None:
        if on_event is not None:
            on_event(event, payload)

    def route_query(state: AnalystState) -> dict[str, Any]:
        decision = llm.generate_structured(
            build_router_prompt(state["question"], coverage_note=coverage_note),
            RouteDecision,
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.0,
        )
        data = decision.model_dump()
        tracer.log("route", **data)
        emit("route", data)
        return {"route": decision}

    def pick_path(state: AnalystState) -> str:
        return "fast" if state["route"].path == "fast" else "investigation"

    def fast_path(state: AnalystState) -> dict[str, Any]:
        question = state["question"]
        sql_plan = llm.generate_structured(
            build_fast_sql_prompt(question, coverage_note=coverage_note),
            FastSQLPlan,
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.0,
        )
        sql_result = toolbox.run_sql(sql_plan.sql)
        tracer.log(
            "fast_sql",
            attempt=1,
            sql=sql_plan.sql,
            explanation=sql_plan.explanation,
            ok=sql_result.get("ok"),
            shown_rows=sql_result.get("shown_rows"),
            error=sql_result.get("error"),
        )
        emit("fast_sql", {"attempt": 1, "sql": sql_plan.sql, "ok": sql_result.get("ok")})

        needs_retry = (not sql_result.get("ok")) or (sql_result.get("shown_rows", 0) == 0)
        if needs_retry:
            feedback = (
                f"SQL error: {sql_result.get('error')}"
                if not sql_result.get("ok")
                else "Query succeeded but returned 0 rows."
            )
            sql_plan = llm.generate_structured(
                build_fast_sql_prompt(
                    question,
                    previous_sql=sql_plan.sql,
                    feedback=feedback,
                    coverage_note=coverage_note,
                ),
                FastSQLPlan,
                system_instruction=SYSTEM_INSTRUCTION,
                temperature=0.0,
            )
            sql_result = toolbox.run_sql(sql_plan.sql)
            tracer.log(
                "fast_sql",
                attempt=2,
                sql=sql_plan.sql,
                explanation=sql_plan.explanation,
                ok=sql_result.get("ok"),
                shown_rows=sql_result.get("shown_rows"),
                error=sql_result.get("error"),
            )
            emit("fast_sql", {"attempt": 2, "sql": sql_plan.sql, "ok": sql_result.get("ok")})

        answer = llm.generate_text(
            build_fast_answer_prompt(question, sql_plan.sql, sql_result),
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.0,
        )
        tracer.log("synthesize", path="fast", answer=answer)
        emit("synthesize", {"path": "fast"})
        return {"final_answer": answer}

    def coverage_check(state: AnalystState) -> dict[str, Any]:
        route = state["route"]
        start_date = route.start_date or default_start_date
        end_date = route.end_date or default_end_date
        reports: list[dict[str, Any]] = []

        for player in route.players:
            report = toolbox.check_mcp_coverage(
                player=player,
                start_date=start_date,
                end_date=end_date,
                surface=route.surface,
                tour=route.tour,
            )
            reports.append(report)
            tracer.log("coverage_check", player=player, report=report)
            emit("coverage_check", {"player": player, "report": report})

        return {
            "coverage_reports": reports,
            "iteration": 0,
            "steps": [],
            "saved_charts": [],
        }

    def hypothesize(state: AnalystState) -> dict[str, Any]:
        iteration = state.get("iteration", 0) + 1
        max_iterations = state.get("max_iterations", 6)
        last_decision = state.get("last_decision")
        last_next_angle = last_decision.next_angle if last_decision else None

        plan = llm.generate_structured(
            build_hypothesize_prompt(
                state["question"],
                iteration=iteration,
                max_iterations=max_iterations,
                coverage_reports=state.get("coverage_reports", []),
                steps=state.get("steps", []),
                last_next_angle=last_next_angle,
                coverage_note=coverage_note,
            ),
            HypothesisPlan,
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.2,
        )
        tracer.log("hypothesize", iteration=iteration, **plan.model_dump())
        emit(
            "hypothesize",
            {
                "iteration": iteration,
                "max_iterations": max_iterations,
                "hypothesis": plan.hypothesis,
                "tool_name": plan.tool_name,
            },
        )
        return {"iteration": iteration, "current_plan": plan}

    def execute(state: AnalystState) -> dict[str, Any]:
        plan = state["current_plan"]
        tool_args = _extract_tool_args(plan)
        started = time.perf_counter()
        result = toolbox.dispatch(plan.tool_name, tool_args)
        duration_ms = round((time.perf_counter() - started) * 1000.0, 1)

        saved_charts = list(state.get("saved_charts", []))
        new_charts = result.get("saved_charts") or []
        for chart_path in new_charts:
            if chart_path not in saved_charts:
                saved_charts.append(chart_path)

        tracer.log(
            "execute",
            iteration=state["iteration"],
            tool_name=plan.tool_name,
            tool_args=tool_args,
            ok=result.get("ok"),
            duration_ms=duration_ms,
            saved_charts=new_charts,
            output_summary=_summarize_tool_result(plan.tool_name, result),
        )
        emit(
            "execute",
            {
                "iteration": state["iteration"],
                "tool_name": plan.tool_name,
                "tool_args": tool_args,
                "ok": result.get("ok"),
                "duration_ms": duration_ms,
                "saved_charts": new_charts,
            },
        )
        return {
            "current_tool_args": tool_args,
            "current_tool_result": result,
            "saved_charts": saved_charts,
        }

    def inspect_and_pivot(state: AnalystState) -> dict[str, Any]:
        iteration = state["iteration"]
        max_iterations = state.get("max_iterations", 6)
        plan = state["current_plan"]
        tool_result = state["current_tool_result"]
        prior_steps = list(state.get("steps", []))

        decision = llm.generate_structured(
            build_inspect_prompt(
                state["question"],
                iteration=iteration,
                max_iterations=max_iterations,
                plan=plan,
                tool_result=tool_result,
                steps=prior_steps,
            ),
            InspectionDecision,
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.1,
        )

        record = StepRecord(
            iteration=iteration,
            hypothesis=plan.hypothesis,
            rationale=plan.rationale,
            tool_name=plan.tool_name,
            tool_args=state.get("current_tool_args", {}),
            tool_ok=bool(tool_result.get("ok")),
            output_summary=_summarize_tool_result(plan.tool_name, tool_result),
            saved_charts=list(tool_result.get("saved_charts") or []),
            verdict=decision.verdict,
            key_finding=decision.key_finding,
            action=decision.action,
            next_angle=decision.next_angle,
        )
        updated_steps = [*prior_steps, record]

        tracer.log("inspect_and_pivot", iteration=iteration, **decision.model_dump())
        emit(
            "inspect_and_pivot",
            {
                "iteration": iteration,
                "verdict": decision.verdict,
                "key_finding": decision.key_finding,
                "action": decision.action,
                "next_angle": decision.next_angle,
            },
        )
        return {"steps": updated_steps, "last_decision": decision}

    def should_continue(state: AnalystState) -> str:
        decision = state["last_decision"]
        if decision.action == "pivot" and state["iteration"] < state.get("max_iterations", 6):
            return "hypothesize"
        return "synthesize"

    def synthesize(state: AnalystState) -> dict[str, Any]:
        answer = llm.generate_text(
            build_synthesize_prompt(
                state["question"],
                coverage_reports=state.get("coverage_reports", []),
                steps=state.get("steps", []),
                saved_charts=state.get("saved_charts", []),
            ),
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.2,
        )
        tracer.log(
            "synthesize",
            path="investigation",
            iterations=state.get("iteration", 0),
            saved_charts=state.get("saved_charts", []),
            answer=answer,
        )
        emit("synthesize", {"path": "investigation", "iterations": state.get("iteration", 0)})
        return {"final_answer": answer}

    workflow = StateGraph(AnalystState)
    workflow.add_node("route_query", route_query)
    workflow.add_node("fast_path", fast_path)
    workflow.add_node("coverage_check", coverage_check)
    workflow.add_node("hypothesize", hypothesize)
    workflow.add_node("execute", execute)
    workflow.add_node("inspect_and_pivot", inspect_and_pivot)
    workflow.add_node("synthesize", synthesize)

    workflow.add_edge(START, "route_query")
    workflow.add_conditional_edges(
        "route_query",
        pick_path,
        {"fast": "fast_path", "investigation": "coverage_check"},
    )
    workflow.add_edge("fast_path", END)
    workflow.add_edge("coverage_check", "hypothesize")
    workflow.add_edge("hypothesize", "execute")
    workflow.add_edge("execute", "inspect_and_pivot")
    workflow.add_conditional_edges(
        "inspect_and_pivot",
        should_continue,
        {"hypothesize": "hypothesize", "synthesize": "synthesize"},
    )
    workflow.add_edge("synthesize", END)
    return workflow.compile()


def run_analyst(
    question: str,
    *,
    settings: Settings | None = None,
    llm: LLMClient | None = None,
    max_iterations: int = 6,
    model_override: str | None = None,
    on_event: EventCallback | None = None,
) -> AgentResult:
    """Execute the full analyst workflow for `question` and log a JSONL trace."""
    cfg = settings or get_settings()
    client = llm or create_llm_client(cfg, model_override=model_override)
    toolbox = AgentToolbox(db_path=cfg.db_path, outputs_dir=cfg.outputs_dir)
    tracer = TraceLogger(traces_dir=cfg.traces_dir)
    graph = build_analyst_graph(llm=client, toolbox=toolbox, tracer=tracer, on_event=on_event)

    tracer.log(
        "run_start",
        question=question,
        provider=client.provider,
        model=client.model,
        max_iterations=max_iterations,
    )
    try:
        final_state = graph.invoke(
            {
                "question": question,
                "max_iterations": max_iterations,
            }
        )
    except Exception as exc:
        tracer.log("run_end", status="error", error=str(exc))
        raise

    route = final_state["route"]
    result = AgentResult(
        question=question,
        path=route.path,
        answer=final_state.get("final_answer", ""),
        coverage_reports=final_state.get("coverage_reports", []),
        steps=final_state.get("steps", []),
        saved_charts=final_state.get("saved_charts", []),
        trace_path=str(tracer.path),
    )
    tracer.log(
        "run_end",
        status="ok",
        path=result.path,
        iterations=len(result.steps),
        saved_charts=result.saved_charts,
    )
    return result
