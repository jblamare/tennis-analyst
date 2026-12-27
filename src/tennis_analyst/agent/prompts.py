"""System instructions, DuckDB schema guide, and prompt builders for the analyst agent."""

from __future__ import annotations

import json
from typing import Any

from tennis_analyst.agent.state import HypothesisPlan, StepRecord

SYSTEM_INSTRUCTION = (
    "You are an expert ATP and WTA tennis tactical analyst working strictly from a local DuckDB database. "
    "Never invent numbers. Always ground every claim, percentage, and count in actual tool outputs, "
    "and explicitly report sample coverage when using Tier 2 (Match Charting Project) data."
)

DEFAULT_COVERAGE_NOTE = "ATP & WTA historical matches (see ingest_metadata for exact year ranges)"

SCHEMA_GUIDE = """\
### DuckDB Schema Guide (`data/tennis.duckdb`)

#### Tier 1 — Complete Match-Level Data (TennisMyLife)
- `tml_matches`:
  - Tour: `tour` (`'ATP'` or `'WTA'`). Always filter by `tour` when a question is tour-specific!
  - Meta: `tourney_id`, `tourney_name`, `surface` ('Hard','Clay','Grass','Carpet'), `draw_size`, `tourney_level` ('G','M','A','F','D', etc.), `indoor` ('O','I'), `tourney_date` (VARCHAR YYYYMMDD), `tourney_date_dt` (DATE — tournament start week), `season` (INT), `match_num`, `score`, `best_of`, `round`, `minutes`, `is_ongoing` (BOOLEAN).
  - Winner/Loser: `winner_id`, `winner_name`, `winner_norm_name` (lowercase ASCII, no accents/punct), `winner_seed`, `winner_entry`, `winner_hand`, `winner_ht`, `winner_ioc`, `winner_age`, `winner_rank`, `winner_rank_points`, and matching `loser_*` columns.
  - Box score stats: `w_ace`, `w_df`, `w_svpt`, `w_1stIn`, `w_1stWon`, `w_2ndWon`, `w_SvGms`, `w_bpSaved`, `w_bpFaced`, and matching `l_*` columns.
  - Tip: A player's **1st serve return pts won** on a match = opponent's `1stIn - 1stWon`; **2nd serve return pts won** = opponent's `(svpt - 1stIn) - 2ndWon` (remember `df` counts in `svpt - 1stIn`!).
  - Tip: Match player names reliably with `winner_norm_name LIKE '%alcaraz%'` or `LOWER(winner_name)`.
  - Tip: Grand Slam singles titles = matches where `tourney_level = 'G' AND round = 'F'` (winner is `winner_id` / `winner_name`).
  - Tip: Official ATP/WTA match counts and W/L records EXCLUDE walkovers (filter `UPPER(COALESCE(score, '')) NOT LIKE '%W/O%'`), while retirements (`RET`) DO count as played matches. When counting matches or W/L records, exclude walkovers by default (and optionally note any excluded walkovers in a footnote).
- `tml_players`: `tour` (`'ATP'` or `'WTA'`), `player_id`, `player`, `atpname`, `canonical_name`, `norm_name`, `compact_name`, `birthdate`, `weight`, `height`, `turnedpro`, `hand`, `backhand`, `ioc`.
  - **CRITICAL JOIN RULE:** Always join `tml_players` and `player_resolution` on **both `tour` AND `player_id`** — WTA numeric IDs can collide with legacy numeric ATP IDs.
- `player_resolution`: bridge table (`tour`, `mcp_name`, `mcp_norm_name`, `tml_player_id`, `tml_canonical_name`, `tml_norm_name`, `match_method`).

#### Tier 2 — Partial Shot-by-Shot & Tactical Data (Match Charting Project)
- `mcp_matches`: `tour` (`'ATP'` or `'WTA'`), `match_id` (`-M-` for ATP, `-W-` for WTA), `player_1`, `player_2`, `player_1_norm_name`, `player_2_norm_name`, `pl1_hand`, `pl2_hand`, `date`, `match_date` (DATE), `season`, `tournament`, `round`, `time`, `court`, `surface` ('Hard','Clay','Grass', may be NULL), `umpire`, `best_of`, `final_tb`, `charted_by`.
  - **CRITICAL WINNER RULE:** `player_1` is **NOT** always the winner! To know who won/lost an MCP match, use:
    ```sql
    WITH mcp_winners AS (
        SELECT match_id, pt_winner AS winner_num
        FROM (
            SELECT match_id, pt_winner,
                   ROW_NUMBER() OVER (PARTITION BY match_id ORDER BY pt DESC) AS rn
            FROM mcp_points
        )
        WHERE rn = 1
    )
    ```
    Then `winner_num = 1` means `player_1` won; `winner_num = 2` means `player_2` won.
- `mcp_points`: `match_id`, `pt`, `set1`, `set2`, `gm1`, `gm2`, `pts`, `gm_num`, `tb_set`, `svr` (1=player_1, 2=player_2), `first_serve` (VARCHAR), `second_serve` (VARCHAR), `notes`, `pt_winner` (1 or 2).
  - Point strings: serve direction `4`=wide, `5`=body, `6`=T, `0`=unknown; `*`=ace, `#`=forced error/unreturned, `@`=unforced error; return/rally shots `f`=FH, `b`=BH, `s`=BH slice, `r`=FH slice, `v`/`z`=volley, `d`=drop shot, `l`=lob, `o`=overhead; shot target `1`=FH side/deuce, `2`=middle, `3`=BH side/ad; depth `7`=short, `8`=mid, `9`=deep; error types `n`=net, `w`=wide, `d`=deep, `x`=wide+deep.
- Pre-aggregated `mcp_stats_*` tables (ALWAYS filter `"row"` or `set` properly and ALWAYS double-quote `"row"`!):
  - `mcp_stats_overview`: `match_id`, `player`, `set` ('Total','1','2','3','4','5'), `serve_pts`, `aces`, `dfs`, `first_in`, `first_won`, `second_in`, `second_won`, `bk_pts`, `bp_saved`, `return_pts`, `return_pts_won`, `winners`, `winners_fh`, `winners_bh`, `unforced`, `unforced_fh`, `unforced_bh`.
  - `mcp_stats_serve_basics`: `match_id`, `player`, `"row"` ('1','2','Total'), `pts`, `pts_won`, `aces`, `unret`, `forced_err`, `pts_won_lte_3_shots`, `wide`, `body`, `t`.
  - `mcp_stats_serve_direction`: `match_id`, `player`, `"row"` ('1','2','Total'), `deuce_wide`, `deuce_middle`, `deuce_t`, `ad_wide`, `ad_middle`, `ad_t`, `err_net`, `err_wide`, `err_deep`, `err_wide_deep`, `err_foot`, `err_unknown`.
  - `mcp_stats_return_outcomes`: `match_id`, `player`, `"row"` ('Total','v1st','v2nd','fh','bh','gs','sl','A','D','4','5','6','4A','4D','5A','5D','6A','6D','7','89','9'), `pts`, `pts_won`, `returnable`, `returnable_won`, `in_play`, `in_play_won`, `winners`, `total_shots`.
  - `mcp_stats_return_depth`: `match_id`, `player`, `"row"` ('Total','v1st','v2nd','fh','bh','gs','sl','A','D','4','5','6','4A','4D','5A','5D','6A','6D'), `returnable`, `shallow`, `deep`, `very_deep`, `unforced`, `err_net`, `err_deep`, `err_wide`, `err_wide_deep`.
  - `mcp_stats_rally`: `match_id`, `server`, `returner`, `"row"` ('Total','1-3','4-6','7-9','10','1-3-1','1-3-2','4-6-1','4-6-2','7-9-1','7-9-2','10-1','10-2'), `pts`, `pl1_won`, `pl1_winners`, `pl1_forced`, `pl1_unforced`, `pl2_won`, `pl2_winners`, `pl2_forced`, `pl2_unforced` (`pl1_*` = server, `pl2_*` = returner; suffix `-1`/`-2` = after 1st/2nd serve).
  - `mcp_stats_key_points_serve`: `match_id`, `player`, `"row"` ('BP','Deuce','GP','STotal'), `pts`, `pts_won`, `first_in`, `aces`, `svc_winners`, `rally_winners`, `rally_forced`, `unforced`, `dfs`.
  - `mcp_stats_key_points_return`: `match_id`, `player`, `"row"` ('BPO','DeuceR','GPF','RTotal'), `pts`, `pts_won`, `rally_winners`, `rally_forced`, `unforced`.
  - `mcp_stats_shot_types`: `match_id`, `player`, `"row"` ('F','B','Fgs','Bgs','Dr','Net','Base',...), `shots`, `pt_ending`, `winners`, `induced_forced`, `unforced`, `serve_return`, `shots_in_pts_won`, `shots_in_pts_lost`.
  - Additional tables available (inspect with `list_tables_and_schemas` if needed): `mcp_stats_net_points`, `mcp_stats_serve_influence`, `mcp_stats_shot_direction`, `mcp_stats_shot_dir_outcomes`, `mcp_stats_snv`, `mcp_stats_sv_break_split`, `mcp_stats_sv_break_total`.
"""


