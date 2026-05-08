from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from .index_store import SQLiteIndexStore
from .schemas import (
    AgentFileAction,
    ProposalDecisionResponse,
    ProposalListRequest,
    ProposalListResponse,
    ProposalRecord,
    ProposalStatus,
    ProposalSuggestion,
)


ENTITY_TYPE_DIRS = {
    "character": "03_人物/角色卡",
    "person": "03_人物/角色卡",
    "place": "01_世界观",
    "location": "01_世界观",
    "item": "01_世界观",
    "organization": "01_世界观",
    "skill": "01_世界观",
    "concept": "01_世界观",
}


class ProposalStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path

    def ensure_schema(self) -> None:
        SQLiteIndexStore(self.db_path).ensure_schema()

    def create_from_suggestions(
        self,
        suggestions: list[ProposalSuggestion],
        *,
        source_request_id: str,
        source_trace_id: str,
        source_endpoint: str,
    ) -> list[ProposalRecord]:
        if not suggestions:
            return []
        self.ensure_schema()
        records: list[ProposalRecord] = []
        with self._connect() as conn:
            for suggestion in suggestions:
                accept_actions, warnings = self.accept_actions_for_suggestion(suggestion)
                now = utc_now()
                cursor = conn.execute(
                    """
                    INSERT INTO proposals(
                        proposal_type, status, target_path, summary, rationale,
                        risk_level, confidence, payload_json, evidence_refs_json,
                        accept_actions_json, source_request_id, source_trace_id,
                        source_endpoint, warnings_json, created_at, updated_at, decided_at
                    )
                    VALUES(?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                    """,
                    (
                        suggestion.proposal_type,
                        suggestion.target_path,
                        suggestion.summary,
                        suggestion.rationale,
                        suggestion.risk_level,
                        suggestion.confidence,
                        dumps_json(suggestion.payload),
                        dumps_json(suggestion.evidence_refs),
                        dumps_json([action.model_dump() for action in accept_actions]),
                        source_request_id,
                        source_trace_id,
                        source_endpoint,
                        dumps_json(warnings),
                        now,
                        now,
                    ),
                )
                proposal_id = int(cursor.lastrowid)
                records.append(self._row_to_record(self._get_row(conn, proposal_id)))
        return records

    def list(self, request: ProposalListRequest) -> ProposalListResponse:
        self.ensure_schema()
        clauses: list[str] = []
        params: list[object] = []
        if request.status != "all":
            clauses.append("status = ?")
            params.append(request.status)
        if request.proposal_type:
            clauses.append("proposal_type = ?")
            params.append(request.proposal_type)
        params.append(request.limit)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT *
                FROM proposals
                {where}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return ProposalListResponse(
            status="success",
            proposals=[self._row_to_record(row) for row in rows],
            warnings=[],
            trace_id=request.request_id,
        )

    def accept(self, *, proposal_id: int, request_id: str) -> ProposalDecisionResponse:
        return self._decide(proposal_id=proposal_id, request_id=request_id, next_status="accepted")

    def reject(self, *, proposal_id: int, request_id: str) -> ProposalDecisionResponse:
        return self._decide(proposal_id=proposal_id, request_id=request_id, next_status="rejected")

    def accept_actions_for_suggestion(
        self, suggestion: ProposalSuggestion
    ) -> tuple[list[AgentFileAction], list[str]]:
        payload = suggestion.payload if isinstance(suggestion.payload, dict) else {}
        explicit_action = payload.get("accept_action")
        if isinstance(explicit_action, dict):
            action = action_from_payload(explicit_action, suggestion)
            if action:
                return [action], []
            return [], ["accept_action was present but invalid; author must handle this proposal manually."]

        explicit_actions = payload.get("accept_actions")
        if isinstance(explicit_actions, list):
            actions = [
                action
                for item in explicit_actions
                if isinstance(item, dict)
                for action in [action_from_payload(item, suggestion)]
                if action is not None
            ]
            if actions:
                return actions, []
            return [], ["accept_actions were present but invalid; author must handle this proposal manually."]

        if suggestion.proposal_type == "new_entity":
            action = default_new_entity_action(suggestion)
            if action:
                return [action], []
            return [], ["new_entity proposal lacks canonical_name/name; no automatic accept action was generated."]

        return [], ["No safe automatic accept action; author must handle this proposal manually."]

    def _decide(
        self,
        *,
        proposal_id: int,
        request_id: str,
        next_status: ProposalStatus,
    ) -> ProposalDecisionResponse:
        self.ensure_schema()
        with self._connect() as conn:
            row = self._get_row(conn, proposal_id)
            if row is None:
                return ProposalDecisionResponse(
                    status="partial_success",
                    proposal=None,
                    warnings=[f"Proposal not found: {proposal_id}"],
                    trace_id=request_id,
                )
            current_status = str(row["status"])
            warnings: list[str] = []
            if current_status != "pending":
                warnings.append(f"Proposal is already {current_status}; status was not changed.")
                return ProposalDecisionResponse(
                    status="partial_success",
                    proposal=self._row_to_record(row),
                    warnings=warnings,
                    trace_id=request_id,
                )
            now = utc_now()
            conn.execute(
                """
                UPDATE proposals
                SET status = ?, updated_at = ?, decided_at = ?
                WHERE id = ?
                """,
                (next_status, now, now, proposal_id),
            )
            updated = self._get_row(conn, proposal_id)
        return ProposalDecisionResponse(
            status="success",
            proposal=self._row_to_record(updated),
            warnings=[],
            trace_id=request_id,
        )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _get_row(self, conn: sqlite3.Connection, proposal_id: int) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()

    def _row_to_record(self, row: sqlite3.Row | None) -> ProposalRecord:
        if row is None:
            raise ValueError("Cannot build proposal record from missing row.")
        return ProposalRecord(
            proposal_id=int(row["id"]),
            proposal_type=row["proposal_type"],
            status=row["status"],
            target_path=row["target_path"],
            summary=row["summary"],
            rationale=row["rationale"] or "",
            risk_level=row["risk_level"] or "medium",
            confidence=row["confidence"],
            evidence_refs=loads_list(row["evidence_refs_json"]),
            payload=loads_dict(row["payload_json"]),
            accept_actions=parse_actions_json(row["accept_actions_json"]),
            source_request_id=row["source_request_id"],
            source_trace_id=row["source_trace_id"],
            source_endpoint=row["source_endpoint"],
            warnings=loads_list(row["warnings_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            decided_at=row["decided_at"],
        )


def action_from_payload(raw_action: dict[str, Any], suggestion: ProposalSuggestion) -> AgentFileAction | None:
    normalized = {
        **raw_action,
        "action_id": str(raw_action.get("action_id") or uuid4()),
        "summary": str(raw_action.get("summary") or suggestion.summary or "接纳 proposal"),
        "risk": raw_action.get("risk") if raw_action.get("risk") in {"low", "medium", "high"} else suggestion.risk_level,
    }
    try:
        return AgentFileAction.model_validate(normalized)
    except ValidationError:
        return None


def default_new_entity_action(suggestion: ProposalSuggestion) -> AgentFileAction | None:
    payload = suggestion.payload if isinstance(suggestion.payload, dict) else {}
    name = str(payload.get("canonical_name") or payload.get("name") or "").strip()
    if not name:
        return None
    entity_type = str(payload.get("entity_type") or "concept").strip() or "concept"
    directory = ENTITY_TYPE_DIRS.get(entity_type, "01_世界观")
    target_path = suggestion.target_path or f"{directory}/{safe_path_part(name)}.md"
    content = str(payload.get("content") or "").strip()
    if not content:
        description = str(payload.get("description") or suggestion.rationale or suggestion.summary).strip()
        content = "\n".join(
            [
                "---",
                f'nf_type: "{frontmatter_nf_type(entity_type)}"',
                'status: "draft"',
                "---",
                "",
                f"# {name}",
                "",
                description or "- 待补充。",
                "",
            ]
        )
    return AgentFileAction(
        action_id=str(uuid4()),
        type="create_file",
        target_path=target_path,
        summary=f"创建新实体：{name}",
        risk=suggestion.risk_level,
        content=content,
    )


def frontmatter_nf_type(entity_type: str) -> str:
    if entity_type in {"person"}:
        return "character"
    if entity_type in {"location"}:
        return "place"
    if entity_type in ENTITY_TYPE_DIRS:
        return entity_type
    return "concept"


def safe_path_part(value: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|#[\]^]', " ", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(".")
    return cleaned[:80] or "未命名实体"


def parse_actions_json(value: str | None) -> list[AgentFileAction]:
    raw_items = loads_json(value, [])
    if not isinstance(raw_items, list):
        return []
    actions: list[AgentFileAction] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            continue
        try:
            actions.append(AgentFileAction.model_validate(raw_item))
        except ValidationError:
            continue
    return actions


def dumps_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def loads_json(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def loads_list(value: str | None) -> list[str]:
    raw = loads_json(value, [])
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if item is not None]


def loads_dict(value: str | None) -> dict:
    raw = loads_json(value, {})
    return raw if isinstance(raw, dict) else {}


def utc_now() -> str:
    return datetime.now(UTC).isoformat()
