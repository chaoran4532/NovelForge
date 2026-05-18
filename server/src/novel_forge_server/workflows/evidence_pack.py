from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from novel_forge_server.schemas import RetrieveContextResponse


EvidenceStrength = Literal["hard", "soft", "hint"]
EvidenceSectionName = Literal["planning", "continuity", "style", "current_draft", "summaries", "kg"]

SECTION_SUMMARIES = {
    "planning": "章节目标、场景列表、scene beat、卷纲、世界观和其他规划资产。",
    "continuity": "正文原文、检索命中和连续性线索。",
    "style": "近期正文、可复用语气和文风线索。",
    "current_draft": "当前打开文件、选区、光标附近正文和用户输入。",
    "summaries": "章节 frontmatter summary 和派生摘要，只作为压缩记忆。",
    "kg": "现有确定性图谱信号：实体、mention、wikilink 和规划边。",
}

SECTION_BUDGET_RATIOS = {
    "current_draft": 0.22,
    "planning": 0.26,
    "continuity": 0.22,
    "summaries": 0.12,
    "kg": 0.08,
    "style": 0.10,
}

STRENGTH_RANK = {"hard": 0, "soft": 1, "hint": 2}


@dataclass
class EvidenceItem:
    ref_id: str
    section: str
    source_path: str | None = None
    excerpt: str = ""
    reason: str = ""
    evidence_strength: EvidenceStrength = "hint"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class EvidenceSection:
    summary: str = ""
    items: list[EvidenceItem] = field(default_factory=list)


@dataclass
class EvidenceGap:
    category: str
    message: str


@dataclass
class EvidenceBudgetReport:
    max_chars: int
    used_chars: int = 0
    section_usage: dict[str, int] = field(default_factory=dict)
    section_limits: dict[str, int] = field(default_factory=dict)
    kept: int = 0
    dropped: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass
class EvidencePack:
    packed_context: str
    sections: dict[str, EvidenceSection]
    task_type: str = "unknown"
    target_scope: dict[str, Any] = field(default_factory=dict)
    items: list[EvidenceItem] = field(default_factory=list)
    gaps: list[EvidenceGap] = field(default_factory=list)
    budget_report: EvidenceBudgetReport = field(default_factory=lambda: EvidenceBudgetReport(max_chars=12000))

    def to_prompt_text(self) -> str:
        gap_text = "\n".join(f"- {gap.category}: {gap.message}" for gap in self.gaps) or "(无)"
        section_text: list[str] = []
        for name, section in self.sections.items():
            items = "\n".join(
                "- "
                f"[{item.ref_id}] strength={item.evidence_strength}; "
                f"source={item.source_path or '(unknown)'}; "
                f"reason={item.reason or '(none)'}; "
                f"excerpt={item.excerpt or '(empty)'}"
                for item in section.items
            ) or "(无)"
            section_text.append(f"## {name}\n{section.summary or SECTION_SUMMARIES.get(name, '(无摘要)')}\n{items}")
        return (
            f"# EvidencePack\n"
            f"- task_type: {self.task_type}\n"
            f"- target_scope: {self.target_scope or {}}\n"
            f"- evidence rule: hard 可作为事实依据；soft 需谨慎核对；hint 只作召回线索。\n\n"
            f"## gaps\n{gap_text}\n\n"
            + "\n\n".join(section_text)
        )

    def to_trace(self) -> dict[str, Any]:
        return {
            "task_type": self.task_type,
            "target_scope": self.target_scope,
            "packed_context": self.packed_context,
            "sections": {
                name: {
                    "summary": section.summary,
                    "items": [asdict(item) for item in section.items],
                }
                for name, section in self.sections.items()
            },
            "items": [asdict(item) for item in self.items],
            "gaps": [asdict(gap) for gap in self.gaps],
            "budget_report": asdict(self.budget_report),
        }


