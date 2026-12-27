"""Live smoke tests against the synced `data/tennis.duckdb` database (full ATP & WTA history)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tennis_analyst.config import get_settings
from tennis_analyst.db import connect, list_tables
from tennis_analyst.ingest.mcp import DEFAULT_MCP_STATS_FILES
from tennis_analyst.ingest.pipeline import stats_table_name
from tennis_analyst.players import check_mcp_coverage, resolve_player

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CONFIGURED_DB = get_settings().db_path
_LIVE_DB = _CONFIGURED_DB if _CONFIGURED_DB.is_absolute() else _REPO_ROOT / _CONFIGURED_DB

pytestmark = pytest.mark.skipif(
    not _LIVE_DB.exists(),
    reason="Live data/tennis.duckdb not synced",
)


def test_live_db_tables_populated() -> None:
    expected_tables = [
        "tml_players",
        "tml_matches",
        "mcp_matches",
        "mcp_points",
        "player_resolution",
        "ingest_metadata",
        *[stats_table_name(f) for f in DEFAULT_MCP_STATS_FILES],
    ]
    with connect(_LIVE_DB, read_only=True) as conn:
        table_info = {entry["name"]: entry for entry in list_tables(conn)}
        for name in expected_tables:
            assert name in table_info, f"Missing table: {name}"
            assert table_info[name]["row_count"] > 0, f"Empty table: {name}"

        atp_min, atp_max = conn.execute(
            "SELECT MIN(season), MAX(season) FROM tml_matches WHERE tour = 'ATP'"
        ).fetchone()
        wta_min, wta_max = conn.execute(
            "SELECT MIN(season), MAX(season) FROM tml_matches WHERE tour = 'WTA'"
        ).fetchone()
        assert atp_min <= 1968 and atp_max >= 2026
        assert wta_min <= 1990 and wta_max >= 2026

        for tour in ("ATP", "WTA"):
            mcp_min, mcp_max = conn.execute(
                "SELECT MIN(season), MAX(season) FROM mcp_matches WHERE tour = ?",
                [tour],
            ).fetchone()
            assert mcp_min <= 2010 and mcp_max >= 2026


def test_live_player_resolution() -> None:
    with connect(_LIVE_DB, read_only=True) as conn:
        atp_total, atp_matched = conn.execute(
            """
            SELECT COUNT(*), SUM(CASE WHEN match_method <> 'unmatched' THEN 1 ELSE 0 END)
            FROM player_resolution WHERE tour = 'ATP'
            """
        ).fetchone()
        assert atp_total > 0
        assert atp_matched / atp_total > 0.90, f"ATP resolution too low: {atp_matched}/{atp_total}"

        wta_total, wta_matched = conn.execute(
            """
            SELECT COUNT(*), SUM(CASE WHEN match_method <> 'unmatched' THEN 1 ELSE 0 END)
            FROM player_resolution WHERE tour = 'WTA'
            """
        ).fetchone()
        assert wta_total > 0
        assert wta_matched / wta_total > 0.70, f"WTA resolution too low: {wta_matched}/{wta_total}"

        for tour, query in (
            ("ATP", "Carlos Alcaraz"),
            ("ATP", "Jannik Sinner"),
            ("ATP", "Novak Djokovic"),
            ("ATP", "Roger Federer"),
            ("ATP", "Alex de Minaur"),
            ("WTA", "Iga Swiatek"),
            ("WTA", "Aryna Sabalenka"),
            ("WTA", "Coco Gauff"),
            ("WTA", "Serena Williams"),
        ):
            match = resolve_player(conn, query, tour=tour)
            assert match.tour == tour
            assert match.tml_matches > 0
            assert match.mcp_matches > 0

        wolf = resolve_player(conn, "J J Wolf", tour="ATP")
        assert wolf.player_id == "W09G"


def test_live_mcp_coverage() -> None:
    cases = [
        ("ATP", "Carlos Alcaraz", "2024-01-01", "2024-12-31", None),
        ("ATP", "Carlos Alcaraz", "2025-01-01", "2025-12-31", "Hard"),
        ("ATP", "Jannik Sinner", "2025-01-01", "2025-12-31", None),
        ("ATP", "Novak Djokovic", "1967-01-01", "2026-12-31", None),
        ("ATP", "Roger Federer", "1967-01-01", "2026-12-31", None),
        ("WTA", "Iga Swiatek", "2025-01-01", "2025-12-31", None),
        ("WTA", "Serena Williams", "1990-01-01", "2026-12-31", None),
    ]
    with connect(_LIVE_DB, read_only=True) as conn:
        for tour, player, start, end, surface in cases:
            report = check_mcp_coverage(conn, player, start, end, surface=surface, tour=tour)
            assert report.tour == tour
            assert report.tml_matches > 0, f"Expected TML matches > 0 for {report}"
            assert report.mcp_matches_linked_to_tml <= report.tml_matches
