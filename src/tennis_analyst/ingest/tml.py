"""TennisMyLife (Tier 1) manifest lookup and cached CSV downloads (ATP & WTA)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx

TML_MANIFEST_URL = "https://stats.tennismylife.org/api/data-files"
TML_CACHE_FILENAME = ".manifest_cache.json"
VALID_TOURS = ("ATP", "WTA")

_ATP_YEAR_RE = re.compile(r"^(\d{4})\.csv$")
_WTA_YEAR_RE = re.compile(r"^(\d{4})_wta\.csv$")


def normalize_tours(tours: Sequence[str]) -> list[str]:
    """Validate and deduplicate tour names preserving order."""
    normalized: list[str] = []
    for raw in tours:
        tour = raw.strip().upper()
        if tour not in VALID_TOURS:
            raise ValueError(f"Unsupported tour {raw!r}. Expected one of {VALID_TOURS}.")
        if tour not in normalized:
            normalized.append(tour)
    if not normalized:
        raise ValueError("At least one tour ('ATP' or 'WTA') must be specified.")
    return normalized


def fetch_tml_manifest(client: httpx.Client) -> dict[str, dict[str, Any]]:
    """Fetch the TennisMyLife `/api/data-files` manifest keyed by filename."""
    resp = client.get(TML_MANIFEST_URL, follow_redirects=True)
    resp.raise_for_status()
    payload = resp.json()
    files = payload.get("files")
    if not isinstance(files, list):
        raise TypeError("Unexpected TennisMyLife manifest format: missing 'files' list")
    return {entry["name"]: entry for entry in files if isinstance(entry, dict) and "name" in entry}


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
                for chunk in resp.iter_bytes(chunk_size=1024 * 64):
                    fh.write(chunk)
        os.replace(tmp, dest)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise


def _select_tour_filenames(
    manifest: dict[str, dict[str, Any]],
    tour: str,
    years: Sequence[int] | None,
) -> list[str]:
    pattern = _WTA_YEAR_RE if tour == "WTA" else _ATP_YEAR_RE
    available: dict[int, str] = {}
    for name in manifest:
        match = pattern.match(name)
        if match:
            available[int(match.group(1))] = name

    if years is None:
        return [available[y] for y in sorted(available)]

    selected = [available[y] for y in sorted({int(yr) for yr in years}) if y in available]
    if not selected:
        raise FileNotFoundError(
            f"No {tour} files found in TennisMyLife manifest for years={list(years)}"
        )
    return selected


def download_tml_files(
    raw_dir: Path,
    years: Sequence[int] | None = None,
    *,
    tours: Sequence[str] = VALID_TOURS,
    include_ongoing: bool = True,
    force: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Path]:
    """Download TennisMyLife CSVs for `years` (None = all) and `tours`."""
    selected_tours = normalize_tours(tours)
    tml_dir = Path(raw_dir) / "tml"
    tml_dir.mkdir(parents=True, exist_ok=True)
    cache_path = tml_dir / TML_CACHE_FILENAME
    cache = _load_cache(cache_path)

    owns_client = client is None
    http_client = client or httpx.Client(timeout=httpx.Timeout(60.0, read=180.0))
    downloaded: dict[str, Path] = {}
    try:
        manifest = fetch_tml_manifest(http_client)
        wanted: list[str] = []
        optional: set[str] = {"ongoing_tourneys.csv", "wta_ongoing_tourneys.csv"}
        for tour in selected_tours:
            wanted.extend(_select_tour_filenames(manifest, tour, years))
            if tour == "ATP":
                wanted.append("ATP_Database.csv")
                if include_ongoing:
                    wanted.append("ongoing_tourneys.csv")
            elif include_ongoing:
                wanted.append("wta_ongoing_tourneys.csv")

        for name in wanted:
            entry = manifest.get(name)
            if entry is None:
                if name in optional:
                    continue
                raise FileNotFoundError(f"{name!r} not found in TennisMyLife manifest")

            dest = tml_dir / name
            mtime = entry.get("mtime")
            size = entry.get("size")
            cached = cache.get(name, {})
            is_fresh = (
                not force
                and dest.exists()
                and cached.get("mtime") == mtime
                and cached.get("size") == size
            )
            if not is_fresh:
                _stream_download(http_client, entry["url"], dest)
                cache[name] = {"mtime": mtime, "size": size, "url": entry["url"]}
                _save_cache(cache_path, cache)
            downloaded[name] = dest
    finally:
        if owns_client:
            http_client.close()

    return downloaded
