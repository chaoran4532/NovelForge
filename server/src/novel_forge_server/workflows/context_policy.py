from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from novel_forge_server.retrieval import HybridRetriever
from novel_forge_server.schemas import RetrieveContextRequest, RetrieveContextResponse

from .evidence_pack import EvidencePack, build_evidence_pack


ContextTaskType = Literal[
    "general_agent_chat",
    "continue_current_file",
    "planning_expand",
    "planning_reconcile",
    "consistency_check",
    "multi_chapter_write",
]


@dataclass
class ContextPolicyRequest:
    request_id: str
    task_type: ContextTaskType
    query: str
    current_file: str | None = None
    selection: str = ""
    nearby_text: str = ""
    project_name: str | None = None
    volume_no: int | None = None
    chapter_no: int | None = None
    scene_no: int | None = None
    beat_no: int | None = None
    target_scope: dict[str, Any] = field(default_factory=dict)
    max_context_chars: int = 12000
    include_debug: bool = True


@dataclass
class ContextPolicyResult:
    request: ContextPolicyRequest
    retrieval_request: RetrieveContextRequest
    retrieval_context: RetrieveContextResponse
    evidence_pack: EvidencePack
    chapter_summaries: list[dict[str, Any]] = field(default_factory=list)
    kg_signals: list[dict[str, Any]] = field(default_factory=list)

    def to_trace(self) -> dict[str, Any]:
        return {
            "request": asdict(self.request),
            "retrieval_request": self.retrieval_request.model_dump(),
            "retrieval_context": self.retrieval_context.model_dump(),
            "evidence_pack": self.evidence_pack.to_trace(),
            "chapter_summaries": self.chapter_summaries,
            "kg_signals": self.kg_signals,
        }


async def run_context_policy(
    *,
    request: Any,
    retriever: HybridRetriever,
    task_type: ContextTaskType,
    query: str,
    target_scope: dict[str, Any] | None = None,
    chapter: dict[str, Any] | None = None,
    previous_summary: str = "",
    request_id_suffix: str = "context",
    max_context_chars: int = 12000,
    limit: int = 12,
) -> ContextPolicyResult:
    policy_request = build_context_policy_request(
        request=request,
        task_type=task_type,
        query=query,
        target_scope=target_scope or {},
        request_id_suffix=request_id_suffix,
        max_context_chars=max_context_chars,
    )
    retrieval_request = RetrieveContextRequest(
        request_id=policy_request.request_id,
        query=policy_request.query,
        current_file=policy_request.current_file,
        selection=policy_request.selection,
        nearby_text=policy_request.nearby_text,
        limit=limit,
        max_context_chars=policy_request.max_context_chars,
        include_debug=policy_request.include_debug,
        project_name=policy_request.project_name,
        volume_no=policy_request.volume_no,
        chapter_no=policy_request.chapter_no,
        scene_no=policy_request.scene_no,
        beat_no=policy_request.beat_no,
    )
    retrieval_context = await retriever.retrieve(retrieval_request)
    chapter_summaries = _retrieve_chapter_summaries(retriever, policy_request)
    kg_signals = _retrieve_kg_signals(retriever, policy_request)
    evidence_pack = build_evidence_pack(
        request=request,
        chapter=chapter or {},
        retrieval_context=retrieval_context,
        previous_summary=previous_summary,
        task_type=task_type,
        target_scope=policy_request.target_scope,
        chapter_summaries=chapter_summaries,
        kg_signals=kg_signals,
        max_chars=policy_request.max_context_chars,
    )
    return ContextPolicyResult(
        request=policy_request,
        retrieval_request=retrieval_request,
        retrieval_context=retrieval_context,
        evidence_pack=evidence_pack,
        chapter_summaries=[asdict(item) for item in chapter_summaries],
        kg_signals=kg_signals,
    )


def build_context_policy_request(
    *,
    request: Any,
    task_type: ContextTaskType,
    query: str,
    target_scope: dict[str, Any],
    request_id_suffix: str,
    max_context_chars: int,
) -> ContextPolicyRequest:
    current_file = getattr(request, "current_file", None)
    active_text = str(getattr(request, "active_file_content", None) or getattr(request, "current_file_content", "") or "")
    scope = {
        "current_file": current_file,
        **infer_scope_from_text(f"{current_file or ''}\n{active_text}"),
        **target_scope,
    }
    project_name = str(scope.get("project_name") or "") or None
    return ContextPolicyRequest(
        request_id=f"{getattr(request, 'request_id')}-{request_id_suffix}",
        task_type=task_type,
        query=query,
        current_file=current_file,
        selection=str(getattr(request, "selection", "") or ""),
        nearby_text=str(getattr(request, "nearby_text", "") or ""),
        project_name=project_name,
        volume_no=_int_or_none(scope.get("volume_no")),
        chapter_no=_int_or_none(scope.get("chapter_no")),
        scene_no=_int_or_none(scope.get("scene_no")),
        beat_no=_int_or_none(scope.get("beat_no")),
        target_scope=scope,
        max_context_chars=max_context_chars,
        include_debug=True,
    )


def infer_scope_from_text(text: str) -> dict[str, Any]:
    scope: dict[str, Any] = {}
    project = frontmatter_value(text, "project")
    if project:
        scope["project_name"] = project
    for key, label in (
        ("volume_no", "卷"),
        ("chapter_no", "章"),
        ("scene_no", "场景"),
        ("beat_no", "beat"),
    ):
        value = frontmatter_value(text, key.replace("_no", "")) or frontmatter_value(text, key)
        if value is None:
            value = first_number_for_label(text, label)
        number = _int_or_none(value)
        if number is not None:
            scope[key] = number
    return scope


def frontmatter_value(content: str, key: str) -> str | None:
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if not line.startswith(f"{key}:"):
            continue
        value = line.split(":", 1)[1].strip().strip("\"'")
        return value or None
    return None


def first_number_for_label(text: str, label: str) -> int | None:
    if label == "beat":
        match = re.search(r"beat\s*(\d+)", text, flags=re.IGNORECASE)
    else:
        match = re.search(rf"第\s*(\d+)\s*{label}", text)
    return int(match.group(1)) if match else None


def _retrieve_chapter_summaries(retriever: HybridRetriever, request: ContextPolicyRequest) -> list[Any]:
    store = getattr(retriever, "store", None)
    if store is None or not hasattr(store, "retrieve_chapter_summaries"):
        return []
    return store.retrieve_chapter_summaries(
        query=request.query,
        current_file=request.current_file,
        project_name=request.project_name,
        volume_no=request.volume_no,
        chapter_no=request.chapter_no,
        limit=12,
    )


def _retrieve_kg_signals(retriever: HybridRetriever, request: ContextPolicyRequest) -> list[dict[str, Any]]:
    store = getattr(retriever, "store", None)
    if store is None or not hasattr(store, "retrieve_kg_signals"):
        return []
    return store.retrieve_kg_signals(
        query=request.query,
        current_file=request.current_file,
        limit=12,
    )


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        if match:
            return int(match.group(0))
    return None