def build_evidence_pack(
    *,
    request: Any,
    chapter: dict[str, Any] | None = None,
    retrieval_context: RetrieveContextResponse | None,
    previous_summary: str = "",
    task_type: str = "multi_chapter_write",
    target_scope: dict[str, Any] | None = None,
    chapter_summaries: list[Any] | None = None,
    kg_signals: list[dict[str, Any]] | None = None,
    max_chars: int = 12000,
) -> EvidencePack:
    chapter = chapter or {}
    sections = {
        name: EvidenceSection(summary=summary)
        for name, summary in SECTION_SUMMARIES.items()
    }
    gaps: list[EvidenceGap] = []
    candidates: list[EvidenceItem] = []

    if retrieval_context:
        for index, asset in enumerate(retrieval_context.planning_assets[:24]):
            candidates.append(
                EvidenceItem(
                    ref_id=f"planning:{index}:{asset.asset_type}",
                    section="planning",
                    source_path=asset.file_path,
                    excerpt=_trim(asset.summary or asset.title or "", 700),
                    reason=asset.asset_type,
                    evidence_strength="hard",
                    metadata={
                        "asset_id": asset.id,
                        "asset_type": asset.asset_type,
                        "depth": asset.depth,
                        "direction": asset.direction,
                    },
                )
            )
        for index, hit in enumerate(retrieval_context.hits[:32]):
            sources = set(hit.sources or [])
            section_name = "planning" if "planning" in sources or "planning_asset" in sources else "continuity"
            source_type = str((hit.metadata or {}).get("source_type") or "")
            strength: EvidenceStrength = "hard" if source_type == "author_text" else "hint"
            if section_name == "planning":
                strength = "hard"
            candidates.append(
                EvidenceItem(
                    ref_id=f"hit:{index}:{hit.chunk_id or 'unknown'}",
                    section=section_name,
                    source_path=hit.file_path,
                    excerpt=_trim(hit.snippet, 700),
                    reason=", ".join(hit.reasons or hit.sources or []),
                    evidence_strength=strength,
                    metadata={
                        "chunk_id": hit.chunk_id,
                        "score": hit.score,
                        "sources": hit.sources,
                        "matched_entities": hit.matched_entities,
                        **(hit.metadata or {}),
                    },
                )
            )
    else:
        gaps.append(EvidenceGap(category="retrieval", message="未获得检索上下文。"))

    for index, summary in enumerate(chapter_summaries or []):
        candidates.append(
            EvidenceItem(
                ref_id=f"summary:{index}:{getattr(summary, 'id', index)}",
                section="summaries",
                source_path=getattr(summary, "file_path", None),
                excerpt=_trim(getattr(summary, "summary", ""), 500),
                reason="chapter_frontmatter_summary",
                evidence_strength="soft",
                metadata={
                    "title": getattr(summary, "title", ""),
                    "chapter_no": getattr(summary, "chapter_no", None),
                    "volume_no": getattr(summary, "volume_no", None),
                },
            )
        )

    for index, signal in enumerate(kg_signals or []):
        excerpt = _kg_signal_excerpt(signal)
        candidates.append(
            EvidenceItem(
                ref_id=f"kg:{index}:{signal.get('kind') or 'signal'}",
                section="kg",
                source_path=None,
                excerpt=_trim(excerpt, 380),
                reason=str(signal.get("reason") or signal.get("kind") or "kg_signal"),
                evidence_strength="hint",
                metadata=dict(signal),
            )
        )

    current_file = _request_attr(request, "current_file")
    candidates.extend(
        [
            EvidenceItem(
                ref_id="current:file",
                section="current_draft",
                source_path=current_file,
                excerpt=_trim(_request_content(request), 900),
                reason="active_file_excerpt",
                evidence_strength="hard",
            ),
            EvidenceItem(
                ref_id="current:selection",
                section="current_draft",
                source_path=current_file,
                excerpt=_trim(_request_attr(request, "selection"), 700),
                reason="selection",
                evidence_strength="hard",
            ),
            EvidenceItem(
                ref_id="current:nearby_text",
                section="current_draft",
                source_path=current_file,
                excerpt=_trim(_request_attr(request, "nearby_text"), 700),
                reason="nearby_text",
                evidence_strength="hard",
            ),
            EvidenceItem(
                ref_id="previous:summary",
                section="summaries",
                source_path=None,
                excerpt=_trim(previous_summary, 400),
                reason="previous_chapter_summary",
                evidence_strength="soft",
            ),
        ]
    )

    if not any(item.section == "planning" for item in candidates):
        target = chapter.get("chapter_label") or (target_scope or {}).get("current_file") or "目标范围"
        gaps.append(EvidenceGap(category="planning", message=f"未检索到 {target} 的明确规划资产。"))
    if task_type in {"multi_chapter_write", "continue_current_file"} and not previous_summary:
        gaps.append(EvidenceGap(category="continuity", message="未提供上一章摘要。"))

    kept, budget_report = apply_budget(candidates, max_chars=max_chars)
    for item in kept:
        sections.setdefault(item.section, EvidenceSection(summary=SECTION_SUMMARIES.get(item.section, ""))).items.append(item)

    packed = retrieval_context.packed_context if retrieval_context and retrieval_context.packed_context else ""
    return EvidencePack(
        task_type=task_type,
        target_scope=target_scope or {},
        packed_context=packed,
        sections=sections,
        items=kept,
        gaps=gaps,
        budget_report=budget_report,
    )


