"""CLI entry point for tennis-analyst."""

from __future__ import annotations

from typing import Any

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from tennis_analyst.agent.graph import run_analyst
from tennis_analyst.config import get_settings
from tennis_analyst.db import connect, list_tables
from tennis_analyst.ingest.pipeline import run_sync
from tennis_analyst.players import check_mcp_coverage

app = typer.Typer(help="Local-first ATP & WTA tennis analyst data layer and agent CLI.")
console = Console()


def _parse_years(years_str: str | None) -> list[int] | None:
    if not years_str:
        return None
    try:
        years = [int(part.strip()) for part in years_str.split(",") if part.strip()]
    except ValueError as exc:
        raise typer.BadParameter(f"Invalid --years value: {years_str!r}") from exc
    if not years:
        raise typer.BadParameter("--years must contain at least one year")
    return years


def _parse_tours(tours_str: str | None) -> list[str] | None:
    if not tours_str:
        return None
    tours = [part.strip().upper() for part in tours_str.split(",") if part.strip()]
    if not tours:
        raise typer.BadParameter("--tours must contain at least one tour ('ATP' or 'WTA')")
    return tours


@app.command()
def sync(
    years: str | None = typer.Option(
        None,
        "--years",
        help="Comma-separated years to ingest (default: all available years).",
    ),
    tours: str | None = typer.Option(
        None,
        "--tours",
        help="Comma-separated tours to ingest (default: ATP,WTA).",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Re-download raw CSVs even if cached metadata matches.",
    ),
    download_only: bool = typer.Option(
        False,
        "--download-only",
        help="Only download raw CSV files without building DuckDB.",
    ),
    skip_download: bool = typer.Option(
        False,
        "--skip-download",
        help="Build DuckDB from existing cached CSV files under data/raw/.",
    ),
) -> None:
    """Download TennisMyLife & Match Charting Project CSVs and build DuckDB."""
    settings = get_settings()
    parsed_years = _parse_years(years)
    parsed_tours = _parse_tours(tours)
    result = run_sync(
        settings,
        years=parsed_years,
        tours=parsed_tours,
        force=force,
        download_only=download_only,
        skip_download=skip_download,
    )

    if result["downloaded"]:
        console.print(
            f"[green]Downloaded[/green] {len(result['downloaded']['tml'])} TML files "
            f"and {len(result['downloaded']['mcp'])} MCP files to {settings.raw_dir}."
        )

    if result["tables"]:
        table = Table(title=f"DuckDB Tables ({settings.db_path})")
        table.add_column("Table", style="cyan")
        table.add_column("Rows", justify="right", style="green")
        for name, count in sorted(result["tables"].items()):
            table.add_row(name, f"{count:,}")
        console.print(table)


@app.command()
def tables() -> None:
    """List DuckDB tables, row counts, and column counts."""
    settings = get_settings()
    with connect(settings.db_path, read_only=True) as conn:
        info = list_tables(conn)

    table = Table(title=f"DuckDB Schema Summary ({settings.db_path})")
    table.add_column("Table", style="cyan")
    table.add_column("Rows", justify="right", style="green")
    table.add_column("Columns", justify="right")
    for entry in info:
        table.add_row(entry["name"], f"{entry['row_count']:,}", str(len(entry["columns"])))
    console.print(table)


