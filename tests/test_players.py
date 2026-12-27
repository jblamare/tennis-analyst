"""Offline unit tests for player name normalization, tour-scoped resolution, and MCP coverage."""

from __future__ import annotations

from datetime import date

import duckdb
import pytest

from tennis_analyst.players import (
    build_player_resolution,
    check_mcp_coverage,
    compact_player_name,
    normalize_player_name,
    resolve_player,
)


def _seed_db() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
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
    players = [
        ("ATP", "A0E2", "Carlos Alcaraz", "Carlos Alcaraz"),
        ("ATP", "S0AG", "Jannik Sinner", "Jannik Sinner"),
        ("ATP", "W367", "Stanislas Wawrinka", "Stanislas Wawrinka"),
        ("ATP", "W09E", "J.J. Wolf", "J.J. Wolf"),
        ("ATP", "Z09Z", "Zhizhen Zhang", "Zhizhen Zhang"),
        ("ATP", "D643", "Novak Djokovic", "Novak Djokovic"),
        ("ATP", "B999", "Alex Smith", "Alex Smith"),
        ("ATP", "B998", "John Smith", "John Smith"),
        # Deliberate numeric ID collision between ATP and WTA.
        ("ATP", "201548", "Legacy ATP Player", "Legacy ATP Player"),
        ("WTA", "201548", "Iga Swiatek", "Iga Swiatek"),
        ("WTA", "214544", "Aryna Sabalenka", "Aryna Sabalenka"),
    ]
    conn.executemany(
        "INSERT INTO tml_players VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                tour,
                pid,
                p,
                ap,
                ap,
                normalize_player_name(ap),
                compact_player_name(ap),
                normalize_player_name(ap),
                normalize_player_name(p),
            )
            for tour, pid, p, ap in players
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
    tml_rows = [
        (
            "ATP",
            "2025-580",
            100,
            "Hard",
            date(2025, 1, 13),
            2025,
            "A0E2",
            "Carlos Alcaraz",
            "carlos alcaraz",
            "S0AG",
            "Jannik Sinner",
            "jannik sinner",
        ),
        (
            "ATP",
            "2025-580",
            101,
            "Hard",
            date(2025, 1, 13),
            2025,
            "D643",
            "Novak Djokovic",
            "novak djokovic",
            "A0E2",
            "Carlos Alcaraz",
            "carlos alcaraz",
        ),
        (
            "ATP",
            "2025-520",
            200,
            "Clay",
            date(2025, 5, 25),
            2025,
            "A0E2",
            "Carlos Alcaraz",
            "carlos alcaraz",
            "S0AG",
            "Jannik Sinner",
            "jannik sinner",
        ),
        (
            "ATP",
            "2025-500",
            10,
            "Hard",
            date(2025, 2, 10),
            2025,
            "B999",
            "Alex Smith",
            "alex smith",
            "W367",
            "Stanislas Wawrinka",
            "stanislas wawrinka",
        ),
        (
            "ATP",
            "2025-500",
            11,
            "Hard",
            date(2025, 2, 10),
            2025,
            "B998",
            "John Smith",
            "john smith",
            "W09E",
            "J.J. Wolf",
            "j j wolf",
        ),
        (
            "WTA",
            "2025-520",
            300,
            "Clay",
            date(2025, 5, 25),
            2025,
            "201548",
            "Iga Swiatek",
            "iga swiatek",
            "214544",
            "Aryna Sabalenka",
            "aryna sabalenka",
        ),
    ]
    conn.executemany(
        "INSERT INTO tml_matches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        tml_rows,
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
    mcp_rows = [
        (
            "ATP",
            "20250122-M-AO-QF-Carlos_Alcaraz-Jannik_Sinner",
            "Carlos Alcaraz",
            "Jannik Sinner",
            normalize_player_name("Carlos Alcaraz"),
            normalize_player_name("Jannik Sinner"),
            "Hard",
            date(2025, 1, 22),
            2025,
        ),
        (
            "ATP",
            "20250301-M-Exhib-F-Carlos_Alcaraz-Stan_Wawrinka",
            "Carlos Alcaraz",
            "Stan Wawrinka",
            normalize_player_name("Carlos Alcaraz"),
            normalize_player_name("Stan Wawrinka"),
            "Hard",
            date(2025, 3, 1),
            2025,
        ),
        (
            "ATP",
            "20250211-M-Test-R32-JJ_Wolf-Zhang_Zhizhen",
            "JJ Wolf",
            "Zhang Zhizhen",
            normalize_player_name("JJ Wolf"),
            normalize_player_name("Zhang Zhizhen"),
            "Hard",
            date(2025, 2, 11),
            2025,
        ),
        (
            "ATP",
            "20250212-M-Test-R32-Ghost_Player-Stan_Wawrinka",
            "Ghost Player",
            "Stan Wawrinka",
            normalize_player_name("Ghost Player"),
            normalize_player_name("Stan Wawrinka"),
            "Hard",
            date(2025, 2, 12),
            2025,
        ),
        (
            "WTA",
            "20250605-W-RG-SF-Iga_Swiatek-Aryna_Sabalenka",
            "Iga Swiatek",
            "Aryna Sabalenka",
            normalize_player_name("Iga Swiatek"),
            normalize_player_name("Aryna Sabalenka"),
            "Clay",
            date(2025, 6, 5),
            2025,
        ),
    ]
    conn.executemany(
        "INSERT INTO mcp_matches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        mcp_rows,
    )
    return conn


def test_normalize_and_compact() -> None:
    assert normalize_player_name("Félix Auger-Aliassime") == "felix auger aliassime"
    assert normalize_player_name("Christopher O'Connell") == "christopher o connell"
    assert normalize_player_name("J.J.  Wolf") == "j j wolf"
    assert compact_player_name("J.J. Wolf") == "jjwolf"
    assert compact_player_name("JJ Wolf") == "jjwolf"


def test_build_player_resolution_methods() -> None:
    conn = _seed_db()
    counts = build_player_resolution(conn)
    assert counts["exact"] == 4  # Alcaraz, Sinner, Swiatek, Sabalenka
    assert counts["alias"] == 1  # Stan Wawrinka -> Stanislas Wawrinka
    assert counts["compact"] == 1  # JJ Wolf -> J.J. Wolf
    assert counts["token_order"] == 1  # Zhang Zhizhen -> Zhizhen Zhang
    assert counts["unmatched"] == 1  # Ghost Player


def test_resolve_player_variants_tour_isolation_and_errors() -> None:
    conn = _seed_db()
    build_player_resolution(conn)

    assert resolve_player(conn, "Alcaraz").player_id == "A0E2"
    assert resolve_player(conn, "carlos alcaraz").player_id == "A0E2"
    assert resolve_player(conn, "Stan Wawrinka").player_id == "W367"
    assert resolve_player(conn, "JJ Wolf").player_id == "W09E"

    # Cross-tour numeric ID collision: 201548 exists in BOTH ATP and WTA.
    swiatek = resolve_player(conn, "Iga Swiatek", tour="WTA")
    assert swiatek.tour == "WTA"
    assert swiatek.player_id == "201548"
    assert swiatek.tml_matches == 1
    assert swiatek.mcp_matches == 1

    legacy = resolve_player(conn, "Legacy ATP Player", tour="ATP")
    assert legacy.tour == "ATP"
    assert legacy.player_id == "201548"
    assert legacy.tml_matches == 0
    assert legacy.mcp_matches == 0

    with pytest.raises(ValueError, match="Ambiguous"):
        resolve_player(conn, "Smith")

    with pytest.raises(ValueError, match="not found"):
        resolve_player(conn, "Iga Swiatek", tour="ATP")

    with pytest.raises(ValueError, match="not found"):
        resolve_player(conn, "Totally Unknown Player")


def test_check_mcp_coverage_window_surface_and_tour() -> None:
    conn = _seed_db()
    build_player_resolution(conn)

    # All surfaces in 2025: 3 TML matches, 1 linked MCP match, 1 unmatched MCP exhibition
    report = check_mcp_coverage(conn, "Alcaraz", "2025-01-01", "2025-12-31")
    assert report.tour == "ATP"
    assert report.tml_matches == 3
    assert report.mcp_matches_linked_to_tml == 1
    assert report.mcp_matches_total == 2
    assert report.unmatched_mcp_matches == 1
    assert report.coverage_pct == pytest.approx(33.3, abs=0.1)

    # Hard surface only: 2 TML matches, 1 linked MCP match
    hard = check_mcp_coverage(conn, "Alcaraz", "2025-01-01", "2025-12-31", surface="Hard")
    assert hard.tml_matches == 2
    assert hard.mcp_matches_linked_to_tml == 1
    assert hard.coverage_pct == 50.0

    # Clay surface only: 1 TML match, 0 MCP matches
    clay = check_mcp_coverage(conn, "Alcaraz", "2025-01-01", "2025-12-31", surface="Clay")
    assert clay.tml_matches == 1
    assert clay.mcp_matches_linked_to_tml == 0
    assert clay.coverage_pct == 0.0

    # WTA coverage scoped cleanly without colliding with ATP ID 201548
    wta = check_mcp_coverage(conn, "Swiatek", "2025-01-01", "2025-12-31", tour="WTA")
    assert wta.tour == "WTA"
    assert wta.tml_matches == 1
    assert wta.mcp_matches_linked_to_tml == 1
    assert wta.coverage_pct == 100.0
