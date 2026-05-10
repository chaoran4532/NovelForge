import json
from pathlib import Path

from fastapi.testclient import TestClient

from novel_forge_server.config import Settings, get_settings
from novel_forge_server.main import app
from novel_forge_server.providers.base import ProviderResult


class FakeRouteProvider:
    text = "{}"

    def __init__(self, *, api_key: str | None, base_url: str | None = None):
        self.api_key = api_key
        self.base_url = base_url

    async def generate(self, messages, *, model, max_output_tokens, temperature=None):
        return ProviderResult(
            text=self.__class__.text,
            model=model,
            token_usage={"prompt_tokens": 5, "completion_tokens": 6, "total_tokens": 11},
            raw={"temperature": temperature},
        )


def override_settings(tmp_path):
    def _override() -> Settings:
        return Settings(
            openai_api_key="fake-route-key",
            trace_dir=tmp_path / "traces",
            index_db_path=tmp_path / "index.sqlite",
            vector_index_enabled=False,
            api_key=None,
        )

    return _override


def route_request(message: str, *, current_file: str, content: str) -> dict:
    return {
        "request_id": "route-test",
        "messages": [{"role": "user", "content": message}],
        "current_file": current_file,
        "active_file_content": content,
        "active_file_hash": "hash-current",
        "context_files": [],
        "known_context_files": [],
        "selection": "",
        "nearby_text": content[-800:],
        "vault_files": [current_file],
        "max_output_tokens": 1000,
    }


def chapter_goal_content() -> str:
    return '---\nnf_type: "chapter_goal"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n\n目标：让沈照拾起玄铁令。\n'


def scene_list_content() -> str:
    return '---\nnf_type: "scene_list"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 场景列表\n\n场景01：钟楼雨后。\n'


def draft_content() -> str:
    return '---\nnf_type: "draft_chunk"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n\n沈照拾起玄铁令。\n'


def post_route(tmp_path, monkeypatch, provider_payload: dict | str, request: dict):
    import novel_forge_server.main as main_module

    FakeRouteProvider.text = (
        provider_payload if isinstance(provider_payload, str) else json.dumps(provider_payload, ensure_ascii=False)
    )
    monkeypatch.setattr(main_module, "OpenAIProvider", FakeRouteProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        return client.post("/agent/route", json=request)
    finally:
        app.dependency_overrides.clear()


def test_agent_route_chapter_goal_to_scene_list(tmp_path, monkeypatch):
    response = post_route(
        tmp_path,
        monkeypatch,
        {
            "route": "planning_expand",
            "planning_mode": "chapter_to_scene_list",
            "user_prompt": "拆成三幕场景",
            "confidence": 0.91,
            "reason": "用户要求把章节目标拆成场景列表。",
            "warnings": [],
        },
        route_request(
            "帮我把当前章节目标拆成场景列表",
            current_file="04_章节规划/第01卷/第001章.md",
            content=chapter_goal_content(),
        ),
    )

    payload = response.json()
    assert payload["status"] == "success"
    assert payload["route"] == "planning_expand"
    assert payload["planning_mode"] == "chapter_to_scene_list"
    assert payload["user_prompt"] == "拆成三幕场景"
    trace = json.loads((tmp_path / "traces" / "route-test.json").read_text(encoding="utf-8"))
    assert trace["workflow"] == "agent_route"
    assert trace["response"]["route"] == "planning_expand"


def test_agent_route_scene_list_to_beats(tmp_path, monkeypatch):
    response = post_route(
        tmp_path,
        monkeypatch,
        {
            "route": "planning_expand",
            "planning_mode": "scene_list_to_beats",
            "user_prompt": "",
            "confidence": 0.9,
            "reason": "用户要求把场景列表拆成 beat。",
            "warnings": [],
        },
        route_request(
            "把这个场景列表拆成 beat",
            current_file="04_章节规划/第01卷/第001章_场景.md",
            content=scene_list_content(),
        ),
    )

    payload = response.json()
    assert payload["route"] == "planning_expand"
    assert payload["planning_mode"] == "scene_list_to_beats"


def test_agent_route_draft_to_reconcile(tmp_path, monkeypatch):
    response = post_route(
        tmp_path,
        monkeypatch,
        {
            "route": "planning_reconcile",
            "planning_mode": None,
            "user_prompt": "检查新增线索",
            "confidence": 0.88,
            "reason": "用户要求根据正文反向同步规划。",
            "warnings": [],
        },
        route_request(
            "根据当前正文反向同步规划",
            current_file="05_正文/第01卷/第001章.md",
            content=draft_content(),
        ),
    )

    payload = response.json()
    assert payload["route"] == "planning_reconcile"
    assert payload["planning_mode"] is None


def test_agent_route_plain_chat_and_invalid_json_fall_back(tmp_path, monkeypatch):
    plain = post_route(
        tmp_path,
        monkeypatch,
        {
            "route": "agent_chat",
            "planning_mode": None,
            "user_prompt": "",
            "confidence": 0.86,
            "reason": "普通润色请求。",
            "warnings": [],
        },
        route_request(
            "帮我润色当前段落",
            current_file="05_正文/第01卷/第001章.md",
            content=draft_content(),
        ),
    ).json()
    assert plain["status"] == "success"
    assert plain["route"] == "agent_chat"

    invalid = post_route(
        tmp_path,
        monkeypatch,
        "not json",
        route_request(
            "把当前章节目标拆成场景列表",
            current_file="04_章节规划/第01卷/第001章.md",
            content=chapter_goal_content(),
        ),
    ).json()
    assert invalid["status"] == "partial_success"
    assert invalid["route"] == "agent_chat"
    assert invalid["warnings"]


def test_obsidian_test_route_uses_sample_vault_context(tmp_path, monkeypatch):
    sample_root = Path(__file__).resolve().parents[2] / "Obsidian_test"
    files = []
    for path in sorted(sample_root.rglob("*.md")):
        rel_path = path.relative_to(sample_root).as_posix()
        files.append(
            {
                "path": rel_path,
                "content": path.read_text(encoding="utf-8"),
                "content_hash": f"hash:{rel_path}",
            }
        )
    current = next(file for file in files if file["path"] == "06_提案与变更/Phase10规划Workflow测试.md")

    response = post_route(
        tmp_path,
        monkeypatch,
        {
            "route": "planning_reconcile",
            "planning_mode": None,
            "user_prompt": "根据 Phase10 样例检查正文与规划偏离",
            "confidence": 0.83,
            "reason": "样例要求验证 /planning/reconcile。",
            "warnings": [],
        },
        {
            "request_id": "obsidian-route",
            "messages": [{"role": "user", "content": "根据 Phase10 样例检查正文与规划偏离"}],
            "current_file": current["path"],
            "active_file_content": current["content"],
            "active_file_hash": current["content_hash"],
            "context_files": [],
            "known_context_files": [],
            "selection": "",
            "nearby_text": current["content"],
            "vault_files": [file["path"] for file in files],
            "max_output_tokens": 1000,
        },
    )

    payload = response.json()
    assert payload["route"] == "planning_reconcile"
    trace = json.loads((tmp_path / "traces" / "obsidian-route.json").read_text(encoding="utf-8"))
    assert "Phase10规划Workflow测试.md" in trace["request"]["current_file"]
