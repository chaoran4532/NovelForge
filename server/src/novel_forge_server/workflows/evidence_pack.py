from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from novel_forge_server.schemas import AgentChatRequest, RetrieveContextResponse


EvidenceSectionName = Literal["planning", "continuity", "style", "current_draft"]


@dataclass
class EvidenceItem:
    ref_id: str
    source_path: str | None = None
    excerpt: str = ""
    reason: str = ""


@dataclass
class EvidenceSection:
    summary: str = ""
    items: list[EvidenceItem] = field(default_factory=list)


@dataclass
class EvidenceGap:
    category: str
    message: str


@dataclass
class EvidencePack:
    packed_context: str
    sections: dict[str, EvidenceSection]
    gaps: list[EvidenceGap] = field(default_factory=list)

    def to_prompt_text(self) -> str:
        gap_text = "\n".join(f"- {gap.category}: {gap.message}" for gap in self.gaps) or "(无)"
        section_text: list[str] = []
        for name, section in self.sections.items():
            items = "\n".join(
                f"- [{item.ref_id}] {item.source_path or '(unknown)'} {item.reason}: {item.excerpt}"
                for item in section.items
            ) or "(无)"
            section_text.append(f"## {name}\n{section.summary or '(无摘要)'}\n{items}")
        return f"{self.packed_context or '(无检索上下文)'}\n\n证据缺口：\n{gap_text}\n\n" + "\n\n".join(section_text)

    def to_trace(self) -> dict[str, Any]:
        return {
            "packed_context": self.packed_context,
            "sections": {
                name: {
                    "summary": section.summary,
                    "items": [asdict(item) for item in section.items],
                }
                for name, section in self.sections.items()
            },
            "gaps": [asdict(gap) for gap in self.gaps],
        }


def build_evidence_pack(
    *,
    request: AgentChatRequest,
    chapter: dict[str, Any],
    retrieval_context: RetrieveContextResponse | None,
    previous_summary: str,
) -> EvidencePack:
    sections = {
        "planning": EvidenceSection(summary="检索到的规划资产、章节目标、场景列表和 scene beat。"),
        "continuity": EvidenceSection(summary="检索到的正文、实体、事实、关系和连续性线索。"),
        "style": EvidenceSection(summary="当前作品近期文本和可复用文风线索。"),
        "current_draft": EvidenceSection(summary="当前打开文件、光标附近文本和前序章节摘要。"),
    }
    gaps: list[EvidenceGap] = []

    if retrieval_context:
        for index, asset in enumerate(retrieval_context.planning_assets[:16]):
            ref_id = f"planning:{index}:{asset.asset_type}"
            excerpt = _trim(asset.summary or asset.title or "", 420)
            sections["planning"].items.append(
                EvidenceItem(
                    ref_id=ref_id,
                    source_path=asset.file_path,
                    excerpt=excerpt,
                    reason=asset.asset_type,
                )
            )
        for index, hit in enumerate(retrieval_context.hits[:16]):
            sources = set(hit.sources or [])
            section_name = "planning" if "planning_asset" in sources else "continuity"
            sections[section_name].items.append(
                EvidenceItem(
                    ref_id=f"hit:{index}:{hit.chunk_id or 'unknown'}",
                    source_path=hit.file_path,
                    excerpt=_trim(hit.snippet, 420),
                    reason=", ".join(hit.reasons or hit.sources or []),
                )
            )
    else:
        gaps.append(EvidenceGap(category="retrieval", message="未获得检索上下文。"))

    sections["current_draft"].items.extend(
        [
            EvidenceItem(
                ref_id="current:file",
                source_path=request.current_file,
                excerpt=_trim(request.active_file_content or "", 600),
                reason="active_file_excerpt",
            ),
            EvidenceItem(
                ref_id="current:nearby_text",
                source_path=request.current_file,
                excerpt=_trim(request.nearby_text or "", 500),
                reason="nearby_text",
            ),
            EvidenceItem(
                ref_id="previous:summary",
                source_path=None,
                excerpt=_trim(previous_summary, 300),
                reason="previous_chapter_summary",
            ),
        ]
    )

    if not sections["planning"].items:
        gaps.append(EvidenceGap(category="planning", message=f"未检索到 {chapter.get('chapter_label') or '目标章节'} 的明确规划资产。"))
    if not previous_summary:
        gaps.append(EvidenceGap(category="continuity", message="未提供上一章生成摘要。"))

    packed = retrieval_context.packed_context if retrieval_context and retrieval_context.packed_context else ""
    return EvidencePack(packed_context=packed, sections=sections, gaps=gaps)


def _trim(text: str, limit: int) -> str:
    compact = " ".join(str(text or "").split())
    return compact[:limit]
