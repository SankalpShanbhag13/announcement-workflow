"""Structured JSON-lines logger with automatic redaction."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .redact import redact


class StructuredLogger:
    """Appends one JSON object per line to `path`.

    Every record carries run_id, event_id, node (workflow step), level and
    message. All data is redacted before it is written.
    """

    def __init__(self, path: Path, run_id: str, echo: bool = False):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.echo = echo

    def log(self, event_id: str | None, node: str, level: str, message: str, **data: Any) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            "event_id": event_id,
            "node": node,
            "level": level,
            "message": message,
            "data": data,
        }
        line = json.dumps(redact(record), ensure_ascii=False, default=str)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        if self.echo:
            print(f"  [{level:<5}] {node:<10} {redact(message)}", file=sys.stderr)
