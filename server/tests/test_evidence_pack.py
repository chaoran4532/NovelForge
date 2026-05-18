from types import SimpleNamespace

from novel_forge_server.schemas import (
    PlanningContextAsset,
    RetrieveContextHit,
    RetrieveContextResponse,
)
from novel_forge_server.workflows.evidence_pack import build_evidence_pack


def test_evidence_pack_strength_budget_and_trace_schema():
    request = SimpleNamespace(
        current_file="05_正文/第01卷/第001章.md",
        active_file_content="# 第001章\n\n沈照握住玄铁令。",
        selection="",
        nearby_text="秘火照出旧伤。",
    )
    retrieval_context = RetrieveContextResponse(
        status="success",
        packed_context="legacy packed context",
        planning_assets=[
            PlanningContextAsset(
                id=1,
                file_id=1,
                file_path="04_章节规划/第001章.md",
                asset_type="chapter_goal",
                title="第001章",
                status="draft",
                summary="沈照得到玄铁令。",
            )
        ],
        hits=[
            RetrieveContextHit(
                file_path="05_正文/第01卷/第001章.md",
                chunk_id=10,
                score=0.9,
                sources=["fts"],
                reasons=["keyword"],
                matched_entities=["沈照"],
                snippet="沈照握住玄铁令。",
                metadata={"source_type": "author_text"},
            )
        ],
        trace_id="trace-1",
    )
    summary = SimpleNamespace(
        id=3,
        file_path="05_正文/第01卷/第000章.md",
        title="第000章",
        chapter_no=0,
        volume_no=1,
        summary="前章沈照进入黑塔。",
    )

    pack = build_evidence_pack(
        request=request,
        retrieval_context=retrieval_context,
        task_type="continue_current_file",
        target_scope={"chapter_no": 1},
        chapter_summaries=[summary],
        kg_signals=[{"kind": "entity", "name": "沈照", "entity_type": "character", "reason": "query_entity_match"}],
        max_chars=4000,
    )
    trace = pack.to_trace()

    assert trace["task_type"] == "continue_current_file"
    assert trace["target_scope"]["chapter_no"] == 1
    assert trace["budget_report"]["kept"] >= 4
    assert any(item["evidence_strength"] == "hard" for item in trace["items"])
    assert any(item["evidence_strength"] == "soft" for item in trace["items"])
    assert any(item["evidence_strength"] == "hint" for item in trace["items"])
    assert "EvidencePack" in pack.to_prompt_text()
    assert "strength=hard" in pack.to_prompt_text()
