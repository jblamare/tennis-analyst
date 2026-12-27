"""DuckDB connection and schema inspection helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb


def connect(db_path: Path, *, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection, creating parent directories for writable connections."""
    path = Path(db_path)
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    elif not path.exists():
        raise FileNotFoundError(
            f"Database not found at {path}. Run `tennis-analyst sync` first."
        )
    return duckdb.connect(str(path), read_only=read_only)


def list_tables(conn: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Return metadata for every base table in the main schema."""
    table_names = [
        row[0]
        for row in conn.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'main' AND table_type = 'BASE TABLE'
            ORDER BY table_name
            """
        ).fetchall()
    ]
    tables: list[dict[str, Any]] = []
    for name in table_names:
        quoted = '"' + name.replace('"', '""') + '"'
        row_count = int(conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
        columns = [
            (col_name, col_type)
            for col_name, col_type in conn.execute(
                """
                SELECT column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = 'main' AND table_name = ?
                ORDER BY ordinal_position
                """,
                [name],
            ).fetchall()
        ]
        tables.append(
            {
                "name": name,
                "row_count": row_count,
                "columns": columns,
            }
        )
    return tables
