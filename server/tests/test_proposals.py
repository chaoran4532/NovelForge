import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from novel_forge_server.config import Settings, get_settings
from novel_forge_server.main import app
from novel_forge_server.proposals import ProposalStore
from novel_forge_server.providers.base import ProviderResult
from novel_forge_server.schemas import ProposalSuggestion


CHAPTER_GOAL = "04_章节规划/第01卷/第001章.md"
SCENE_LIST = "04_章节规划/第01卷/第001章_场景.md"
DRAFT = "05_正文/第01卷/第001章.md"


class FakeProposalProvider:
    text = "{}"

    def __init__(self, *, api_key: str | None, base_url: str | None = None):
        self.api_key = api_key
        self.base_url = base_url

    async def generate(self, messages, *, model, max_output_tokens, temperature=None):
        return ProviderResult(
            text=self.__class__.text,
            model=model,
            token_usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        )


def override_settings(tmp_path):
    def _override() -> Settings:
        return Settings(
            openai_api_key="fake-proposal-key",
            trace_dir=tmp_path / "traces",
            index_db_path=tmp_path / "index.sqlite",
            vector_index_enabled=False,
            api_key=None,
        )

    return _override


def test_proposal_schema_initializes_idempotently(tmp_path):
    store = ProposalStore(tmp_path / "index.sqlite")
    store.ensure_schema()
    store.ensure_schema()

    with sqlite3.connect(tmp_path / "index.sqlite") as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'proposals'"
        ).fetchone()[0]

    assert count == 1


def test_create_from_suggestions_generates_accept_actions(tmp_path):
    store = ProposalStore(tmp_path / "index.sqlite")
    records = store.create_from_suggestions(
        [
            ProposalSuggestion(
                proposal_type="planning_deviation",
                target_path="04_章节规划/第01卷/第001章.md",
                summary="规划偏离",
                rationale="正文新增线索。",
                risk_level="medium",
                evidence_refs=["05_正文/第01卷/第001章.md"],
            ),
            ProposalSuggestion(
                proposal_type="new_entity",
                summary="新增功法",
                rationale="正文出现焚天九转。",
                risk_level="medium",
                confidence=0.74,
                payload={
                    "canonical_name": "焚天九转",
                    "entity_type": "skill",
                    "description": "本次续写中新出现的功法。",
                },
            ),
        ],
        source_request_id="proposal-store-test",
        source_trace_id="proposal-store-test",
        source_endpoint="/agent/chat",
    )

    assert len(records) == 2
    assert records[0].accept_actions == []
    assert records[0].warnings
    assert records[1].proposal_type == "new_entity"
    assert records[1].accept_actions[0].type == "create_file"
    assert records[1].accept_actions[0].target_path == "01_世界观/焚天九转.md"


def test_proposals_list_accept_reject_endpoints(tmp_path):
    store = ProposalStore(tmp_path / "index.sqlite")
    record = store.create_from_suggestions(
        [
            ProposalSuggestion(
                proposal_type="new_entity",
                summary="新增人物",
                payload={"canonical_name": "许临", "entity_type": "character"},
            )
        ],
        source_request_id="proposal-api-source",
        source_trace_id="proposal-api-source",
        source_endpoint="/agent/chat",
    )[0]

    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        listed = client.post(
            "/proposals/list",
            json={"request_id": "proposal-list", "status": "pending", "limit": 100},
        ).json()
        assert listed["status"] == "success"
        assert listed["proposals"][0]["proposal_id"] == record.proposal_id

        accepted = client.post(
            "/proposals/accept",
            json={"request_id": "proposal-accept", "proposal_id": record.proposal_id},
        ).json()
        assert accepted["status"] == "success"
        assert accepted["proposal"]["status"] == "accepted"

        duplicate = client.post(
            "/proposals/reject",
            json={"request_id": "proposal-duplicate", "proposal_id": record.proposal_id},
        ).json()
        assert duplicate["status"] == "partial_success"
        assert duplicate["proposal"]["status"] == "accepted"
    finally:
        app.dependency_overrides.clear()


