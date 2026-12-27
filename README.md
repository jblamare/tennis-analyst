# tennis-analyst

Local-first **ATP & WTA** tennis analyst agent powered by a two-tier DuckDB database and a LangGraph hypothesis-driven workflow.

## Data Architecture (`data/tennis.duckdb`)

- **Tier 1 — Complete Match-Level Data (Near-Live):** TennisMyLife CSVs from `https://stats.tennismylife.org/` (`1967.csv`–`2026.csv` for ATP, `1990_wta.csv`–`2026_wta.csv` for WTA, `ongoing_tourneys.csv`, `wta_ongoing_tourneys.csv`, `ATP_Database.csv`). Loaded into unified `tml_matches` and `tml_players` tables with a `tour` column (`'ATP'` / `'WTA'`; WTA player records are synthesized from match rows since TML has no standalone `WTA_Database.csv`).
- **Tier 2 — Shot-by-Shot & Tactical Data (Partial Coverage):** `JeffSackmann/tennis_MatchChartingProject` (`charting-{m|w}-matches.csv`, all three point files `to-2009`, `2010s`, `2020s`, and all 16 `charting-{m|w}-stats-*.csv` files — full history). Loaded into unified `mcp_matches` (with `tour`), `mcp_points`, and `mcp_stats_*`.
- **Cross-Tier Bridge:** `player_resolution` maps `(tour, mcp_name)` pairs to official `(tour, player_id)` keys using exact normalization, compact matching, token-order matching, and a small explicit `PLAYER_ALIASES` dictionary. Always join `tml_players` and `player_resolution` on **both `tour` and `player_id`** (WTA numeric IDs can collide with legacy numeric ATP IDs).

## Agent Architecture (Step 2 — LangGraph)

Built with `StateGraph` in `src/tennis_analyst/agent/graph.py`:

```mermaid
graph TD
    __start__([__start__]) --> route_query(route_query)
    route_query -. fast .-> fast_path(fast_path)
    route_query -. investigation .-> coverage_check(coverage_check)
    fast_path --> __end__([__end__])
    coverage_check --> hypothesize(hypothesize)
    hypothesize --> execute(execute)
    execute --> inspect_and_pivot(inspect_and_pivot)
    inspect_and_pivot -. pivot .-> hypothesize
    inspect_and_pivot -. synthesize .-> synthesize(synthesize)
    synthesize --> __end__
```

- **Fast Path:** Simple factual lookups route to a single read-only SQL query against Tier 1 (`tml_matches` / `tml_players`), automatically retrying once on SQL error or empty result, then returning a grounded answer. Official ATP match counts exclude walkovers (`W/O`); retirements (`RET`) count as played matches.
- **Investigation Loop (Cyclic, bounded to `max_iterations=6`):**
  1. **Coverage Check** compares Tier 1 ATP matches against Tier 2 charted MCP matches so the agent explicitly reports sample coverage.
  2. **Hypothesize** forms one concrete, testable tactical hypothesis and selects a tool call.
  3. **Execute** runs the tool and captures timing, output summaries, and any generated charts.
  4. **Inspect & Pivot** marks the hypothesis `supported`, `refuted`, `inconclusive`, or `error`, then either pivots to a new angle or moves to synthesis.
  5. **Synthesize** produces a concise, evidence-backed analysis citing exact numbers, sample coverage, refuted hypotheses, and saved chart paths.

### Core Agent Tools (`src/tennis_analyst/agent/tools.py`)

| Tool | Purpose & Safety |
| --- | --- |
| `list_tables_and_schemas(table_filter)` | Inspects DuckDB base tables, row counts, and column types on a read-only connection. |
| `run_sql(query, max_rows=25)` | Executes a single validated read-only SQL query (`read_only=True` connection, comment/literal stripping, forbidden-keyword blocklist, truncated markdown table output). |
| `run_python(code, timeout_seconds=30)` | Runs Python in an isolated subprocess with pre-loaded read-only `conn`, `pandas`, `numpy`, `matplotlib` (`Agg`), and `save_chart(filename)` saving PNG/SVG/JPG/PDF files under `outputs/`. |
| `check_mcp_coverage(player, start_date, end_date, surface)` | Deterministic Tier 1 vs. Tier 2 match coverage helper (matches tournament-week dates to MCP match dates within `[-3, +14]` days). |

### LLM Provider Configuration

`src/tennis_analyst/agent/llm.py` exposes a model-agnostic `LLMClient` protocol with a `GeminiLLMClient` implementation (`google-genai`). Configure via `.env` (or environment variables):

