"""Match Charting Project (Tier 2) file discovery and cached CSV downloads (ATP & WTA)."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx

from tennis_analyst.ingest.tml import VALID_TOURS, normalize_tours

MCP_CONTENTS_API_URL = (
    "https://api.github.com/repos/JeffSackmann/tennis_MatchChartingProject/contents"
)
MCP_RAW_BASE_URL = (
    "https://raw.githubusercontent.com/JeffSackmann/tennis_MatchChartingProject/master/"
)
MCP_CACHE_FILENAME = ".sha_cache.json"

TOUR_PREFIX_MAP: dict[str, str] = {
    "ATP": "m",
    "WTA": "w",
}

MCP_POINTS_SUFFIXES: tuple[str, ...] = (
    "to-2009",
    "2010s",
    "2020s",
)

MCP_STATS_SUFFIXES: tuple[str, ...] = (
    "KeyPointsReturn",
    "KeyPointsServe",
    "NetPoints",
    "Overview",
    "Rally",
    "ReturnDepth",
    "ReturnOutcomes",
    "ServeBasics",
    "ServeDirection",
    "ServeInfluence",
    "ShotDirOutcomes",
    "ShotDirection",
    "ShotTypes",
    "SnV",
    "SvBreakSplit",
    "SvBreakTotal",
)

# Backwards-compatible list of men's stats filenames.
DEFAULT_MCP_STATS_FILES: tuple[str, ...] = tuple(
    f"charting-m-stats-{suffix}.csv" for suffix in MCP_STATS_SUFFIXES
)


def _wanted_prefixes(tours: Sequence[str]) -> tuple[str, ...]:
    selected = normalize_tours(tours)
    return tuple(TOUR_PREFIX_MAP[t] for t in selected)


def _is_wanted_mcp_file(name: str, prefixes: tuple[str, ...]) -> bool:
    for prefix in prefixes:
        if name == f"charting-{prefix}-matches.csv":
            return True
        if name.startswith(f"charting-{prefix}-points-") and name.endswith(".csv"):
            return True
        if name.startswith(f"charting-{prefix}-stats-") and name.endswith(".csv"):
            return True
    return False


def _static_fallback_names(prefixes: tuple[str, ...]) -> list[str]:
    names: list[str] = []
    for prefix in prefixes:
        names.append(f"charting-{prefix}-matches.csv")
        names.extend(f"charting-{prefix}-points-{suffix}.csv" for suffix in MCP_POINTS_SUFFIXES)
        names.extend(f"charting-{prefix}-stats-{suffix}.csv" for suffix in MCP_STATS_SUFFIXES)
    return sorted(names)


def discover_mcp_files(
    client: httpx.Client,
    tours: Sequence[str] = VALID_TOURS,
) -> list[dict[str, Any]]:
    """Discover MCP CSVs via the GitHub contents API, falling back to the known static list."""
    prefixes = _wanted_prefixes(tours)
    try:
        resp = client.get(
            MCP_CONTENTS_API_URL,
            headers={"Accept": "application/vnd.github+json"},
            follow_redirects=True,
        )
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list):
            discovered = [
                {
                    "name": item["name"],
                    "url": item["download_url"],
                    "sha": item.get("sha"),
                    "size": item.get("size"),
                }
                for item in payload
                if isinstance(item, dict)
                and item.get("type") == "file"
                and isinstance(item.get("name"), str)
                and _is_wanted_mcp_file(item["name"], prefixes)
                and item.get("download_url")
            ]
            if discovered:
                return sorted(discovered, key=lambda x: x["name"])
    except httpx.HTTPError:
        pass

    return [
        {
            "name": name,
            "url": f"{MCP_RAW_BASE_URL}{name}",
            "sha": None,
            "size": None,
        }
        for name in _static_fallback_names(prefixes)
    ]


def _load_cache(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_cache(path: Path, cache: dict[str, dict[str, Any]]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _stream_download(client: httpx.Client, url: str, dest: Path) -> None:
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    try:
        with client.stream("GET", url, follow_redirects=True) as resp:
            resp.raise_for_status()
            with tmp.open("wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=1024 * 128):
                    fh.write(chunk)
        os.replace(tmp, dest)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise


def download_mcp_files(
    raw_dir: Path,
    *,
    tours: Sequence[str] = VALID_TOURS,
    force: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Path]:
    """Download Match Charting Project matches, all points files, and stats CSVs for `tours`."""
    mcp_dir = Path(raw_dir) / "mcp"
    mcp_dir.mkdir(parents=True, exist_ok=True)
    cache_path = mcp_dir / MCP_CACHE_FILENAME
    cache = _load_cache(cache_path)

    owns_client = client is None
    http_client = client or httpx.Client(timeout=httpx.Timeout(60.0, read=300.0))
    downloaded: dict[str, Path] = {}
    try:
        files = discover_mcp_files(http_client, tours=tours)
        for entry in files:
            name = entry["name"]
            dest = mcp_dir / name
            sha = entry.get("sha")
            size = entry.get("size")
            cached = cache.get(name, {})
            is_fresh = (
                not force
                and dest.exists()
                and sha is not None
                and cached.get("sha") == sha
            )
            if not is_fresh:
                _stream_download(http_client, entry["url"], dest)
                cache[name] = {"sha": sha, "size": size, "url": entry["url"]}
                _save_cache(cache_path, cache)
            downloaded[name] = dest
    finally:
        if owns_client:
            http_client.close()

    return downloaded
