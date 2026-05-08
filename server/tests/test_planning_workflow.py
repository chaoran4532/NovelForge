import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient

from novel_forge_server.config import Settings, get_settings
from novel_forge_server.main import app
from novel_forge_server.providers.base import ProviderResult


CHAPTER_GOAL = "04_章节规划/第01卷/第001章.md"
SCENE_LIST = "04_章节规划/第01卷/第001章_场景.md"
DRAFT = "05_正文/第01卷/第001章.md"


class FakePlanningProvider:
    calls: list[list[dict[str, str]]] = []
    text = "{}"

    def __init__(self, *, api_key: str | None, base_url: str | None = None):
        self.api_key = api_key
        self.base_url = base_url

    async def generate(self, messages, *, model, max_output_tokens, temperature=None):
        self.__class__.calls.append(messages)
        return ProviderResult(
            text=self.__class__.text,
            model=model,
            token_usage={"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33},
        )


def reset_provider(payload: dict | str) -> None:
    FakePlanningProvider.calls = []
    FakePlanningProvider.text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)


def override_settings(tmp_path):
    def _override() -> Settings:
        return Settings(
            openai_api_key="fake-planning-key",
            trace_dir=tmp_path / "traces",
            index_db_path=tmp_path / "index.sqlite",
            vector_index_enabled=False,
            api_key=None,
        )

    return _override


def sync_planning_files(client: TestClient) -> None:
    response = client.post(
        "/sync/apply",
        json={
            "request_id": "planning-workflow-sync",
            "files": [
                {
                    "path": CHAPTER_GOAL,
                    "content": chapter_goal_content(),
                    "content_hash": "hash-chapter",
                },
                {
                    "path": SCENE_LIST,
                    "content": scene_list_content(),
                    "content_hash": "hash-scenes",
                },
                {
                    "path": DRAFT,
                    "content": draft_content(),
                    "content_hash": "hash-draft",
                },
            ],
        },
    )
    assert response.status_code == 200


def chapter_goal_content() -> str:
    return '---\nnf_type: "chapter_goal"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n\n目标：让 [[沈照]] 得到玄铁令，并意识到秘火和黑塔旧案有关。\n'


def scene_list_content() -> str:
    return '---\nnf_type: "scene_list"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章场景列表\n\n场景01：钟楼雨后，沈照拾起玄铁令。\n'


def draft_content() -> str:
    return '---\nnf_type: "draft_chunk"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\nscene: "01"\nbeat: "01"\n---\n\n# 第001章\n\n沈照在雨后钟楼拾起玄铁令，秘火照出墙上被抹去的名字。\n'


def expand_request(mode: str = "chapter_to_scene_list") -> dict:
    content = chapter_goal_content() if mode == "chapter_to_scene_list" else scene_list_content()
    current_file = CHAPTER_GOAL if mode == "chapter_to_scene_list" else SCENE_LIST
    return {
        "request_id": f"expand-{mode}",
        "mode": mode,
        "current_file": current_file,
        "current_file_content": content,
        "current_file_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "user_prompt": "",
        "nearby_text": content[-800:],
        "vault_files": [CHAPTER_GOAL, SCENE_LIST, DRAFT],
        "max_output_tokens": 1000,
    }


def reconcile_request() -> dict:
    content = draft_content()
    return {
        "request_id": "reconcile-1",
        "current_file": DRAFT,
        "current_file_content": content,
        "current_file_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "selection": "",
        "nearby_text": content[-800:],
        "user_prompt": "",
        "vault_files": [CHAPTER_GOAL, SCENE_LIST, DRAFT],
        "max_output_tokens": 1000,
    }