def build_router_prompt(
    question: str,
    *,
    coverage_note: str = DEFAULT_COVERAGE_NOTE,
) -> str:
    return f"""\
Classify the user's ATP/WTA tennis question into one of two paths:
- `"fast"`: Simple factual lookup answerable by a single SQL query against Tier 1 `tml_matches` / `tml_players` (e.g., match counts, win/loss records, Grand Slam counts, rankings, head-to-head counts, surface records, tournament results).
- `"investigation"`: Open-ended "why/how" tactical question, comparison of playing styles/patterns, serve placement, return depth, rally lengths, shot types, break-point patterns, or anything needing Tier 2 Match Charting Project data or multi-step analysis.

Also extract any mentioned:
- `players`: list of player names mentioned (e.g., `["Carlos Alcaraz"]`). Empty if none.
- `start_date` and `end_date`: ISO dates `YYYY-MM-DD` covering the timeframe mentioned (e.g., "in 2025" -> `2025-01-01` to `2025-12-31`). Default to `null` if no timeframe is specified.
- `surface`: `'Hard'`, `'Clay'`, or `'Grass'` if explicitly specified, else `null`.
- `tour`: `'ATP'` or `'WTA'` if known from the player(s) or question, else `null`.

Database coverage: {coverage_note}

User question: {question}
"""


