"""End-to-end DuckDB ingestion pipeline combining TML (Tier 1) and MCP (Tier 2) for ATP & WTA."""

from __future__ import annotations

import csv
import os
import re
import warnings
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from tennis_analyst.config import Settings
from tennis_analyst.ingest.mcp import TOUR_PREFIX_MAP, download_mcp_files
from tennis_analyst.ingest.tml import VALID_TOURS, download_tml_files, normalize_tours
from tennis_analyst.players import (
    build_player_resolution,
    compact_player_name,
    normalize_player_name,
)

_EXACT_COL_MAP: dict[str, str] = {
    "Gm#": "gm_num",
    "1st": "first_serve",
    "2nd": "second_serve",
    "Final TB?": "final_tb",
    "Pl 1 hand": "pl1_hand",
    "Pl 2 hand": "pl2_hand",
    "PtWinner": "pt_winner",
    "TbSet": "tb_set",
}

_STATS_TABLE_OVERRIDES: dict[str, str] = {
    "SnV": "mcp_stats_snv",
}

_STATS_PREFIX_RE = re.compile(r"^charting-[mw]-stats-(.+)\.csv$")
_ATP_YEAR_RE = re.compile(r"^(\d{4})\.csv$")
_WTA_YEAR_RE = re.compile(r"^(\d{4})_wta\.csv$")

_TML_MATCH_VARCHAR_TYPES: dict[str, str] = {
    "tourney_id": "VARCHAR",
    "tourney_name": "VARCHAR",
    "surface": "VARCHAR",
    "tourney_level": "VARCHAR",
    "indoor": "VARCHAR",
    "tourney_date": "VARCHAR",
    "winner_id": "VARCHAR",
    "winner_seed": "VARCHAR",
    "winner_entry": "VARCHAR",
    "winner_name": "VARCHAR",
    "winner_hand": "VARCHAR",
    "winner_ioc": "VARCHAR",
    "loser_id": "VARCHAR",
    "loser_seed": "VARCHAR",
    "loser_entry": "VARCHAR",
    "loser_name": "VARCHAR",
    "loser_hand": "VARCHAR",
    "loser_ioc": "VARCHAR",
    "score": "VARCHAR",
    "round": "VARCHAR",
}

_MCP_POINTS_VARCHAR_TYPES: dict[str, str] = {
    "match_id": "VARCHAR",
    "Pts": "VARCHAR",
    "Gm#": "VARCHAR",
    "TbSet": "VARCHAR",
    "1st": "VARCHAR",
    "2nd": "VARCHAR",
    "Notes": "VARCHAR",
}

_VALID_SURFACES = {"Hard", "Clay", "Grass", "Carpet", ""}
_VALID_HANDS = {"R", "L", "U", ""}
_VALID_BEST_OF = {"3", "5"}
_DATE8_RE = re.compile(r"^\d{8}$")


def clean_col_name(col: str) -> str:
    """Convert raw CSV header names into clean, SQL-safe snake_case identifiers."""
    stripped = col.strip()
    if stripped in _EXACT_COL_MAP:
        return _EXACT_COL_MAP[stripped]
    s = stripped.replace("#", "_num").replace("%", "_pct").replace("?", "")
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    s = re.sub(r"[^a-zA-Z0-9]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_").lower()
    if s and s[0].isdigit():
        s = f"c_{s}"
    return s


def stats_table_name(filename: str) -> str:
    """Map `charting-{m|w}-stats-<Suffix>.csv` to `mcp_stats_<snake_case>`."""
    name = Path(filename).name
    match = _STATS_PREFIX_RE.match(name)
    if not match:
        raise ValueError(
            f"Expected filename matching 'charting-{{m|w}}-stats-<Suffix>.csv', got {filename!r}"
        )
    suffix = match.group(1)
    if suffix in _STATS_TABLE_OVERRIDES:
        return _STATS_TABLE_OVERRIDES[suffix]
    return f"mcp_stats_{clean_col_name(suffix)}"


def _sql_quote_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _sql_quote_list(paths: Sequence[Path]) -> str:
    return "[" + ", ".join(_sql_quote_str(str(p)) for p in paths) + "]"


