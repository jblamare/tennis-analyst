"""Core read-only DuckDB, coverage, and sandboxed Python tools for the analyst agent."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from tennis_analyst.db import connect, list_tables
from tennis_analyst.players import check_mcp_coverage as _check_mcp_coverage

_ALLOWED_FIRST_TOKENS = {
    "SELECT",
    "WITH",
    "DESCRIBE",
    "SHOW",
    "EXPLAIN",
    "SUMMARIZE",
    "VALUES",
}

_FORBIDDEN_KEYWORDS = {
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "CREATE",
    "ATTACH",
    "DETACH",
    "COPY",
    "EXPORT",
    "IMPORT",
    "LOAD",
    "INSTALL",
    "CALL",
    "PRAGMA",
    "MERGE",
    "TRUNCATE",
}

_WORD_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")

_PYTHON_PRELUDE = '''\
import json
import math
import os
import re
from pathlib import Path

import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

DB_PATH = Path(os.environ["TENNIS_DB_PATH"])
OUTPUTS_DIR = Path(os.environ["TENNIS_OUTPUTS_DIR"])
OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
conn = duckdb.connect(str(DB_PATH), read_only=True)


def save_chart(filename: str) -> str:
    safe_name = Path(filename).name
    if not safe_name:
        safe_name = "chart.png"
    if Path(safe_name).suffix.lower() not in {".png", ".svg", ".jpg", ".jpeg", ".pdf"}:
        safe_name = f"{safe_name}.png"
    dest = OUTPUTS_DIR / safe_name
    plt.tight_layout()
    plt.savefig(dest, dpi=150, bbox_inches="tight")
    plt.close()
    print(f"[saved_chart] {dest}")
    return str(dest)


try:
'''


def _truncate_text(text: str, max_chars: int = 4000) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n... [truncated {len(text) - max_chars:,} chars]"


def _strip_sql_literals_and_comments(sql: str) -> str:
    """Replace SQL comments with spaces and quoted string/identifier literals with empty quotes."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        # Line comment: -- ...
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
            continue
        # Block comment: /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            out.append(" ")
            continue
        # Single-quoted string literal
        if ch == "'":
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" '' ")
            continue
        # Double-quoted identifier
        if ch == '"':
            i += 1
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(' "" ')
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _validate_read_only_sql(query: str) -> str:
    """Validate that `query` is a single read-only SQL statement; return cleaned SQL."""
    cleaned = query.strip()
    if not cleaned:
        raise ValueError("SQL query must not be empty.")
    # Allow trailing semicolons, reject internal semicolons outside literals/comments.
    stripped_no_trailing = cleaned.rstrip(";").strip()
    sanitized = _strip_sql_literals_and_comments(stripped_no_trailing)
    if ";" in sanitized:
        raise ValueError("Only a single SQL statement is allowed.")

    tokens = _WORD_RE.findall(sanitized)
    if not tokens:
        raise ValueError("SQL query contains no recognizable statement.")
    first = tokens[0].upper()
    if first not in _ALLOWED_FIRST_TOKENS:
        raise ValueError(
            f"Only read-only queries are allowed (got leading keyword {first!r})."
        )
    for token in tokens:
        upper = token.upper()
        if upper in _FORBIDDEN_KEYWORDS:
            raise ValueError(f"Forbidden SQL keyword in read-only query: {upper!r}.")
    return stripped_no_trailing


def _format_cell(value: Any, max_len: int = 80) -> str:
    if value is None:
        return "NULL"
    text = str(value).replace("\n", " ").replace("|", "\\|")
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def _format_markdown_table(
    columns: list[str],
    rows: list[tuple[Any, ...]],
    *,
    truncated: bool = False,
    max_chars: int = 4000,
) -> str:
    if not columns:
        return "(no columns)"
    header = "| " + " | ".join(_format_cell(c, 40) for c in columns) + " |"
    sep = "| " + " | ".join("---" for _ in columns) + " |"
    lines = [header, sep]
    if not rows:
        lines.append("*(0 rows)*")
        return "\n".join(lines)
    for row in rows:
        lines.append("| " + " | ".join(_format_cell(val) for val in row) + " |")
    if truncated:
        lines.append(f"\n*(truncated — showing first {len(rows)} rows)*")
    return _truncate_text("\n".join(lines), max_chars=max_chars)