```env
GEMINI_API_KEY=
GEMINI_MODEL=gemini-helium
LLM_PROVIDER=gemini
TENNIS_ANALYST_DB_PATH=data/tennis.duckdb
TENNIS_ANALYST_RAW_DIR=data/raw
TENNIS_ANALYST_OUTPUTS_DIR=outputs
TENNIS_ANALYST_TRACES_DIR=traces
```

Override the model per run with `--model <model-id>`. To add another provider, implement `LLMClient` (`generate_text` and `generate_structured`) and register it in `create_llm_client()`.

### Outputs & Traces

- **Charts:** Saved by `run_python` via `save_chart(...)` into `outputs/` (gitignored).
- **Traces:** Every `ask` run appends structured JSONL events (`run_start`, `route`, `fast_sql` or `coverage_check`/`hypothesize`/`execute`/`inspect_and_pivot`, `synthesize`, `run_end`) to `traces/<run_id>.jsonl` (gitignored).

## Setup

Requires Python 3.15 (see `.python-version`, compatible with `>=3.12`) and `uv`:

```bash
uv sync
cp .env.example .env  # fill in GEMINI_API_KEY
```

## CLI Usage

Download source CSVs and build `data/tennis.duckdb`:

```bash
uv run tennis-analyst sync
uv run tennis-analyst sync --years 2024,2025,2026 --tours ATP,WTA
uv run tennis-analyst sync --tours WTA
uv run tennis-analyst sync --download-only
uv run tennis-analyst sync --skip-download
uv run tennis-analyst sync --force
```

Inspect tables and Tier 1 vs. Tier 2 coverage:

```bash
uv run tennis-analyst tables
uv run tennis-analyst coverage "Carlos Alcaraz" --start 2026-01-01 --end 2026-12-31
uv run tennis-analyst coverage "Iga Swiatek" --start 2025-01-01 --end 2025-12-31 --tour WTA
uv run tennis-analyst coverage "Carlos Alcaraz" --start 2025-01-01 --end 2025-12-31 --surface Hard
```

Ask the analyst agent:

```bash
uv run tennis-analyst ask "How many Grand Slams did Novak Djokovic win?"
uv run tennis-analyst ask "How many matches did Alcaraz play in 2026?"
uv run tennis-analyst ask "How many matches did Iga Swiatek play in 2025?"
uv run tennis-analyst ask "Why did Alcaraz struggle on second-serve returns in his hard-court losses in 2025?" --verbose
uv run tennis-analyst ask "Compare Sinner and Alcaraz serve direction on Hard in 2025" --max-iterations 5 --model gemini-helium
```

## Verification

```bash
uv run ruff check src tests
uv run pytest -v
```

`tests/test_smoke.py` automatically runs live checks against `data/tennis.duckdb` when synced and skips cleanly otherwise.

## Layout

```text
tennis-analyst/
├── pyproject.toml
├── .python-version              # 3.15
├── .env.example
├── data/
│   ├── raw/                     # cached TML + MCP CSVs (gitignored)
│   └── tennis.duckdb            # local DuckDB database (gitignored)
├── outputs/                     # charts saved by run_python (gitignored)
├── traces/                      # JSONL agent execution logs (gitignored)
├── src/tennis_analyst/
│   ├── config.py                # pydantic-settings configuration
│   ├── db.py                    # DuckDB connection & schema inspection
│   ├── players.py               # normalization, resolution & MCP coverage
│   ├── cli.py                   # typer CLI (sync, tables, coverage, ask)
│   ├── ingest/
│   │   ├── tml.py               # TennisMyLife manifest + CSV downloads
│   │   ├── mcp.py               # Match Charting Project discovery + downloads
│   │   └── pipeline.py          # DuckDB build, row repair, dedup, atomic swap
│   └── agent/
│       ├── llm.py               # LLMClient protocol + google-genai wrapper
│       ├── tools.py             # read-only SQL, schema, coverage, subprocess Python
│       ├── state.py             # Pydantic schemas + LangGraph AnalystState
│       ├── prompts.py           # SCHEMA_GUIDE + node prompt builders
│       ├── trace.py             # append-only JSONL TraceLogger
│       └── graph.py             # LangGraph StateGraph + run_analyst()
└── tests/
    ├── test_agent.py
    ├── test_ingest.py
    ├── test_players.py
    ├── test_smoke.py            # live DB smoke tests (auto-skipped if unsynced)
    └── test_tools.py
```