def _sql_quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _types_clause(types: dict[str, str]) -> str:
    pairs = ", ".join(f"{_sql_quote_str(k)}: {_sql_quote_str(v)}" for k, v in types.items())
    return "{" + pairs + "}"


def _csv_has_data_rows(path: Path) -> bool:
    """Return True if a CSV file has at least one non-empty data row after the header."""
    if not path.exists() or path.stat().st_size == 0:
        return False
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        header = fh.readline()
        if not header:
            return False
        for line in fh:
            if line.strip():
                return True
    return False


def _rename_columns_snake_case(conn: duckdb.DuckDBPyConnection, table_name: str) -> None:
    """Rename any non-snake_case columns on `table_name` to unique clean identifiers."""
    cols = [
        row[0]
        for row in conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'main' AND table_name = ?
            ORDER BY ordinal_position
            """,
            [table_name],
        ).fetchall()
    ]
    seen: set[str] = set()
    tbl_q = _sql_quote_ident(table_name)
    for col in cols:
        target = clean_col_name(col)
        base = target
        idx = 2
        while target in seen:
            target = f"{base}_{idx}"
            idx += 1
        seen.add(target)
        if target != col:
            conn.execute(
                f"ALTER TABLE {tbl_q} RENAME COLUMN {_sql_quote_ident(col)} "
                f"TO {_sql_quote_ident(target)}"
            )


def _clean_cell(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if stripped in ("", "NA", "null"):
        return None
    return value


def _repair_mcp_match_row(row: list[str], expected_len: int) -> tuple[list[str | None], bool]:
    """Normalize and align a row from `charting-{m|w}-matches.csv` to `expected_len` columns."""
    if len(row) == expected_len:
        return ([_clean_cell(cell) for cell in row], False)

    if len(row) > expected_len:
        return ([_clean_cell(cell) for cell in row[:expected_len]], True)

    working = list(row)
    if expected_len == 15 and len(working) < 15:
        # Case A: Player 1 & Player 2 omitted (hands sit at indices 1..2, Date at index 3).
        if (
            len(working) == 13
            and _DATE8_RE.match(working[3].strip())
            and working[1].strip() in _VALID_HANDS
            and working[2].strip() in _VALID_HANDS
        ):
            parts = working[0].split("-")
            p1 = parts[-2].replace("_", " ") if len(parts) >= 2 else ""
            p2 = parts[-1].replace("_", " ") if len(parts) >= 2 else ""
            working = [working[0], p1, p2, *working[1:]]
        # Case B: Surface omitted (Date at index 5, Umpire shifted into index 10, Best of at 11).
        elif (
            len(working) >= 12
            and _DATE8_RE.match(working[5].strip())
            and working[10].strip() not in _VALID_SURFACES
            and working[11].strip() in _VALID_BEST_OF
        ):
            working = [*working[:10], "", *working[10:]]

    if len(working) < expected_len:
        working.extend([""] * (expected_len - len(working)))
    elif len(working) > expected_len:
        working = working[:expected_len]

    return ([_clean_cell(cell) for cell in working], True)


def _discover_tml_yearly_files(
    tml_dir: Path,
    tour: str,
    years: Sequence[int] | None,
) -> list[Path]:
    pattern = _WTA_YEAR_RE if tour == "WTA" else _ATP_YEAR_RE
    available: dict[int, Path] = {}
    for path in tml_dir.iterdir():
        if not path.is_file():
            continue
        match = pattern.match(path.name)
        if match:
            available[int(match.group(1))] = path

    if years is None:
        return [available[y] for y in sorted(available)]

    selected = [available[y] for y in sorted({int(yr) for yr in years}) if y in available]
    if not selected:
        raise FileNotFoundError(
            f"Missing TennisMyLife {tour} match files in {tml_dir} for years={list(years)}"
        )
    return selected


def _load_tml_matches(
    conn: duckdb.DuckDBPyConnection,
    tml_dir: Path,
    years: Sequence[int] | None,
    tours: Sequence[str],
) -> int:
    types_sql = _types_clause(_TML_MATCH_VARCHAR_TYPES)
    selects: list[str] = []

    for tour in tours:
        yearly_paths = [
            p for p in _discover_tml_yearly_files(tml_dir, tour, years) if _csv_has_data_rows(p)
        ]
        if yearly_paths:
            selects.append(
                f"""
                SELECT
                    {_sql_quote_str(tour)} AS tour,
                    *,
                    FALSE AS is_ongoing
                FROM read_csv(
                    {_sql_quote_list(yearly_paths)},
                    header = true,
                    delim = ',',
                    nullstr = ['', 'NA', 'null'],
                    union_by_name = true,
                    sample_size = -1,
                    types = {types_sql}
                )
                """
            )

        ongoing_name = "wta_ongoing_tourneys.csv" if tour == "WTA" else "ongoing_tourneys.csv"
        ongoing_path = tml_dir / ongoing_name
        if _csv_has_data_rows(ongoing_path):
            selects.append(
                f"""
                SELECT
                    {_sql_quote_str(tour)} AS tour,
                    *,
                    TRUE AS is_ongoing
                FROM read_csv(
                    {_sql_quote_str(str(ongoing_path))},
                    header = true,
                    delim = ',',
                    nullstr = ['', 'NA', 'null'],
                    sample_size = -1,
                    types = {types_sql}
                )
                """
            )

    if not selects:
        raise ValueError("No TennisMyLife match CSV files with data rows found.")

    union_sql = "\nUNION ALL BY NAME\n".join(selects)

    conn.execute(
        f"""
        CREATE TABLE _tml_matches_raw AS
        SELECT
            *,
            TRY_STRPTIME(tourney_date, '%Y%m%d')::DATE AS tourney_date_dt,
            CAST(SUBSTR(tourney_date, 1, 4) AS INTEGER) AS season
        FROM (
            {union_sql}
        )
        """
    )

    # Deduplicate per tour preferring finalized yearly CSV rows (is_ongoing = FALSE).
    conn.execute(
        """
        CREATE TABLE tml_matches AS
        SELECT * EXCLUDE (_rn)
        FROM (
            SELECT
                *,
                ROW_NUMBER() OVER (
                    PARTITION BY tour, tourney_id, match_num, winner_id, loser_id
                    ORDER BY is_ongoing ASC
                ) AS _rn
            FROM _tml_matches_raw
        )
        WHERE _rn = 1
        """
    )
    conn.execute("DROP TABLE _tml_matches_raw")

    # Add normalized winner/loser names using the single Python helper.
    names_df = conn.execute(
        """
        SELECT DISTINCT name FROM (
            SELECT winner_name AS name FROM tml_matches
            UNION ALL
            SELECT loser_name AS name FROM tml_matches
        )
        WHERE name IS NOT NULL
        """
    ).df()
    names_df["norm_name"] = names_df["name"].map(normalize_player_name)
    conn.register("_match_name_norms", names_df)
    conn.execute(
        """
        CREATE TABLE _tml_matches_enriched AS
        SELECT
            m.*,
            wn.norm_name AS winner_norm_name,
            ln.norm_name AS loser_norm_name
        FROM tml_matches m
        LEFT JOIN _match_name_norms wn ON m.winner_name = wn.name
        LEFT JOIN _match_name_norms ln ON m.loser_name = ln.name
        """
    )
    conn.unregister("_match_name_norms")
    conn.execute("DROP TABLE tml_matches")
    conn.execute("ALTER TABLE _tml_matches_enriched RENAME TO tml_matches")
    return int(conn.execute("SELECT COUNT(*) FROM tml_matches").fetchone()[0])


def _load_tml_players(
    conn: duckdb.DuckDBPyConnection,
    tml_dir: Path,
    tours: Sequence[str],
) -> int:
    selects: list[str] = []

    if "ATP" in tours:
        atp_path = tml_dir / "ATP_Database.csv"
        if not atp_path.exists():
            raise FileNotFoundError(f"Missing TennisMyLife ATP player database: {atp_path}")
        path_sql = _sql_quote_str(str(atp_path))
        selects.append(
            f"""
            SELECT
                'ATP' AS tour,
                TRIM(id) AS player_id,
                player,
                atpname,
                TRY_STRPTIME(birthdate, '%Y%m%d')::DATE AS birthdate,
                TRY_CAST(weight AS DOUBLE) AS weight,
                TRY_CAST(height AS DOUBLE) AS height,
                TRY_CAST(turnedpro AS INTEGER) AS turnedpro,
                birthplace,
                coaches,
                hand,
                backhand,
                ioc,
                COALESCE(NULLIF(TRIM(atpname), ''), NULLIF(TRIM(player), '')) AS canonical_name
            FROM read_csv(
                {path_sql},
                header = true,
                delim = ',',
                nullstr = ['', 'NA', 'null'],
                types = {{'id': 'VARCHAR', 'birthdate': 'VARCHAR', 'ioc': 'VARCHAR', 'hand': 'VARCHAR'}}
            )
            WHERE id IS NOT NULL AND TRIM(id) <> ''
            """
        )

    if "WTA" in tours:
        # TML has no standalone WTA_Database.csv, so synthesize WTA player records from tml_matches.
        selects.append(
            """
            SELECT
                'WTA' AS tour,
                player_id,
                player_name AS player,
                player_name AS atpname,
                CAST(NULL AS DATE) AS birthdate,
                CAST(NULL AS DOUBLE) AS weight,
                TRY_CAST(height AS DOUBLE) AS height,
                CAST(NULL AS INTEGER) AS turnedpro,
                CAST(NULL AS VARCHAR) AS birthplace,
                CAST(NULL AS VARCHAR) AS coaches,
                hand,
                CAST(NULL AS VARCHAR) AS backhand,
                ioc,
                player_name AS canonical_name
            FROM (
                SELECT
                    TRIM(player_id) AS player_id,
                    ARG_MAX(player_name, tourney_date_dt) AS player_name,
                    ARG_MAX(hand, CASE WHEN hand IS NOT NULL THEN tourney_date_dt END) AS hand,
                    ARG_MAX(height, CASE WHEN height IS NOT NULL THEN tourney_date_dt END) AS height,
                    ARG_MAX(ioc, CASE WHEN ioc IS NOT NULL THEN tourney_date_dt END) AS ioc
                FROM (
                    SELECT winner_id AS player_id, winner_name AS player_name, winner_hand AS hand,
                           winner_ht AS height, winner_ioc AS ioc, tourney_date_dt
                    FROM tml_matches WHERE tour = 'WTA' AND winner_id IS NOT NULL
                    UNION ALL
                    SELECT loser_id AS player_id, loser_name AS player_name, loser_hand AS hand,
                           loser_ht AS height, loser_ioc AS ioc, tourney_date_dt
                    FROM tml_matches WHERE tour = 'WTA' AND loser_id IS NOT NULL
                )
                WHERE TRIM(player_id) <> ''
                GROUP BY TRIM(player_id)
            )
            """
        )

    conn.execute(f"CREATE TABLE tml_players AS {' UNION ALL '.join(selects)}")

    # Add normalized columns using the single Python normalization helper.
    df = conn.execute(
        "SELECT tour, player_id, canonical_name, player, atpname FROM tml_players"
    ).df()
    df["norm_name"] = df["canonical_name"].map(normalize_player_name)
    df["compact_name"] = df["canonical_name"].map(compact_player_name)
    df["atp_norm_name"] = df["atpname"].map(normalize_player_name)
    df["player_norm_name"] = df["player"].map(normalize_player_name)
    conn.register(
        "_player_norms",
        df[["tour", "player_id", "norm_name", "compact_name", "atp_norm_name", "player_norm_name"]],
    )
    conn.execute(
        """
        CREATE TABLE tml_players_enriched AS
        SELECT
            p.*,
            n.norm_name,
            n.compact_name,
            n.atp_norm_name,
            n.player_norm_name
        FROM tml_players p
        LEFT JOIN _player_norms n USING (tour, player_id)
        """
    )
    conn.unregister("_player_norms")
    conn.execute("DROP TABLE tml_players")
    conn.execute("ALTER TABLE tml_players_enriched RENAME TO tml_players")
    return int(conn.execute("SELECT COUNT(*) FROM tml_players").fetchone()[0])


def _load_mcp_matches(
    conn: duckdb.DuckDBPyConnection,
    mcp_dir: Path,
    years: Sequence[int] | None,
    tours: Sequence[str],
) -> tuple[int, int, int]:
    """Load `charting-{m|w}-matches.csv`, repairing short rows and deduplicating per tour.

    Returns `(row_count, repaired_row_count, deduped_pair_count)`.
    """
    season_filter = (
        f"WHERE season IN ({', '.join(str(int(y)) for y in years)})" if years is not None else ""
    )
    header: list[str] | None = None
    expected_len = 0
    repaired_notes: list[str] = []
    # Group rows by match_id so duplicate match_id rows can coalesce non-null fields.
    by_match_id: dict[str, list[tuple[str, list[str | None], bool]]] = {}

    for tour in tours:
        prefix = TOUR_PREFIX_MAP[tour]
        csv_path = mcp_dir / f"charting-{prefix}-matches.csv"
        if not csv_path.exists():
            raise FileNotFoundError(f"Missing Match Charting Project matches file: {csv_path}")
        with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.reader(fh)
            file_header = next(reader, None)
            if not file_header:
                raise ValueError(f"Empty CSV file: {csv_path}")
            if header is None:
                header = file_header
                expected_len = len(header)
            elif file_header != header:
                raise ValueError(
                    f"Header mismatch in {csv_path.name}: {file_header} != {header}"
                )
            for line_num, row in enumerate(reader, start=2):
                if not row or not any(cell.strip() for cell in row):
                    continue
                aligned, was_repaired = _repair_mcp_match_row(row, expected_len)
                match_id = aligned[0] or f"__line_{tour}_{line_num}"
                if was_repaired:
                    repaired_notes.append(
                        f"{csv_path.name}:{line_num}: {match_id} ({len(row)}/{expected_len} cols)"
                    )
                by_match_id.setdefault(match_id, []).append((tour, aligned, was_repaired))

    assert header is not None
    clean_rows: list[list[str | None]] = []
    coalesced_dups = 0
    for candidates in by_match_id.values():
        if len(candidates) == 1:
            tour, row_vals, _ = candidates[0]
            clean_rows.append([tour, *row_vals])
            continue
        coalesced_dups += len(candidates) - 1
        # Prefer well-formed rows first, then backfill any None cells from other copies.
        ordered = sorted(candidates, key=lambda item: (item[2],))
        merged_tour = ordered[0][0]
        merged: list[str | None] = [None] * expected_len
        for _, row_vals, _ in ordered:
            for idx, val in enumerate(row_vals):
                if merged[idx] is None and val is not None:
                    merged[idx] = val
        clean_rows.append([merged_tour, *merged])

    if repaired_notes:
        warnings.warn(
            f"Repaired/padded {len(repaired_notes)} malformed row(s) in MCP matches: "
            + "; ".join(repaired_notes[:5]),
            stacklevel=2,
        )

    col_defs = ", ".join(
        ["tour VARCHAR", *(f"{_sql_quote_ident(col)} VARCHAR" for col in header)]
    )
    placeholders = ", ".join(["?"] * (expected_len + 1))
    conn.execute(f"CREATE TABLE _mcp_matches_raw ({col_defs})")
    if clean_rows:
        conn.executemany(
            f"INSERT INTO _mcp_matches_raw VALUES ({placeholders})",
            clean_rows,
        )
    _rename_columns_snake_case(conn, "_mcp_matches_raw")

    conn.execute(
        f"""
        CREATE TABLE mcp_matches AS
        SELECT *
        FROM (
            SELECT
                * REPLACE (TRY_CAST(best_of AS INTEGER) AS best_of),
                COALESCE(
                    TRY_STRPTIME(date, '%Y%m%d')::DATE,
                    TRY_STRPTIME(SUBSTR(match_id, 1, 8), '%Y%m%d')::DATE
                ) AS match_date,
                YEAR(
                    COALESCE(
                        TRY_STRPTIME(date, '%Y%m%d')::DATE,
                        TRY_STRPTIME(SUBSTR(match_id, 1, 8), '%Y%m%d')::DATE
                    )
                ) AS season
            FROM _mcp_matches_raw
        )
        {season_filter}
        """
    )
    conn.execute("DROP TABLE _mcp_matches_raw")

    names_df = conn.execute(
        """
        SELECT DISTINCT name FROM (
            SELECT player_1 AS name FROM mcp_matches
            UNION ALL
            SELECT player_2 AS name FROM mcp_matches
        )
        WHERE name IS NOT NULL
        """
    ).df()
    names_df["norm_name"] = names_df["name"].map(normalize_player_name)
    conn.register("_mcp_name_norms", names_df)
    conn.execute(
        """
        CREATE TABLE _mcp_matches_enriched AS
        SELECT
            m.*,
            p1.norm_name AS player_1_norm_name,
            p2.norm_name AS player_2_norm_name
        FROM mcp_matches m
        LEFT JOIN _mcp_name_norms p1 ON m.player_1 = p1.name
        LEFT JOIN _mcp_name_norms p2 ON m.player_2 = p2.name
        """
    )
    conn.unregister("_mcp_name_norms")
    conn.execute("DROP TABLE mcp_matches")

    # Deduplicate physical matches per tour entered under two slightly different match_id spellings.
    before_dedup = int(conn.execute("SELECT COUNT(*) FROM _mcp_matches_enriched").fetchone()[0])
    conn.execute(
        """
        CREATE TABLE mcp_matches AS
        SELECT * EXCLUDE (_rn, _non_nulls)
        FROM (
            SELECT
                *,
                (
                    CASE WHEN pl1_hand IS NOT NULL THEN 1 ELSE 0 END
                    + CASE WHEN pl2_hand IS NOT NULL THEN 1 ELSE 0 END
                    + CASE WHEN time IS NOT NULL THEN 1 ELSE 0 END
                    + CASE WHEN court IS NOT NULL THEN 1 ELSE 0 END
                    + CASE WHEN surface IS NOT NULL THEN 1 ELSE 0 END
                    + CASE WHEN umpire IS NOT NULL THEN 1 ELSE 0 END
                    + CASE WHEN best_of IS NOT NULL THEN 1 ELSE 0 END
                    + CASE WHEN final_tb IS NOT NULL THEN 1 ELSE 0 END
                    + CASE WHEN charted_by IS NOT NULL THEN 1 ELSE 0 END
                ) AS _non_nulls,
                ROW_NUMBER() OVER (
                    PARTITION BY
                        tour,
                        match_date,
                        LEAST(player_1_norm_name, player_2_norm_name),
                        GREATEST(player_1_norm_name, player_2_norm_name),
                        COALESCE(round, '')
                    ORDER BY
                        (
                            CASE WHEN pl1_hand IS NOT NULL THEN 1 ELSE 0 END
                            + CASE WHEN pl2_hand IS NOT NULL THEN 1 ELSE 0 END
                            + CASE WHEN time IS NOT NULL THEN 1 ELSE 0 END
                            + CASE WHEN court IS NOT NULL THEN 1 ELSE 0 END
                            + CASE WHEN surface IS NOT NULL THEN 1 ELSE 0 END
                            + CASE WHEN umpire IS NOT NULL THEN 1 ELSE 0 END
                            + CASE WHEN best_of IS NOT NULL THEN 1 ELSE 0 END
                            + CASE WHEN final_tb IS NOT NULL THEN 1 ELSE 0 END
                            + CASE WHEN charted_by IS NOT NULL THEN 1 ELSE 0 END
                        ) DESC,
                        match_id ASC
                ) AS _rn
            FROM _mcp_matches_enriched
        )
        WHERE _rn = 1
        """
    )
    conn.execute("DROP TABLE _mcp_matches_enriched")
    count = int(conn.execute("SELECT COUNT(*) FROM mcp_matches").fetchone()[0])
    deduped_pairs = (before_dedup - count) + coalesced_dups
    if before_dedup - count > 0:
        warnings.warn(
            f"Deduplicated {before_dedup - count} physical duplicate match(es) in mcp_matches.",
            stacklevel=2,
        )
    return count, len(repaired_notes), deduped_pairs


def _load_mcp_points(
    conn: duckdb.DuckDBPyConnection,
    mcp_dir: Path,
    tours: Sequence[str],
) -> int:
    types_sql = _types_clause(_MCP_POINTS_VARCHAR_TYPES)
    paths: list[Path] = []
    for tour in tours:
        prefix = TOUR_PREFIX_MAP[tour]
        tour_paths = sorted(mcp_dir.glob(f"charting-{prefix}-points-*.csv"))
        if not tour_paths:
            raise FileNotFoundError(
                f"No charting-{prefix}-points-*.csv files found in {mcp_dir}"
            )
        paths.extend(tour_paths)

    conn.execute(
        f"""
        CREATE TABLE mcp_points AS
        SELECT r.*
        FROM read_csv(
            {_sql_quote_list(paths)},
            header = true,
            delim = ',',
            quote = '"',
            escape = '"',
            nullstr = ['', 'NA', 'null'],
            union_by_name = true,
            sample_size = -1,
            types = {types_sql}
        ) r
        INNER JOIN (SELECT DISTINCT match_id FROM mcp_matches) m
            ON r.match_id = m.match_id
        """
    )
    _rename_columns_snake_case(conn, "mcp_points")
    return int(conn.execute("SELECT COUNT(*) FROM mcp_points").fetchone()[0])


def _load_mcp_stats_tables(
    conn: duckdb.DuckDBPyConnection,
    mcp_dir: Path,
    tours: Sequence[str],
) -> dict[str, int]:
    grouped: dict[str, list[Path]] = defaultdict(list)
    for tour in tours:
        prefix = TOUR_PREFIX_MAP[tour]
        for stats_path in sorted(mcp_dir.glob(f"charting-{prefix}-stats-*.csv")):
            grouped[stats_table_name(stats_path.name)].append(stats_path)

    if not grouped:
        raise FileNotFoundError(f"No charting-{{m|w}}-stats-*.csv files found in {mcp_dir}")

    counts: dict[str, int] = {}
    for table_name in sorted(grouped):
        conn.execute(
            f"""
            CREATE TABLE {_sql_quote_ident(table_name)} AS
            SELECT r.*
            FROM read_csv(
                {_sql_quote_list(grouped[table_name])},
                header = true,
                delim = ',',
                quote = '"',
                escape = '"',
                nullstr = ['', 'NA', 'null'],
                union_by_name = true,
                sample_size = -1,
                types = {{'match_id': 'VARCHAR'}}
            ) r
            INNER JOIN (SELECT DISTINCT match_id FROM mcp_matches) m
                ON r.match_id = m.match_id
            """
        )
        _rename_columns_snake_case(conn, table_name)
        counts[table_name] = int(
            conn.execute(f"SELECT COUNT(*) FROM {_sql_quote_ident(table_name)}").fetchone()[0]
        )
    return counts


def _collect_coverage_metadata(
    conn: duckdb.DuckDBPyConnection,
) -> list[tuple[str, str]]:
    meta: list[tuple[str, str]] = []
    for table, prefix in (("tml_matches", "tml"), ("mcp_matches", "mcp")):
        for tour, min_yr, max_yr in conn.execute(
            f"""
            SELECT tour, MIN(season), MAX(season)
            FROM {table}
            WHERE season IS NOT NULL
            GROUP BY tour
            ORDER BY tour
            """
        ).fetchall():
            meta.append((f"{prefix}_{str(tour).lower()}_years", f"{min_yr}-{max_yr}"))

    min_dt, max_dt = conn.execute(
        "SELECT MIN(tourney_date_dt), MAX(tourney_date_dt) FROM tml_matches"
    ).fetchone()
    if min_dt is not None:
        meta.append(("min_match_date", min_dt.isoformat()))
    if max_dt is not None:
        meta.append(("max_match_date", max_dt.isoformat()))
    return meta


def _cleanup_tmp_db(tmp_path: Path) -> None:
    for candidate in (tmp_path, Path(f"{tmp_path}.wal")):
        if candidate.exists():
            candidate.unlink()


def build_database(
    raw_dir: Path,
    db_path: Path,
    years: Sequence[int] | None = None,
    tours: Sequence[str] = VALID_TOURS,
) -> dict[str, int]:
    """Build DuckDB database from cached CSVs under `raw_dir` and swap atomically."""
    selected_tours = normalize_tours(tours)
    raw_root = Path(raw_dir)
    tml_dir = raw_root / "tml"
    mcp_dir = raw_root / "mcp"
    target_db = Path(db_path)
    target_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = target_db.with_name(f"{target_db.name}.tmp")
    _cleanup_tmp_db(tmp_db)

    counts: dict[str, int] = {}
    conn: duckdb.DuckDBPyConnection | None = None
    try:
        conn = duckdb.connect(str(tmp_db))
        counts["tml_matches"] = _load_tml_matches(conn, tml_dir, years, selected_tours)
        counts["tml_players"] = _load_tml_players(conn, tml_dir, selected_tours)
        counts["mcp_matches"], repaired_mcp, deduped_mcp = _load_mcp_matches(
            conn, mcp_dir, years, selected_tours
        )
        counts["mcp_points"] = _load_mcp_points(conn, mcp_dir, selected_tours)
        counts.update(_load_mcp_stats_tables(conn, mcp_dir, selected_tours))

        build_player_resolution(conn)
        counts["player_resolution"] = int(
            conn.execute("SELECT COUNT(*) FROM player_resolution").fetchone()[0]
        )

        # Record ingestion metadata.
        conn.execute("CREATE TABLE ingest_metadata (key VARCHAR, value VARCHAR)")
        years_label = "all" if years is None else ",".join(str(int(y)) for y in years)
        meta_rows = [
            ("ingested_at_utc", datetime.now(UTC).isoformat()),
            ("years", years_label),
            ("tours", ",".join(selected_tours)),
            ("table_count", str(len(counts) + 1)),
            ("mcp_matches_repaired_rows", str(repaired_mcp)),
            ("mcp_matches_deduped_pairs", str(deduped_mcp)),
            *_collect_coverage_metadata(conn),
        ]
        conn.executemany("INSERT INTO ingest_metadata VALUES (?, ?)", meta_rows)
        counts["ingest_metadata"] = len(meta_rows)

        conn.close()
        conn = None
        os.replace(tmp_db, target_db)
    except Exception:
        if conn is not None:
            conn.close()
        _cleanup_tmp_db(tmp_db)
        raise

    return counts


def run_sync(
    settings: Settings,
    *,
    years: Sequence[int] | None = None,
    tours: Sequence[str] | None = None,
    force: bool = False,
    download_only: bool = False,
    skip_download: bool = False,
) -> dict[str, Any]:
    """Run download and/or DuckDB build steps according to flags."""
    if download_only and skip_download:
        raise ValueError("Cannot specify both download_only and skip_download.")

    selected_years = list(years) if years is not None else settings.tml_years
    selected_tours = normalize_tours(tours if tours is not None else settings.tours)
    result: dict[str, Any] = {
        "years": selected_years,
        "tours": selected_tours,
        "downloaded": {},
        "tables": {},
    }

    if not skip_download:
        tml_files = download_tml_files(
            settings.raw_dir,
            selected_years,
            tours=selected_tours,
            force=force,
        )
        mcp_files = download_mcp_files(
            settings.raw_dir,
            tours=selected_tours,
            force=force,
        )
        result["downloaded"] = {
            "tml": sorted(tml_files.keys()),
            "mcp": sorted(mcp_files.keys()),
        }

    if not download_only:
        result["tables"] = build_database(
            settings.raw_dir,
            settings.db_path,
            selected_years,
            tours=selected_tours,
        )

    return result