class AgentToolbox:
    """Executes the four deterministic tools available to the analyst agent."""

    def __init__(
        self,
        db_path: Path,
        outputs_dir: Path,
        python_timeout: int = 30,
    ) -> None:
        self.db_path = Path(db_path)
        self.outputs_dir = Path(outputs_dir)
        self.python_timeout = python_timeout

    def list_tables_and_schemas(self, table_filter: str | None = None) -> dict[str, Any]:
        """Inspect DuckDB base tables, row counts, and column types."""
        try:
            with connect(self.db_path, read_only=True) as conn:
                tables = list_tables(conn)
            if table_filter:
                needle = table_filter.strip().lower()
                tables = [t for t in tables if needle in t["name"].lower()]
            formatted = [
                {
                    "name": t["name"],
                    "row_count": t["row_count"],
                    "columns": [f"{col} ({dtype})" for col, dtype in t["columns"]],
                }
                for t in tables
            ]
            return {"ok": True, "tables": formatted}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def run_sql(self, query: str, max_rows: int = 25) -> dict[str, Any]:
        """Run a validated read-only DuckDB query and return a compact markdown table."""
        try:
            clean_sql = _validate_read_only_sql(query)
            with connect(self.db_path, read_only=True) as conn:
                cursor = conn.execute(clean_sql)
                columns = [desc[0] for desc in (cursor.description or [])]
                fetched = cursor.fetchmany(max_rows + 1)
            truncated = len(fetched) > max_rows
            shown = fetched[:max_rows]
            md_table = _format_markdown_table(columns, shown, truncated=truncated)
            return {
                "ok": True,
                "columns": columns,
                "shown_rows": len(shown),
                "truncated": truncated,
                "table": md_table,
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def run_python(self, code: str, timeout_seconds: int | None = None) -> dict[str, Any]:
        """Execute Python in a subprocess with read-only DuckDB and matplotlib `save_chart`."""
        if not code or not code.strip():
            return {
                "ok": False,
                "error": "Python code must not be empty.",
                "stdout": "",
                "stderr": "",
                "saved_charts": [],
            }

        timeout = timeout_seconds if timeout_seconds is not None else self.python_timeout
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        before_snapshot = {
            p.resolve(): p.stat().st_mtime_ns for p in self.outputs_dir.iterdir() if p.is_file()
        }

        indented_code = "\n".join(f"    {line}" for line in code.splitlines())
        script = f"{_PYTHON_PRELUDE}{indented_code}\nfinally:\n    conn.close()\n"

        env = {
            **os.environ,
            "MPLBACKEND": "Agg",
            "TENNIS_DB_PATH": str(self.db_path.resolve()),
            "TENNIS_OUTPUTS_DIR": str(self.outputs_dir.resolve()),
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            runner_path = Path(tmp_dir) / "analyst_script.py"
            runner_path.write_text(script, encoding="utf-8")
            try:
                proc = subprocess.run(
                    [sys.executable, str(runner_path)],
                    cwd=tmp_dir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                stdout_str = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                stderr_str = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
                return {
                    "ok": False,
                    "error": f"Python execution timed out after {timeout}s",
                    "stdout": _truncate_text(stdout_str, 4000),
                    "stderr": _truncate_text(stderr_str, 4000),
                    "saved_charts": [],
                }

        after_files = [p.resolve() for p in self.outputs_dir.iterdir() if p.is_file()]
        new_charts = sorted(
            str(p)
            for p in after_files
            if p not in before_snapshot or p.stat().st_mtime_ns != before_snapshot[p]
        )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": _truncate_text(proc.stdout, 4000),
            "stderr": _truncate_text(proc.stderr, 4000),
            "saved_charts": new_charts,
        }

    def check_mcp_coverage(
        self,
        player: str,
        start_date: str,
        end_date: str,
        surface: str | None = None,
        tour: str | None = None,
    ) -> dict[str, Any]:
        """Compare Tier 1 (TML) matches vs. Tier 2 (MCP) charted matches for a player window."""
        try:
            with connect(self.db_path, read_only=True) as conn:
                report = _check_mcp_coverage(
                    conn,
                    player,
                    start_date,
                    end_date,
                    surface=surface,
                    tour=tour,
                )
            return {"ok": True, **report.model_dump()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def dispatch(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Dispatch a tool call by name."""
        if tool_name == "list_tables_and_schemas":
            return self.list_tables_and_schemas(table_filter=args.get("table_filter"))
        if tool_name == "run_sql":
            return self.run_sql(
                query=str(args.get("query") or ""),
                max_rows=int(args.get("max_rows", 25)),
            )
        if tool_name == "run_python":
            return self.run_python(
                code=str(args.get("code") or ""),
                timeout_seconds=args.get("timeout_seconds"),
            )
        if tool_name == "check_mcp_coverage":
            return self.check_mcp_coverage(
                player=str(args.get("player") or ""),
                start_date=str(args.get("start_date") or ""),
                end_date=str(args.get("end_date") or ""),
                surface=args.get("surface"),
                tour=args.get("tour"),
            )
        return {"ok": False, "error": f"Unknown tool: {tool_name!r}"}