def apply_budget(items: list[EvidenceItem], *, max_chars: int) -> tuple[list[EvidenceItem], EvidenceBudgetReport]:
    section_limits = {
        section: max(600, int(max_chars * ratio))
        for section, ratio in SECTION_BUDGET_RATIOS.items()
    }
    section_usage = {section: 0 for section in section_limits}
    seen: set[tuple[str | None, str]] = set()
    kept: list[EvidenceItem] = []
    dropped = 0
    sorted_items = sorted(
        [item for item in items if item.excerpt.strip()],
        key=lambda item: (STRENGTH_RANK.get(item.evidence_strength, 9), _section_rank(item.section), item.ref_id),
    )
    for item in sorted_items:
        key = (item.source_path, item.excerpt)
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        cost = len(item.excerpt) + len(item.ref_id) + len(item.reason) + 32
        section_limit = section_limits.setdefault(item.section, max(600, int(max_chars * 0.08)))
        current_section = section_usage.setdefault(item.section, 0)
        total_used = sum(section_usage.values())
        if current_section + cost > section_limit or total_used + cost > max_chars:
            dropped += 1
            continue
        kept.append(item)
        section_usage[item.section] = current_section + cost
    report = EvidenceBudgetReport(
        max_chars=max_chars,
        used_chars=sum(section_usage.values()),
        section_usage={key: value for key, value in section_usage.items() if value},
        section_limits=section_limits,
        kept=len(kept),
        dropped=dropped,
        warnings=[f"Dropped {dropped} evidence items due to dedupe or budget limits."] if dropped else [],
    )
    return kept, report


def _section_rank(section: str) -> int:
    order = ["current_draft", "planning", "continuity", "summaries", "kg", "style"]
    return order.index(section) if section in order else len(order)


def _request_attr(request: Any, key: str) -> str:
    value = getattr(request, key, "") or ""
    return str(value)


def _request_content(request: Any) -> str:
    for key in ("active_file_content", "current_file_content"):
        value = getattr(request, key, None)
        if value:
            return str(value)
    return _request_attr(request, "nearby_text")


def _kg_signal_excerpt(signal: dict[str, Any]) -> str:
    if signal.get("kind") == "entity":
        return f"实体 {signal.get('name')} type={signal.get('entity_type')} mentions={signal.get('mention_count')}"
    if signal.get("kind") == "planning_edge":
        return f"规划边 {signal.get('source_title') or '?'} -[{signal.get('relation_type')}]-> {signal.get('target_title') or '?'}"
    return " ".join(f"{key}={value}" for key, value in signal.items() if value is not None)


def _trim(text: Any, limit: int) -> str:
    compact = " ".join(str(text or "").split())
    return compact[:limit]
