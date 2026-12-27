"""Offline unit tests for AgentToolbox read-only SQL, schema, coverage, and Python execution."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb

from tennis_analyst.agent.tools import AgentToolbox
from tennis_analyst.players import (
    build_player_resolution,
    compact_player_name,
    normalize_player_name,
)


def _create_sample_db(db_path: Path) -> Path:
    db_path.parent.mkdir(parents=True, exist_ok=True)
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
        for idx in range(1, 31):
            conn.execute(
                "INSERT INTO tml_matches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    "ATP",
                    "2025-580",
                    idx,
                    "Hard",
                    date(2025, 1, 13),
                    2025,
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
                "20250115-M-AO-R32-Carlos_Alcaraz-Jannik_Sinner",
                "Carlos Alcaraz",
                "Jannik Sinner",
                "carlos alcaraz",
                "jannik sinner",
                "Hard",
                date(2025, 1, 15),
                2025,
            ],
        )
        build_player_resolution(conn)
    return db_path


def test_list_tables_and_schemas(tmp_path: Path) -> None:
    db_path = _create_sample_db(tmp_path / "tennis.duckdb")
    toolbox = AgentToolbox(db_path=db_path, outputs_dir=tmp_path / "outputs")

    all_tables = toolbox.list_tables_and_schemas()
    assert all_tables["ok"] is True
    names = {t["name"] for t in all_tables["tables"]}
    assert {"tml_players", "tml_matches", "mcp_matches", "player_resolution"} <= names

    filtered = toolbox.list_tables_and_schemas(table_filter="mcp_")
    assert filtered["ok"] is True
    assert [t["name"] for t in filtered["tables"]] == ["mcp_matches"]


def test_run_sql_truncation_and_read_only_guards(tmp_path: Path) -> None:
    db_path = _create_sample_db(tmp_path / "tennis.duckdb")
    toolbox = AgentToolbox(db_path=db_path, outputs_dir=tmp_path / "outputs")

    res = toolbox.run_sql("SELECT match_num, winner_name FROM tml_matches ORDER BY match_num", max_rows=5)
    assert res["ok"] is True
    assert res["shown_rows"] == 5
    assert res["truncated"] is True
    assert "truncated" in res["table"]

    # Trailing semicolon and string literals containing forbidden words should be allowed.
    ok_lit = toolbox.run_sql("SELECT 'DROP TABLE foo' AS note FROM tml_matches LIMIT 1;")
    assert ok_lit["ok"] is True
    assert ok_lit["shown_rows"] == 1

    # Destructive / multi-statement queries must be blocked.
    for bad in [
        "DROP TABLE tml_matches",
        "DELETE FROM tml_matches WHERE match_num = 1",
        "INSERT INTO tml_matches VALUES ('x', 1, 'Hard', DATE '2025-01-01', 2025, 'a', 'a', 'a', 'b', 'b', 'b')",
        "CREATE TABLE evil (id INT)",
        "COPY tml_matches TO 'out.csv'",
        "SELECT 1; DROP TABLE tml_matches",
    ]:
        blocked = toolbox.run_sql(bad)
        assert blocked["ok"] is False, f"Expected query to be blocked: {bad}"


def test_run_python_duckdb_chart_error_and_timeout(tmp_path: Path) -> None:
    db_path = _create_sample_db(tmp_path / "tennis.duckdb")
    outputs_dir = tmp_path / "outputs"
    toolbox = AgentToolbox(db_path=db_path, outputs_dir=outputs_dir, python_timeout=10)

    ok_res = toolbox.run_python(
        """
df = conn.execute("SELECT COUNT(*) AS n FROM tml_matches").df()
print("match_count=", int(df["n"].iloc[0]))
plt.figure(figsize=(4, 2))
plt.bar(["2025"], [int(df["n"].iloc[0])])
plt.title("Test")
save_chart("test_chart")
"""
    )
    assert ok_res["ok"] is True
    assert "match_count= 30" in ok_res["stdout"]
    assert len(ok_res["saved_charts"]) == 1
    assert Path(ok_res["saved_charts"][0]).name == "test_chart.png"
    assert Path(ok_res["saved_charts"][0]).exists()

    err_res = toolbox.run_python("raise RuntimeError('boom')")
    assert err_res["ok"] is False
    assert "boom" in err_res["stderr"]

    timeout_res = toolbox.run_python("import time; time.sleep(5)", timeout_seconds=1)
    assert timeout_res["ok"] is False
    assert "timed out" in timeout_res["error"]


def test_check_mcp_coverage_tool(tmp_path: Path) -> None:
    db_path = _create_sample_db(tmp_path / "tennis.duckdb")
    toolbox = AgentToolbox(db_path=db_path, outputs_dir=tmp_path / "outputs")

    ok = toolbox.check_mcp_coverage("Alcaraz", "2025-01-01", "2025-12-31", surface="Hard")
    assert ok["ok"] is True
    assert ok["tml_matches"] == 30
    assert ok["mcp_matches_linked_to_tml"] == 1

    bad = toolbox.check_mcp_coverage("NoSuchPlayer", "2025-01-01", "2025-12-31")
    assert bad["ok"] is False
    assert "not found" in bad["error"]