def build_fast_sql_prompt(
    question: str,
    *,
    previous_sql: str | None = None,
    feedback: str | None = None,
    coverage_note: str = DEFAULT_COVERAGE_NOTE,
) -> str:
    retry_block = ""
    if previous_sql or feedback:
        retry_block = f"""
### Previous Attempt Failed / Returned Empty Rows
Previous SQL:
```sql
{previous_sql or ''}
```
Feedback: {feedback or ''}
Fix the SQL query and verify filters (dates, surface casing, `winner_norm_name` / `loser_norm_name`).
"""

    return f"""\
Write a single read-only DuckDB SQL query against Tier 1 (`tml_matches`, `tml_players`) to answer the user's question accurately.

Database coverage: {coverage_note}

{SCHEMA_GUIDE}
{retry_block}
User question: {question}
"""


def build_fast_answer_prompt(question: str, sql: str, sql_result: dict[str, Any]) -> str:
    return f"""\
Answer the user's question concisely using ONLY the SQL query result below. Cite exact numbers.
If the result is empty or errored, state that honestly without guessing.

Question: {question}

SQL executed:
```sql
{sql}
```

Result:
{json.dumps(sql_result, indent=2, default=str)}
"""


def _format_prior_steps(steps: list[StepRecord]) -> str:
    if not steps:
        return "(none yet — this is iteration 1)"
    blocks: list[str] = []
    for step in steps:
        blocks.append(
            f"#### Iteration {step.iteration} [{step.verdict} -> {step.action}]\n"
            f"- Hypothesis: {step.hypothesis}\n"
            f"- Tool: `{step.tool_name}` (ok={step.tool_ok})\n"
            f"- Key finding: {step.key_finding}\n"
            f"- Next angle: {step.next_angle or 'none'}\n"
            f"- Output excerpt:\n{step.output_summary[:900]}"
        )
    return "\n\n".join(blocks)