def test_planning_reconcile_persists_proposal_suggestion(tmp_path, monkeypatch):
    import novel_forge_server.main as main_module

    FakeProposalProvider.text = json.dumps(
        {
            "assistant_message": "建议作为 proposal 处理。",
            "actions": [],
            "proposal_suggestions": [
                {
                    "proposal_type": "planning_deviation",
                    "target_path": "04_章节规划/第01卷/第001章.md",
                    "summary": "正文新增墙上名字线索",
                    "rationale": "规划没有覆盖墙上被抹去的名字。",
                    "risk_level": "medium",
                    "evidence_refs": ["05_正文/第01卷/第001章.md"],
                    "payload": {},
                }
            ],
            "warnings": [],
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(main_module, "OpenAIProvider", FakeProposalProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_proposal_planning_files(client)
        payload = client.post("/planning/reconcile", json=proposal_reconcile_request()).json()

        assert payload["proposal_suggestions"][0]["proposal_id"] is not None
        listed = client.post(
            "/proposals/list",
            json={"request_id": "proposal-list-after-planning", "status": "pending", "limit": 100},
        ).json()
        assert listed["proposals"][0]["summary"] == "正文新增墙上名字线索"
        trace = json.loads((tmp_path / "traces" / "reconcile-1.json").read_text(encoding="utf-8"))
        assert trace["persisted_proposals"][0]["proposal_id"] == payload["proposal_suggestions"][0]["proposal_id"]
    finally:
        app.dependency_overrides.clear()


def sync_proposal_planning_files(client: TestClient) -> None:
    response = client.post(
        "/sync/apply",
        json={
            "request_id": "proposal-planning-sync",
            "files": [
                {
                    "path": CHAPTER_GOAL,
                    "content": '---\nnf_type: "chapter_goal"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n\n目标：让 [[沈照]] 得到玄铁令。\n',
                    "content_hash": "hash-chapter",
                },
                {
                    "path": SCENE_LIST,
                    "content": '---\nnf_type: "scene_list"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 场景列表\n\n场景01：沈照拾起玄铁令。\n',
                    "content_hash": "hash-scenes",
                },
                {
                    "path": DRAFT,
                    "content": proposal_draft_content(),
                    "content_hash": "hash-draft",
                },
            ],
        },
    )
    assert response.status_code == 200


def proposal_draft_content() -> str:
    return '---\nnf_type: "draft_chunk"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\nscene: "01"\nbeat: "01"\n---\n\n# 第001章\n\n沈照拾起玄铁令，秘火照出墙上被抹去的名字。\n'


def proposal_reconcile_request() -> dict:
    content = proposal_draft_content()
    return {
        "request_id": "reconcile-1",
        "current_file": DRAFT,
        "current_file_content": content,
        "current_file_hash": "hash-draft",
        "selection": "",
        "nearby_text": content[-800:],
        "user_prompt": "",
        "vault_files": [CHAPTER_GOAL, SCENE_LIST, DRAFT],
        "max_output_tokens": 1000,
    }


def test_agent_chat_persists_new_entity_proposal_and_skips_invalid_type(tmp_path, monkeypatch):
    import novel_forge_server.main as main_module

    FakeProposalProvider.text = json.dumps(
        {
            "assistant_message": "我发现一个待确认新实体。",
            "actions": [],
            "proposal_suggestions": [
                {
                    "proposal_type": "new_entity",
                    "summary": "新增功法焚天九转",
                    "rationale": "正文中首次出现。",
                    "risk_level": "medium",
                    "confidence": 0.74,
                    "payload": {
                        "canonical_name": "焚天九转",
                        "entity_type": "skill",
                        "description": "本次续写中新出现的功法。",
                    },
                },
                {
                    "proposal_type": "unsupported_kind",
                    "summary": "非法类型",
                },
            ],
            "warnings": [],
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(main_module, "OpenAIProvider", FakeProposalProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "agent-proposal",
                "messages": [{"role": "user", "content": "整理这段新设定"}],
                "current_file": "05_正文/第01卷/第001章.md",
                "active_file_content": "沈照想起焚天九转。",
                "active_file_hash": "hash-draft",
                "context_files": [],
                "known_context_files": [],
                "selection": "",
                "nearby_text": "沈照想起焚天九转。",
                "vault_files": ["05_正文/第01卷/第001章.md"],
            },
        ).json()

        assert payload["proposal_suggestions"][0]["proposal_id"] is not None
        assert "unsupported_kind" in "; ".join(payload["warnings"])
        listed = client.post(
            "/proposals/list",
            json={"request_id": "proposal-list-after-agent", "status": "pending", "limit": 100},
        ).json()
        assert listed["proposals"][0]["accept_actions"][0]["target_path"] == "01_世界观/焚天九转.md"
    finally:
        app.dependency_overrides.clear()


def test_obsidian_test_agent_proposal_uses_sample_vault(tmp_path, monkeypatch):
    import novel_forge_server.main as main_module

    sample_root = Path(__file__).resolve().parents[2] / "Obsidian_test"
    files = []
    for path in sorted(sample_root.rglob("*.md")):
        rel_path = path.relative_to(sample_root).as_posix()
        content = path.read_text(encoding="utf-8")
        files.append({"path": rel_path, "content": content, "content_hash": f"hash:{rel_path}"})
    assert any(file["path"] == "06_提案与变更/Phase11Proposal机制测试.md" for file in files)

    FakeProposalProvider.text = json.dumps(
        {
            "assistant_message": "我会把焚天九转作为待确认新实体。",
            "actions": [],
            "proposal_suggestions": [
                {
                    "proposal_type": "new_entity",
                    "summary": "新增功法焚天九转",
                    "rationale": "Phase11 样例要求新实体先进入 proposal。",
                    "risk_level": "medium",
                    "evidence_refs": ["06_提案与变更/Phase11Proposal机制测试.md"],
                    "payload": {
                        "canonical_name": "焚天九转",
                        "entity_type": "skill",
                        "description": "Phase11 样例中的待确认功法。",
                    },
                }
            ],
            "warnings": [],
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(main_module, "OpenAIProvider", FakeProposalProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_response = client.post(
            "/sync/apply",
            json={"request_id": "obsidian-proposal-sync", "vault_id": "Obsidian_test", "files": files},
        )
        assert sync_response.status_code == 200

        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "obsidian-agent-proposal",
                "messages": [{"role": "user", "content": "根据 Phase11 样例登记焚天九转"}],
                "current_file": "06_提案与变更/Phase11Proposal机制测试.md",
                "active_file_content": next(
                    file["content"] for file in files if file["path"] == "06_提案与变更/Phase11Proposal机制测试.md"
                ),
                "active_file_hash": "hash:phase11",
                "context_files": [],
                "known_context_files": [],
                "selection": "",
                "nearby_text": "新实体 proposal 示例：正文中首次出现“焚天九转”时，不直接进入正式实体库。",
                "vault_files": [file["path"] for file in files],
            },
        ).json()

        assert payload["proposal_suggestions"][0]["proposal_id"] is not None
        listed = client.post(
            "/proposals/list",
            json={"request_id": "obsidian-proposal-list", "status": "pending", "limit": 100},
        ).json()
        assert listed["proposals"][0]["evidence_refs"] == ["06_提案与变更/Phase11Proposal机制测试.md"]
        assert listed["proposals"][0]["accept_actions"][0]["target_path"] == "01_世界观/焚天九转.md"
    finally:
        app.dependency_overrides.clear()
