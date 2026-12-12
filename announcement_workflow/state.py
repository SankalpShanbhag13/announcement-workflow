"""State store used for idempotency and for parking drafts awaiting approval.

A single JSON file keyed by event_id. Writes are atomic (temp file + rename).
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PENDING_APPROVAL = "PENDING_APPROVAL"
PUBLISHED = "PUBLISHED"
DECLINED = "DECLINED"
FAILED = "FAILED"


def content_hash(event: dict[str, Any]) -> str:
    """Hash of the business content only (not timestamps or test hints)."""
    canonical = json.dumps(event["payload"], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class StateStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def get(self, event_id: str) -> dict[str, Any] | None:
        return self._load().get(event_id)

    def put(self, event_id: str, **fields: Any) -> dict[str, Any]:
        data = self._load()
        rec = data.get(event_id, {})
        rec.update(fields)
        rec["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        data[event_id] = rec
        self._save(data)
        return rec

    def all(self) -> dict[str, Any]:
        return self._load()