@app.command()
def coverage(
    player: str = typer.Argument(..., help="Player name (full name or last name)."),
    start: str = typer.Option("1967-01-01", "--start", help="Start date (YYYY-MM-DD)."),
    end: str = typer.Option("2026-12-31", "--end", help="End date (YYYY-MM-DD)."),
    surface: str | None = typer.Option(None, "--surface", help="Optional surface filter."),
    tour: str | None = typer.Option(None, "--tour", help="Optional tour filter (ATP or WTA)."),
) -> None:
    """Check Tier 1 (TML) vs. Tier 2 (MCP) match coverage for a player."""
    settings = get_settings()
    with connect(settings.db_path, read_only=True) as conn:
        report = check_mcp_coverage(conn, player, start, end, surface=surface, tour=tour)

    table = Table(title=f"MCP Coverage: {report.player_name} ({report.tour}, {report.player_id})")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", justify="right")
    table.add_row("Tour", report.tour)
    table.add_row("Window", f"{report.start_date} to {report.end_date}")
    table.add_row("Surface", report.surface or "All")
    table.add_row("TML Matches (Tier 1)", str(report.tml_matches))
    table.add_row("MCP Linked Matches (Tier 2)", str(report.mcp_matches_linked_to_tml))
    table.add_row("MCP Total Matches", str(report.mcp_matches_total))
    table.add_row("Unmatched MCP Matches", str(report.unmatched_mcp_matches))
    table.add_row("Coverage %", f"{report.coverage_pct:.1f}%")
    console.print(table)
    console.print(report.summary)


@app.command()
def ask(
    question: str = typer.Argument(..., help="Factual or open-ended tactical tennis question."),
    max_iterations: int = typer.Option(
        6,
        "--max-iterations",
        min=1,
        max=12,
        help="Max investigation loop iterations.",
    ),
    model: str | None = typer.Option(
        None,
        "--model",
        help="Override GEMINI_MODEL for this query.",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help="Show SQL queries / Python code executed during each step.",
    ),
) -> None:
    """Ask the LangGraph tennis analyst agent a factual or tactical question."""
    settings = get_settings()

    def on_event(event: str, payload: dict[str, Any]) -> None:
        if event == "route":
            console.print(f"[bold cyan]Route:[/bold cyan] {payload['path']} — {payload['reason']}")
        elif event == "fast_sql":
            status = "[green]ok[/green]" if payload.get("ok") else "[red]err[/red]"
            console.print(f"  [dim]fast_sql attempt {payload['attempt']}:[/dim] {status}")
            if verbose:
                console.print(f"[dim]{payload.get('sql', '')}[/dim]")
        elif event == "coverage_check":
            report = payload.get("report", {})
            if report.get("ok"):
                console.print(f"  [cyan]Coverage:[/cyan] {report.get('summary')}")
            else:
                console.print(
                    f"  [yellow]Coverage ({payload.get('player')}):[/yellow] {report.get('error')}"
                )
        elif event == "hypothesize":
            console.print(
                f"\n[bold magenta]Iteration {payload['iteration']}/{payload['max_iterations']}[/bold magenta] "
                f"({payload['tool_name']}): {payload['hypothesis']}"
            )
        elif event == "execute":
            status = "[green]ok[/green]" if payload.get("ok") else "[red]err[/red]"
            console.print(f"  [dim]Executed {payload['tool_name']} in {payload['duration_ms']}ms:[/dim] {status}")
            if verbose:
                args = payload.get("tool_args", {})
                snippet = args.get("query") or args.get("code") or args
                console.print(f"[dim]{snippet}[/dim]")
            for chart in payload.get("saved_charts") or []:
                console.print(f"  [green]Saved chart:[/green] {chart}")
        elif event == "inspect_and_pivot":
            console.print(
                f"  [bold]Verdict:[/bold] {payload['verdict']} -> [bold]{payload['action']}[/bold] | "
                f"{payload['key_finding']}"
            )
            if payload.get("action") == "pivot" and payload.get("next_angle"):
                console.print(f"  [dim]Next angle: {payload['next_angle']}[/dim]")

    try:
        result = run_analyst(
            question,
            settings=settings,
            max_iterations=max_iterations,
            model_override=model,
            on_event=on_event,
        )
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print()
    console.print(Markdown(result.answer))
    if result.saved_charts:
        console.print("\n[bold green]Saved charts:[/bold green]")
        for chart_path in result.saved_charts:
            console.print(f"  - {chart_path}")
    console.print(f"\n[dim]Trace saved to: {result.trace_path}[/dim]")


if __name__ == "__main__":
    app()
