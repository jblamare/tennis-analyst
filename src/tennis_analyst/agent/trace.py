"""JSONL trace logger for debugging and evaluating agent runs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4


class TraceLogger:
    """Append-only JSONL logger writing one event record per line."""

    def __init__(self, traces_dir: Path, run_id: str | None = None) -> None:
        self.traces_dir = Path(traces_dir)
        self.run_id = run_id or f"{datetime.now(UTC):%Y%m%d_%H%M%S}_{uuid4().hex[:8]}"
        self.path = self.traces_dir / f"{self.run_id}.jsonl"

    def log(self, event: str, **data: Any) -> None:
        """Append a single structured event to the trace JSONL file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts_utc": datetime.now(UTC).isoformat(),
            "run_id": self.run_id,
            "event": event,
            "data": data,
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
            fh.flush()
