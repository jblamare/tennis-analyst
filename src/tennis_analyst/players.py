"""Player name normalization, tour-scoped resolution, and MCP coverage checks (ATP & WTA)."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date

import duckdb
from pydantic import BaseModel

# Hand-maintained mappings from normalized MCP name -> normalized TML name for genuine
# ATP/WTA vs. Match Charting Project naming differences not present in TML player tables.
PLAYER_ALIASES: dict[str, str] = {
    "stan wawrinka": "stanislas wawrinka",
    "albert ramos": "albert ramos vinolas",
    "diego sebastian schwartzman": "diego schwartzman",
    "christian garin": "cristian garin",
    "pablo carreno": "pablo carreno busta",
    "roberto bautista": "roberto bautista agut",
    "roberto carballes": "roberto carballes baena",
    "pedro martinez portero": "pedro martinez",
    "jaume antoni munar clar": "jaume munar",
    "felipe meligeni rodrigues alves": "felipe meligeni alves",
    "daniel elahi galan riveros": "daniel elahi galan",
    "juan pablo varillas patino samudio": "juan pablo varillas",
    "chunchsin tseng": "chun hsin tseng",
    "daniel merida aguilar": "daniel merida",
    "marcelo tomas barrios vera": "tomas barrios vera",
}

_PUNCT_SPACE_RE = re.compile(r"[-'’`.]+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]")
_WHITESPACE_RE = re.compile(r"\s+")

_Candidate = tuple[str, str, str, str]  # (tour, player_id, canonical_name, canonical_norm_name)


def normalize_player_name(name: str | None) -> str:
    """Normalize a player name for cross-source matching.

    Applies NFKD accent stripping, lowercasing, punctuation removal, and whitespace collapse.
    """
    if not name:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(name))
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    lowered = ascii_only.lower()
    spaced = _PUNCT_SPACE_RE.sub(" ", lowered)
    cleaned = _NON_ALNUM_RE.sub("", spaced)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def compact_player_name(name: str | None) -> str:
    """Normalize a player name and strip all spaces (handles initials like J.J. vs JJ)."""
    return normalize_player_name(name).replace(" ", "")


def _normalize_tour_filter(tour: str | None) -> str | None:
    if tour is None or not str(tour).strip():
        return None
    cleaned = str(tour).strip().upper()
    if cleaned not in ("ATP", "WTA"):
        raise ValueError(f"Unsupported tour {tour!r}. Expected 'ATP' or 'WTA'.")
    return cleaned


class PlayerMatch(BaseModel):
    """Resolved player record spanning Tier 1 (TML) and Tier 2 (MCP)."""

    tour: str
    player_id: str
    canonical_name: str
    norm_name: str
    mcp_names: list[str]
    tml_matches: int
    mcp_matches: int


class CoverageReport(BaseModel):
    """Tier 1 vs. Tier 2 match coverage report for a player and date window."""

    tour: str
    player_id: str
    player_name: str
    start_date: str
    end_date: str
    surface: str | None = None
    tml_matches: int
    mcp_matches_total: int
    mcp_matches_linked_to_tml: int
    coverage_pct: float
    unmatched_mcp_matches: int
    summary: str


def _parse_iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Expected ISO date YYYY-MM-DD, got {value!r}") from exc


def _build_tml_indexes(
    conn: duckdb.DuckDBPyConnection,
    *,
    tour: str | None = None,
) -> tuple[
    dict[tuple[str, str], _Candidate],
    dict[str, set[_Candidate]],
    dict[str, set[_Candidate]],
    dict[str, set[_Candidate]],
    dict[tuple[str, str], int],
]:
    """Build lookup indexes over TML matches and players, keyed by `(tour, player_id)`.

    Returns (by_key, by_norm, by_compact, by_sorted_tokens, match_counts).
    """
    tour_filter = _normalize_tour_filter(tour)
    where_sql = "WHERE tour = ?" if tour_filter else ""
    tour_params: list[object] = [tour_filter] if tour_filter else []

    match_counts: Counter[tuple[str, str]] = Counter()
    match_names: dict[tuple[str, str], set[str]] = defaultdict(set)
    match_canonical: dict[tuple[str, str], str] = {}

    for row_tour, pid, name, cnt in conn.execute(
        f"""
        SELECT tour, player_id, name, COUNT(*) AS n
        FROM (
            SELECT tour, winner_id AS player_id, winner_name AS name
            FROM tml_matches
            {where_sql}
            {"AND" if tour_filter else "WHERE"} winner_id IS NOT NULL
            UNION ALL
            SELECT tour, loser_id AS player_id, loser_name AS name
            FROM tml_matches
            {where_sql}
            {"AND" if tour_filter else "WHERE"} loser_id IS NOT NULL
        )
        GROUP BY tour, player_id, name
        """,
        tour_params + tour_params,
    ).fetchall():
        key = (str(row_tour).upper(), str(pid).strip())
        match_counts[key] += int(cnt)
        if name:
            name_str = str(name).strip()
            match_names[key].add(name_str)
            match_canonical.setdefault(key, name_str)

    by_key: dict[tuple[str, str], _Candidate] = {}
    by_norm: dict[str, set[_Candidate]] = defaultdict(set)
    by_compact: dict[str, set[_Candidate]] = defaultdict(set)
    by_sorted_tokens: dict[str, set[_Candidate]] = defaultdict(set)

    def register(row_tour: str, pid: str, canonical: str, aliases: set[str]) -> None:
        canon_norm = normalize_player_name(canonical)
        entry: _Candidate = (row_tour, pid, canonical, canon_norm)
        by_key[(row_tour, pid)] = entry
        for alias in aliases:
            norm = normalize_player_name(alias)
            if not norm:
                continue
            by_norm[norm].add(entry)
            by_compact[norm.replace(" ", "")].add(entry)
            tokens = norm.split()
            if len(tokens) >= 2:
                by_sorted_tokens[" ".join(sorted(tokens))].add(entry)

    # First pass: index players from tml_players.
    for row_tour, pid, player_name, atp_name in conn.execute(
        f"""
        SELECT tour, player_id, player, atpname
        FROM tml_players
        {where_sql}
        {"AND" if tour_filter else "WHERE"} player_id IS NOT NULL
        """,
        tour_params,
    ).fetchall():
        tour_str = str(row_tour).upper()
        pid_str = str(pid).strip()
        key = (tour_str, pid_str)
        aliases: set[str] = set()
        if player_name:
            aliases.add(str(player_name).strip())
        if atp_name:
            aliases.add(str(atp_name).strip())
        aliases.update(match_names.get(key, set()))
        canonical = (
            match_canonical.get(key)
            or (str(atp_name).strip() if atp_name else None)
            or (str(player_name).strip() if player_name else None)
            or pid_str
        )
        register(tour_str, pid_str, canonical, aliases)

    # Second pass: ensure any player appearing only in tml_matches is also indexed.
    for key, names in match_names.items():
        if key not in by_key:
            canonical = match_canonical[key]
            register(key[0], key[1], canonical, names)

    return by_key, by_norm, by_compact, by_sorted_tokens, dict(match_counts)


def _pick_best_candidate(
    candidates: set[_Candidate],
    match_counts: dict[tuple[str, str], int],
) -> _Candidate | None:
    """Return the single candidate, or disambiguate if only one has 2024-2026 TML matches."""
    if not candidates:
        return None
    if len(candidates) == 1:
        return next(iter(candidates))
    active = [c for c in candidates if match_counts.get((c[0], c[1]), 0) > 0]
    if len(active) == 1:
        return active[0]
    return None


def build_player_resolution(conn: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """Populate `player_resolution` mapping `(tour, mcp_name)` to `(tour, tml_player_id)`."""
    mcp_pairs = conn.execute(
        """
        SELECT DISTINCT tour, player_name
        FROM (
            SELECT tour, player_1 AS player_name FROM mcp_matches
            UNION ALL
            SELECT tour, player_2 AS player_name FROM mcp_matches
        )
        WHERE player_name IS NOT NULL AND TRIM(player_name) <> ''
        ORDER BY tour, player_name
        """
    ).fetchall()

    tours_present = sorted({str(tour).upper() for tour, _ in mcp_pairs})
    indexes_by_tour = {tour: _build_tml_indexes(conn, tour=tour) for tour in tours_present}

    rows: list[tuple[str, str, str, str | None, str | None, str | None, str]] = []
    method_counts: Counter[str] = Counter()

    for raw_tour, mcp_name in mcp_pairs:
        tour = str(raw_tour).upper()
        _, by_norm, by_compact, by_sorted_tokens, match_counts = indexes_by_tour[tour]
        mcp_norm = normalize_player_name(mcp_name)
        mcp_compact = mcp_norm.replace(" ", "")
        resolved: _Candidate | None = None
        method = "unmatched"

        # 1. Explicit alias table.
        alias_target = PLAYER_ALIASES.get(mcp_norm)
        if alias_target and alias_target != mcp_norm:
            candidate = _pick_best_candidate(by_norm.get(alias_target, set()), match_counts)
            if candidate is None:
                candidate = _pick_best_candidate(
                    by_compact.get(alias_target.replace(" ", ""), set()),
                    match_counts,
                )
            if candidate is not None:
                resolved = candidate
                method = "alias"

        # 2. Exact normalized match.
        if resolved is None:
            candidate = _pick_best_candidate(by_norm.get(mcp_norm, set()), match_counts)
            if candidate is not None:
                resolved = candidate
                method = "exact"

        # 3. Exact compact match (handles punctuation/initial spacing differences).
        if resolved is None and mcp_compact:
            candidate = _pick_best_candidate(by_compact.get(mcp_compact, set()), match_counts)
            if candidate is not None:
                resolved = candidate
                method = "compact"

        # 4. Reversed / reordered tokens (e.g., "Bu Yunchaokete" <-> "Yunchaokete Bu").
        if resolved is None:
            tokens = mcp_norm.split()
            if len(tokens) >= 2:
                key = " ".join(sorted(tokens))
                candidate = _pick_best_candidate(by_sorted_tokens.get(key, set()), match_counts)
                if candidate is not None:
                    resolved = candidate
                    method = "token_order"

        if resolved is not None:
            _, pid, canonical, canon_norm = resolved
            rows.append((tour, mcp_name, mcp_norm, pid, canonical, canon_norm, method))
        else:
            rows.append((tour, mcp_name, mcp_norm, None, None, None, "unmatched"))
        method_counts[method] += 1

    conn.execute("DROP TABLE IF EXISTS player_resolution")
    conn.execute(
        """
        CREATE TABLE player_resolution (
            tour VARCHAR,
            mcp_name VARCHAR,
            mcp_norm_name VARCHAR,
            tml_player_id VARCHAR,
            tml_canonical_name VARCHAR,
            tml_norm_name VARCHAR,
            match_method VARCHAR
        )
        """
    )
    if rows:
        conn.executemany(
            "INSERT INTO player_resolution VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )

    return dict(method_counts)


def _format_player_match(
    conn: duckdb.DuckDBPyConnection,
    entry: _Candidate,
    match_counts: dict[tuple[str, str], int],
) -> PlayerMatch:
    tour, pid, canonical, canon_norm = entry
    mcp_rows = conn.execute(
        """
        SELECT DISTINCT mcp_name, mcp_norm_name
        FROM player_resolution
        WHERE tour = ? AND tml_player_id = ?
        ORDER BY mcp_name
        """,
        [tour, pid],
    ).fetchall()
    mcp_names = [r[0] for r in mcp_rows]
    mcp_norms = [r[1] for r in mcp_rows]
    if mcp_norms:
        placeholders = ", ".join(["?"] * len(mcp_norms))
        mcp_count = int(
            conn.execute(
                f"""
                SELECT COUNT(*)
                FROM mcp_matches
                WHERE tour = ?
                  AND (player_1_norm_name IN ({placeholders})
                       OR player_2_norm_name IN ({placeholders}))
                """,
                [tour, *mcp_norms, *mcp_norms],
            ).fetchone()[0]
        )
    else:
        mcp_count = 0

    return PlayerMatch(
        tour=tour,
        player_id=pid,
        canonical_name=canonical,
        norm_name=canon_norm,
        mcp_names=mcp_names,
        tml_matches=match_counts.get((tour, pid), 0),
        mcp_matches=mcp_count,
    )


def _fmt_ambiguous(
    candidates: list[_Candidate],
    match_counts: dict[tuple[str, str], int],
) -> str:
    ordered = sorted(
        candidates,
        key=lambda c: (-match_counts.get((c[0], c[1]), 0), c[2], c[0]),
    )
    return ", ".join(f"{c[2]} ({c[0]})" for c in ordered[:8])


def resolve_player(
    conn: duckdb.DuckDBPyConnection,
    query: str,
    *,
    tour: str | None = None,
) -> PlayerMatch:
    """Resolve a user-supplied player string to a single `(tour, player_id)` and MCP names."""
    q_norm = normalize_player_name(query)
    if not q_norm:
        raise ValueError("Player query must not be empty.")
    q_compact = q_norm.replace(" ", "")
    tour_filter = _normalize_tour_filter(tour)

    by_key, by_norm, by_compact, _, match_counts = _build_tml_indexes(conn, tour=tour_filter)

    def maybe_resolve(candidates: set[_Candidate], label: str) -> PlayerMatch | None:
        if not candidates:
            return None
        if len(candidates) == 1:
            return _format_player_match(conn, next(iter(candidates)), match_counts)
        active = [c for c in candidates if match_counts.get((c[0], c[1]), 0) > 0]
        if len(active) == 1:
            return _format_player_match(conn, active[0], match_counts)
        pool = active if active else list(candidates)
        raise ValueError(
            f"Ambiguous player query {query!r} ({label}): {_fmt_ambiguous(pool, match_counts)}"
        )

    # 1. Exact normalized match.
    result = maybe_resolve(by_norm.get(q_norm, set()), "exact match")
    if result is not None:
        return result

    # 2. Exact compact match.
    result = maybe_resolve(by_compact.get(q_compact, set()), "compact match")
    if result is not None:
        return result

    # 3. Alias table (either forward MCP->TML or direct lookup via player_resolution).
    alias_target = PLAYER_ALIASES.get(q_norm)
    if alias_target:
        result = maybe_resolve(by_norm.get(alias_target, set()), "alias match")
        if result is not None:
            return result

    res_where = "AND tour = ?" if tour_filter else ""
    res_params: list[object] = [q_norm, tour_filter] if tour_filter else [q_norm]
    res_rows = conn.execute(
        f"""
        SELECT DISTINCT tour, tml_player_id
        FROM player_resolution
        WHERE mcp_norm_name = ? AND tml_player_id IS NOT NULL {res_where}
        """,
        res_params,
    ).fetchall()
    if res_rows:
        entries = {
            by_key[(str(t).upper(), str(pid))]
            for t, pid in res_rows
            if (str(t).upper(), str(pid)) in by_key
        }
        result = maybe_resolve(entries, "resolution table match")
        if result is not None:
            return result

    # 4. Last-name / trailing-token match (prefer active 2024-2026 players first).
    q_tokens = q_norm.split()
    active_last: set[_Candidate] = set()
    all_last: set[_Candidate] = set()

    for entry in by_key.values():
        entry_tokens = entry[3].split()
        if not entry_tokens or len(entry_tokens) < len(q_tokens):
            continue
        if entry_tokens[-len(q_tokens) :] == q_tokens:
            all_last.add(entry)
            if match_counts.get((entry[0], entry[1]), 0) > 0:
                active_last.add(entry)

    if len(active_last) == 1:
        return _format_player_match(conn, next(iter(active_last)), match_counts)
    if len(active_last) > 1:
        raise ValueError(
            f"Ambiguous player query {query!r} among active players: "
            f"{_fmt_ambiguous(list(active_last), match_counts)}"
        )

    if len(all_last) == 1:
        return _format_player_match(conn, next(iter(all_last)), match_counts)
    if len(all_last) > 1:
        raise ValueError(
            f"Ambiguous player query {query!r}: {_fmt_ambiguous(list(all_last), match_counts)}"
        )

    tour_note = f" in {tour_filter}" if tour_filter else ""
    raise ValueError(f"Player not found{tour_note}: {query!r}")


def check_mcp_coverage(
    conn: duckdb.DuckDBPyConnection,
    player: str,
    start_date: str,
    end_date: str,
    *,
    surface: str | None = None,
    tour: str | None = None,
) -> CoverageReport:
    """Compare Tier 1 (TML) matches against Tier 2 (MCP) charted matches for a player window."""
    start_dt = _parse_iso_date(start_date)
    end_dt = _parse_iso_date(end_date)
    if end_dt < start_dt:
        raise ValueError(f"end_date ({end_date}) must be >= start_date ({start_date})")

    resolved = resolve_player(conn, player, tour=tour)
    surface_clean = surface.strip().lower() if surface else None

    # Tier 1: TML matches scoped to resolved tour.
    tml_params: list[object] = [
        resolved.player_id,
        resolved.player_id,
        resolved.tour,
        resolved.player_id,
        resolved.player_id,
        start_dt,
        end_dt,
    ]
    tml_surface_sql = ""
    if surface_clean:
        tml_surface_sql = "AND LOWER(surface) = ?"
        tml_params.append(surface_clean)

    tml_rows = conn.execute(
        f"""
        SELECT
            tourney_id,
            match_num,
            tourney_date_dt,
            CASE WHEN winner_id = ? THEN loser_id ELSE winner_id END AS opponent_id,
            CASE WHEN winner_id = ? THEN loser_norm_name ELSE winner_norm_name END AS opponent_norm
        FROM tml_matches
        WHERE tour = ?
          AND (winner_id = ? OR loser_id = ?)
          AND tourney_date_dt BETWEEN ? AND ?
          {tml_surface_sql}
        """,
        tml_params,
    ).fetchall()

    tml_count = len(tml_rows)

    # Tier 2: MCP matches resolved to this player within the same tour.
    mcp_norms = [normalize_player_name(name) for name in resolved.mcp_names]
    if not mcp_norms:
        mcp_rows: list[tuple[str, date, str | None, str | None]] = []
    else:
        placeholders = ", ".join(["?"] * len(mcp_norms))
        mcp_surface_sql = ""
        mcp_params: list[object] = [
            resolved.tour,
            *mcp_norms,
            *mcp_norms,
            resolved.tour,
            *mcp_norms,
            *mcp_norms,
            start_dt,
            end_dt,
        ]
        if surface_clean:
            mcp_surface_sql = "AND LOWER(m.surface) = ?"
            mcp_params.append(surface_clean)

        mcp_rows = conn.execute(
            f"""
            WITH res AS (
                SELECT DISTINCT mcp_norm_name, tml_player_id
                FROM player_resolution
                WHERE tour = ? AND tml_player_id IS NOT NULL
            )
            SELECT DISTINCT
                m.match_id,
                m.match_date,
                CASE
                    WHEN m.player_1_norm_name IN ({placeholders}) THEN r2.tml_player_id
                    ELSE r1.tml_player_id
                END AS opponent_id,
                CASE
                    WHEN m.player_1_norm_name IN ({placeholders}) THEN m.player_2_norm_name
                    ELSE m.player_1_norm_name
                END AS opponent_norm
            FROM mcp_matches m
            LEFT JOIN res r1 ON m.player_1_norm_name = r1.mcp_norm_name
            LEFT JOIN res r2 ON m.player_2_norm_name = r2.mcp_norm_name
            WHERE m.tour = ?
              AND (m.player_1_norm_name IN ({placeholders}) OR m.player_2_norm_name IN ({placeholders}))
              AND m.match_date BETWEEN ? AND ?
              {mcp_surface_sql}
            """,
            mcp_params,
        ).fetchall()

    mcp_total = len(mcp_rows)

    # Link MCP matches to TML matches by opponent + tournament-week date window (-3 to +14 days).
    matched_tml_keys: set[tuple[str, int | str | None]] = set()
    matched_mcp_ids: set[str] = set()

    for mcp_match_id, mcp_date, mcp_opp_id, mcp_opp_norm in mcp_rows:
        if mcp_date is None:
            continue
        best_tml_key: tuple[str, int | str | None] | None = None
        best_delta: int | None = None
        for tourney_id, match_num, tourney_date_dt, tml_opp_id, tml_opp_norm in tml_rows:
            key = (tourney_id, match_num)
            if key in matched_tml_keys or tourney_date_dt is None:
                continue
            opp_match = (mcp_opp_id and tml_opp_id and mcp_opp_id == tml_opp_id) or (
                mcp_opp_norm and tml_opp_norm and mcp_opp_norm == tml_opp_norm
            )
            if not opp_match:
                continue
            delta = (mcp_date - tourney_date_dt).days
            if -3 <= delta <= 14 and (best_delta is None or abs(delta) < abs(best_delta)):
                best_delta = delta
                best_tml_key = key
        if best_tml_key is not None:
            matched_tml_keys.add(best_tml_key)
            matched_mcp_ids.add(mcp_match_id)

    linked = len(matched_tml_keys)
    unmatched_mcp = mcp_total - len(matched_mcp_ids)
    coverage_pct = round(100.0 * linked / tml_count, 1) if tml_count > 0 else 0.0

    surface_label = f" on {surface.strip()}" if surface else ""
    summary = (
        f"{resolved.canonical_name} ({resolved.tour}, {start_date} to {end_date}{surface_label}): "
        f"Charted data available for {linked} of {tml_count} {resolved.tour} matches ({coverage_pct:.1f}%)"
    )
    if unmatched_mcp > 0:
        summary += f"; {unmatched_mcp} additional MCP match(es) not linked to {resolved.tour} Tour TML rows"

    return CoverageReport(
        tour=resolved.tour,
        player_id=resolved.player_id,
        player_name=resolved.canonical_name,
        start_date=start_date,
        end_date=end_date,
        surface=surface.strip() if surface else None,
        tml_matches=tml_count,
        mcp_matches_total=mcp_total,
        mcp_matches_linked_to_tml=linked,
        coverage_pct=coverage_pct,
        unmatched_mcp_matches=unmatched_mcp,
        summary=summary,
    )