def build_hypothesize_prompt(
    question: str,
    *,
    iteration: int,
    max_iterations: int,
    coverage_reports: list[dict[str, Any]],
    steps: list[StepRecord],
    last_next_angle: str | None,
    coverage_note: str = DEFAULT_COVERAGE_NOTE,
) -> str:
    coverage_text = (
        json.dumps(coverage_reports, indent=2, default=str) if coverage_reports else "(none)"
    )
    angle_note = (
        f"Suggested next angle from previous step: {last_next_angle}\n"
        if last_next_angle
        else ""
    )

    return f"""\
You are running iteration {iteration} of {max_iterations} in a hypothesis-driven tennis investigation.

### User Question
{question}

### Database Coverage
{coverage_note}

### Tier 1 vs Tier 2 Sample Coverage
{coverage_text}

### Completed Investigation Steps
{_format_prior_steps(steps)}

{angle_note}
### Schema Reference
{SCHEMA_GUIDE}

### Instructions
Form ONE concrete, testable tactical hypothesis that has NOT been tested yet (or fix a previous query error), and pick ONE tool call:
- `run_sql`: set `sql_query` (single read-only DuckDB query). Preferred for fast aggregations across `tml_matches`, `mcp_matches`, `mcp_stats_*`, and `mcp_points`.
- `run_python`: set `python_code` (Python with pre-loaded `conn` read-only DuckDB, `pd`, `np`, `plt`, `save_chart(filename)`). Use for decoding raw `mcp_points` shot strings, multi-table comparisons, or generating a helpful chart in `outputs/` once you have solid numbers.
- `list_tables_and_schemas`: set optional `table_filter` if you need exact columns for an extra `mcp_stats_*` table.
- `check_mcp_coverage`: set `coverage_player`, `coverage_start_date`, `coverage_end_date`, optional `coverage_surface`, optional `coverage_tour` (`'ATP'` or `'WTA'`) if checking an additional player/window.

Guidelines:
- Always compare losses vs. wins (or player vs. opponent/baseline) so findings are meaningful, not raw totals alone.
- Include sample sizes (`COUNT(DISTINCT match_id)` and point counts) in SQL/Python outputs!
- Use `LOWER(surface) = 'hard'` (etc.) and always double-quote `"row"`.
- In `mcp_matches`, NEVER assume `player_1` is the winner — use the `mcp_winners` CTE from `mcp_points`!
- Avoid repeating a failed or already-answered query verbatim.
"""


def build_inspect_prompt(
    question: str,
    *,
    iteration: int,
    max_iterations: int,
    plan: HypothesisPlan,
    tool_result: dict[str, Any],
    steps: list[StepRecord],
) -> str:
    remaining = max_iterations - iteration
    return f"""\
Evaluate the latest investigation step against the user's question.

Question: {question}
Iteration: {iteration} / {max_iterations} (remaining pivots allowed: {remaining})

Hypothesis tested: {plan.hypothesis}
Tool called: `{plan.tool_name}`
Tool result:
{json.dumps(tool_result, indent=2, default=str)[:4500]}

Prior steps count: {len(steps)}

Decide:
- `verdict`: `"supported"`, `"refuted"`, `"inconclusive"`, or `"error"`.
- `key_finding`: concise summary citing exact numbers from the tool output (including sample size).
- `action`:
  - `"pivot"` if more evidence is needed, the hypothesis was refuted/inconclusive/errored, or an important complementary angle remains untested (e.g., return depth, serve direction, rally length, BP/deuce pressure, opponent serve quality, shot types, or a chart when helpful).
  - `"synthesize"` if you now have strong, well-quantified evidence answering the question thoroughly (typically after 2–5 good steps).
- `next_angle`: when pivoting, specify the concrete next tactical angle (or SQL/Python fix) to test.
"""


def build_synthesize_prompt(
    question: str,
    *,
    coverage_reports: list[dict[str, Any]],
    steps: list[StepRecord],
    saved_charts: list[str],
) -> str:
    coverage_text = (
        json.dumps(coverage_reports, indent=2, default=str) if coverage_reports else "(no coverage reports)"
    )
    charts_text = "\n".join(f"- {path}" for path in saved_charts) if saved_charts else "(none)"
    return f"""\
Write a clear, concise, evidence-backed tactical analysis answering the user's question.

### Question
{question}

### Tier 1 vs Tier 2 Sample Coverage
{coverage_text}

### Investigation Steps & Findings
{_format_prior_steps(steps)}

### Saved Charts
{charts_text}

### Requirements
- Lead with a direct takeaway answering "why/how" in 1–2 sentences.
- Explicitly report sample coverage (e.g., "Charted Match Charting Project data covers X of Y ATP matches (Z%)") and distinguish Tier 1 complete box-score metrics from Tier 2 charted metrics.
- Cite exact numbers, percentages, and sample sizes (matches and points) from the tool outputs — never invent or extrapolate numbers.
- Briefly note hypotheses that were refuted or showed no major difference (negative results matter in tactical analysis!).
- Mention any saved chart paths if charts were generated.
- Keep it tightly structured with short bullets or a small comparison table.
"""
