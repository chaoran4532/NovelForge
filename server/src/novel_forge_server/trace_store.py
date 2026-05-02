import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4


class TraceStore:
    def __init__(self, trace_dir: Path):
        self.trace_dir = trace_dir
        self.trace_dir.mkdir(parents=True, exist_ok=True)

    def save(self, payload: dict[str, Any], trace_id: str | None = None) -> str:
        trace_id = trace_id or str(uuid4())
        data = {
            "trace_id": trace_id,
            "created_at": datetime.now(UTC).isoformat(),
            **payload,
        }
        path = self._path_for(trace_id)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return trace_id

    def get(self, trace_id: str) -> dict[str, Any] | None:
        path = self._path_for(trace_id)
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _path_for(self, trace_id: str) -> Path:
        safe_id = "".join(ch for ch in trace_id if ch.isalnum() or ch in ("-", "_"))
        return self.trace_dir / f"{safe_id}.json"