def test_planning_expand_chapter_to_scene_list_returns_action_and_trace(tmp_path, monkeypatch):
    reset_provider(
        {
            "assistant_message": "我会创建场景列表。",
            "actions": [
                {
                    "type": "create_file",
                    "target_path": SCENE_LIST,
                    "summary": "创建第001章场景列表",
                    "risk": "medium",
                    "content": scene_list_content(),
                }
            ],
            "proposal_suggestions": [],
            "warnings": [],
        }
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakePlanningProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_planning_files(client)
        response = client.post("/planning/expand", json=expand_request("chapter_to_scene_list"))

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "success"
        assert payload["actions"][0]["type"] == "create_file"
        assert payload["actions"][0]["target_path"] == SCENE_LIST
        assert payload["token_usage"]["total_tokens"] == 33
        assert "默认目标路径" in FakePlanningProvider.calls[0][1]["content"]
        trace = json.loads((tmp_path / "traces" / "expand-chapter_to_scene_list.json").read_text(encoding="utf-8"))
        assert trace["workflow"] == "planning_expand"
        assert trace["retrieval_context"]["packed_context"]
        assert trace["response"]["actions"][0]["target_path"] == SCENE_LIST
    finally:
        app.dependency_overrides.clear()


def test_planning_expand_scene_list_to_beats_returns_multiple_actions(tmp_path, monkeypatch):
    reset_provider(
        {
            "assistant_message": "我会创建 beat 文件。",
            "actions": [
                {
                    "type": "create_file",
                    "target_path": "04_章节规划/第01卷/第001章_场景01_beat01.md",
                    "summary": "创建场景01 beat01",
                    "risk": "medium",
                    "content": '---\nnf_type: "scene_beat"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\nscene: "01"\nbeat: "01"\n---\n\n# 场景01 beat01\n\n沈照拾起玄铁令。\n',
                },
                {
                    "type": "create_file",
                    "target_path": "04_章节规划/第01卷/第001章_场景01_beat02.md",
                    "summary": "创建场景01 beat02",
                    "risk": "medium",
                    "content": '---\nnf_type: "scene_beat"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\nscene: "01"\nbeat: "02"\n---\n\n# 场景01 beat02\n\n秘火复燃。\n',
                },
            ],
            "proposal_suggestions": [],
            "warnings": [],
        }
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakePlanningProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_planning_files(client)
        payload = client.post("/planning/expand", json=expand_request("scene_list_to_beats")).json()

        assert payload["status"] == "success"
        assert len(payload["actions"]) == 2
        assert all(action["type"] == "create_file" for action in payload["actions"])
        assert "默认目标路径模式" in FakePlanningProvider.calls[0][1]["content"]
    finally:
        app.dependency_overrides.clear()


def test_planning_reconcile_returns_modify_action(tmp_path, monkeypatch):
    reset_provider(
        {
            "assistant_message": "我会补充章节目标。",
            "actions": [
                {
                    "type": "modify_file",
                    "target_path": CHAPTER_GOAL,
                    "summary": "补充被抹去的名字线索",
                    "risk": "medium",
                    "old_text": "目标：让 [[沈照]] 得到玄铁令，并意识到秘火和黑塔旧案有关。",
                    "new_text": "目标：让 [[沈照]] 得到玄铁令，并意识到秘火和黑塔旧案有关；秘火照出墙上被抹去的名字。",
                }
            ],
            "proposal_suggestions": [],
            "warnings": [],
        }
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakePlanningProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_planning_files(client)
        payload = client.post("/planning/reconcile", json=reconcile_request()).json()

        assert payload["status"] == "success"
        assert payload["actions"][0]["type"] == "modify_file"
        assert payload["actions"][0]["target_path"] == CHAPTER_GOAL
        assert payload["proposal_suggestions"] == []
        assert "规划 reconcile" in FakePlanningProvider.calls[0][1]["content"]
    finally:
        app.dependency_overrides.clear()


def test_planning_reconcile_returns_planning_deviation_suggestion(tmp_path, monkeypatch):
    reset_provider(
        {
            "assistant_message": "偏离较大，建议先确认。",
            "actions": [],
            "proposal_suggestions": [
                {
                    "proposal_type": "planning_deviation",
                    "target_path": SCENE_LIST,
                    "summary": "确认是否让顾砚提前出场。",
                    "rationale": "正文引入了场景列表没有的顾砚出场。",
                    "risk_level": "medium",
                    "evidence_refs": [SCENE_LIST, DRAFT],
                    "payload": {"deviation": "early_gu_yan"},
                }
            ],
            "warnings": ["需要作者确认。"],
        }
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakePlanningProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_planning_files(client)
        payload = client.post("/planning/reconcile", json=reconcile_request()).json()

        assert payload["status"] == "success"
        assert payload["actions"] == []
        assert payload["proposal_suggestions"][0]["proposal_type"] == "planning_deviation"
        assert "需要作者确认。" in payload["warnings"]
    finally:
        app.dependency_overrides.clear()


def test_planning_workflow_invalid_json_returns_partial_success(tmp_path, monkeypatch):
    reset_provider("这不是 JSON")
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakePlanningProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_planning_files(client)
        payload = client.post("/planning/expand", json=expand_request("chapter_to_scene_list")).json()

        assert payload["status"] == "partial_success"
        assert payload["actions"] == []
        assert payload["proposal_suggestions"] == []
        assert any("not valid JSON" in warning for warning in payload["warnings"])
    finally:
        app.dependency_overrides.clear()


def test_obsidian_test_planning_workflow_reads_sample_vault(tmp_path, monkeypatch):
    reset_provider(
        {
            "assistant_message": "我会补充当前 beat。",
            "actions": [
                {
                    "type": "modify_file",
                    "target_path": "04_章节规划/第01卷/第001章_场景01_beat01.md",
                    "summary": "补充被抹去的名字线索",
                    "risk": "medium",
                    "old_text": "不转场到沙丘。",
                    "new_text": "不转场到沙丘，并保留墙上被抹去名字的线索。",
                }
            ],
            "proposal_suggestions": [],
            "warnings": [],
        }
    )
    repo_root = Path(__file__).resolve().parents[2]
    sample_root = repo_root / "Obsidian_test"
    markdown_files = sorted(sample_root.rglob("*.md"))
    assert markdown_files

    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakePlanningProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        files = []
        for file_path in markdown_files:
            content = file_path.read_text(encoding="utf-8")
            files.append(
                {
                    "path": file_path.relative_to(sample_root).as_posix(),
                    "content": content,
                    "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    "event": "upsert",
                }
            )
        sync_response = client.post(
            "/sync/apply",
            json={"request_id": "obsidian-planning-sync", "vault_id": "Obsidian_test", "files": files},
        )
        assert sync_response.status_code == 200

        draft_path = sample_root / DRAFT
        draft_content_text = draft_path.read_text(encoding="utf-8")
        request = {
            "request_id": "obsidian-planning-reconcile",
            "current_file": DRAFT,
            "current_file_content": draft_content_text,
            "current_file_hash": hashlib.sha256(draft_content_text.encode("utf-8")).hexdigest(),
            "selection": "",
            "nearby_text": draft_content_text[-800:],
            "vault_files": [path.relative_to(sample_root).as_posix() for path in markdown_files],
            "max_output_tokens": 1000,
        }
        payload = client.post("/planning/reconcile", json=request).json()

        assert payload["status"] == "success"
        assert payload["actions"][0]["target_path"] == "04_章节规划/第01卷/第001章_场景01_beat01.md"
        assert payload["retrieval_context"]["packed_context"]
        trace = json.loads((tmp_path / "traces" / "obsidian-planning-reconcile.json").read_text(encoding="utf-8"))
        assert trace["workflow"] == "planning_reconcile"
        assert "04_章节规划" in trace["retrieval_context"]["packed_context"]
    finally:
        app.dependency_overrides.clear()
