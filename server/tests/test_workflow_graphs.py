import json

from fastapi.testclient import TestClient

from novel_forge_server.config import Settings, get_settings
from novel_forge_server.main import app
from novel_forge_server.providers.base import ProviderResult
from novel_forge_server.workflows.agent_graph import (
    build_agent_chat_state_graph,
    build_agent_orchestrator_state_graph,
    build_agent_route_state_graph,
)
from novel_forge_server.workflows.rewrite_graph import build_rewrite_state_graph
from novel_forge_server.workflows.system_graph import build_system_graph
from novel_forge_server.planning_workflow import build_planning_workflow_graph


class FakeWorkflowProvider:
    text = "{}"
    queue: list[str] = []

    def __init__(self, *, api_key: str | None, base_url: str | None = None):
        self.api_key = api_key
        self.base_url = base_url

    async def generate(self, messages, *, model, max_output_tokens, temperature=None):
        text = self.__class__.queue.pop(0) if self.__class__.queue else self.__class__.text
        return ProviderResult(
            text=text,
            model=model,
            token_usage={"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
        )


def set_provider_outputs(*items: dict | str) -> None:
    FakeWorkflowProvider.queue = [item if isinstance(item, str) else json.dumps(item, ensure_ascii=False) for item in items]
    FakeWorkflowProvider.text = FakeWorkflowProvider.queue[-1] if FakeWorkflowProvider.queue else "{}"


def reviewer_pass(summary: str = "审阅通过。") -> dict:
    return {"status": "pass", "summary": summary, "findings": [], "warnings": [], "proposal_suggestions": []}


def reviewer_warning(summary: str, warnings: list[str] | None = None) -> dict:
    return {
        "status": "warning",
        "summary": summary,
        "findings": [{"severity": "medium", "category": "planning", "message": summary, "evidence_refs": [], "suggested_fix": ""}],
        "warnings": warnings or [],
        "proposal_suggestions": [],
    }


def reviewer_fail(summary: str, *, category: str = "fact") -> dict:
    return {
        "status": "fail",
        "summary": summary,
        "findings": [{"severity": "high", "category": category, "message": summary, "evidence_refs": ["fact:test"], "suggested_fix": "重写冲突段落"}],
        "required_revisions": [summary],
        "warnings": [summary],
        "proposal_suggestions": [],
    }


def override_settings(tmp_path):
    def _override() -> Settings:
        return Settings(
            openai_api_key="fake-workflow-key",
            trace_dir=tmp_path / "traces",
            index_db_path=tmp_path / "index.sqlite",
            vector_index_enabled=False,
            api_key=None,
        )

    return _override


def test_langgraph_entrypoints_compile():
    assert build_system_graph().name == "SystemGraph"
    assert build_agent_orchestrator_state_graph().name == "AgentOrchestratorGraph"
    assert build_planning_workflow_graph().name == "PlanningWorkflowGraph"
    assert build_agent_route_state_graph().name == "AgentRouterGraph"
    assert build_agent_chat_state_graph().name == "AgentChatGraph"
    assert build_rewrite_state_graph().name == "RewriteGraph"


def test_agent_chat_endpoint_runs_langgraph_and_saves_trace(tmp_path, monkeypatch):
    set_provider_outputs(
        "not planner json",
        {
            "assistant_message": "我会修改当前文件。",
            "actions": [
                {
                    "type": "modify_file",
                    "target_path": "正文/第001章.md",
                    "summary": "润色当前句子",
                    "old_text": "旧句子",
                    "new_text": "新句子",
                }
            ],
            "proposal_suggestions": [],
            "warnings": [],
        },
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        client.post(
            "/sync/apply",
            json={
                "request_id": "agent-chat-graph-sync",
                "files": [
                    {
                        "path": "正文/第001章.md",
                        "content": '---\nnf_type: "draft_chunk"\n---\n\n旧句子\n',
                        "content_hash": "hash-current",
                    }
                ],
            },
        )

        response = client.post(
            "/agent/chat",
            json={
                "request_id": "agent-chat-graph",
                "messages": [{"role": "user", "content": "润色当前句子"}],
                "current_file": "正文/第001章.md",
                "active_file_content": "旧句子",
                "active_file_hash": "hash-current",
                "context_files": [],
                "known_context_files": [],
                "selection": "旧句子",
                "nearby_text": "旧句子",
                "vault_files": ["正文/第001章.md"],
                "max_output_tokens": 1000,
            },
        )

        payload = response.json()
        assert payload["status"] == "success"
        assert payload["actions"][0]["base_content_hash"] == "hash-current"
        trace = json.loads((tmp_path / "traces" / "agent-chat-graph.json").read_text(encoding="utf-8"))
        assert trace["runner"] == {"engine": "langgraph", "graph": "SystemGraph"}
        assert trace["workflow"] == "system"
        assert trace["selected_workflow"] == "general_agent_chat"
        assert trace["retrieval_context"]["trace_id"] == "agent-chat-graph-orchestrator-retrieval"
        assert trace["executor"]["trace_id"] == "agent-chat-graph-chat"
        assert trace["response"]["actions"][0]["target_path"] == "正文/第001章.md"
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_routes_planning_expand(tmp_path, monkeypatch):
    set_provider_outputs(
        {
            "target_workflow": "planning_expand",
            "planning_mode": "chapter_to_scene_list",
            "user_prompt": "拆成三幕场景",
            "summary": "我识别为章节目标拆场景列表，将进入受控规划扩展流程。",
            "confidence": 0.92,
            "warnings": [],
        },
        {
            "assistant_message": "我会创建场景列表。",
            "actions": [
                {
                    "type": "create_file",
                    "target_path": "04_章节规划/第01卷/第001章_场景.md",
                    "summary": "创建场景列表",
                    "risk": "medium",
                    "content": "---\nnf_type: \"scene_list\"\n---\n\n# 场景列表\n",
                }
            ],
            "proposal_suggestions": [],
            "warnings": [],
        },
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = "---\nnf_type: \"chapter_goal\"\n---\n\n# 第001章\n\n目标：拾起玄铁令。\n"
        client.post(
            "/sync/apply",
            json={
                "request_id": "orchestrator-planning-sync",
                "files": [{"path": "04_章节规划/第01卷/第001章.md", "content": content, "content_hash": "hash-chapter"}],
            },
        )
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "orchestrator-planning",
                "messages": [{"role": "user", "content": "把当前章节目标拆成场景列表"}],
                "current_file": "04_章节规划/第01卷/第001章.md",
                "active_file_content": content,
                "active_file_hash": "hash-chapter",
                "nearby_text": content,
                "vault_files": ["04_章节规划/第01卷/第001章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "success"
        assert payload["actions"][0]["type"] == "create_file"
        assert "章节目标拆场景列表" in payload["assistant_message"]
        trace = json.loads((tmp_path / "traces" / "orchestrator-planning.json").read_text(encoding="utf-8"))
        assert trace["selected_workflow"] == "planning_expand"
        assert trace["executor"]["trace_id"] == "orchestrator-planning-planning-expand"
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_continue_appends_to_current_file(tmp_path, monkeypatch):
    set_provider_outputs(
        {
            "target_workflow": "continue_current_file",
            "planning_mode": None,
            "user_prompt": "继续写当前章节",
            "summary": "我识别为章节续写，将基于当前文件末尾追加一段正文。",
            "confidence": 0.9,
            "warnings": [],
        },
        "沈照推开暗门，潮湿的风从黑暗里扑出。",
        {"status": "pass", "summary": "规划审阅通过。", "warnings": [], "evidence_refs": [], "proposal_suggestions": []},
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = "# 第001章\n\n沈照握住玄铁令。"
        client.post(
            "/sync/apply",
            json={
                "request_id": "orchestrator-continue-sync",
                "files": [{"path": "05_正文/第01卷/第001章.md", "content": content, "content_hash": "hash-draft"}],
            },
        )
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "orchestrator-continue",
                "messages": [{"role": "user", "content": "继续写当前章节"}],
                "current_file": "05_正文/第01卷/第001章.md",
                "active_file_content": content,
                "active_file_hash": "hash-draft",
                "nearby_text": content,
                "vault_files": ["05_正文/第01卷/第001章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "success"
        assert payload["actions"][0]["type"] == "modify_file"
        assert payload["actions"][0]["old_text"] == content
        assert "沈照推开暗门" in payload["actions"][0]["new_text"]
        trace = json.loads((tmp_path / "traces" / "orchestrator-continue.json").read_text(encoding="utf-8"))
        assert trace["selected_workflow"] == "continue_current_file"
        assert trace["executor"]["trace_id"] is not None
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_routes_planning_reconcile(tmp_path, monkeypatch):
    set_provider_outputs(
        {
            "target_workflow": "planning_reconcile",
            "planning_mode": None,
            "user_prompt": "检查新增线索",
            "summary": "我识别为正文与规划反向对齐，将进入规划 reconcile 流程。",
            "confidence": 0.9,
            "warnings": [],
        },
        {
            "assistant_message": "我建议先确认这个偏离。",
            "actions": [],
            "proposal_suggestions": [
                {
                    "proposal_type": "planning_deviation",
                    "target_path": "04_章节规划/第01卷/第001章.md",
                    "summary": "确认是否纳入新线索",
                    "rationale": "正文新增了规划中没有的线索。",
                    "risk_level": "medium",
                    "evidence_refs": ["04_章节规划/第01卷/第001章.md"],
                    "payload": {"deviation": "new_clue"},
                }
            ],
            "warnings": [],
        },
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = "---\nnf_type: \"draft_chunk\"\n---\n\n# 第001章\n\n沈照发现了新线索。\n"
        client.post(
            "/sync/apply",
            json={
                "request_id": "orchestrator-reconcile-sync",
                "files": [{"path": "05_正文/第01卷/第001章.md", "content": content, "content_hash": "hash-draft"}],
            },
        )
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "orchestrator-reconcile",
                "messages": [{"role": "user", "content": "根据当前正文反向同步规划"}],
                "current_file": "05_正文/第01卷/第001章.md",
                "active_file_content": content,
                "active_file_hash": "hash-draft",
                "nearby_text": content,
                "vault_files": ["05_正文/第01卷/第001章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "success"
        assert payload["proposal_suggestions"][0]["proposal_type"] == "planning_deviation"
        trace = json.loads((tmp_path / "traces" / "orchestrator-reconcile.json").read_text(encoding="utf-8"))
        assert trace["selected_workflow"] == "planning_reconcile"
        assert trace["executor"]["trace_id"] == "orchestrator-reconcile-planning-reconcile"
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_write_without_active_file_asks_for_context(tmp_path, monkeypatch):
    set_provider_outputs(
        {
            "target_workflow": "continue_current_file",
            "planning_mode": None,
            "user_prompt": "继续写当前章节",
            "summary": "需要当前 Markdown 文件才能续写。",
            "confidence": 0.9,
            "warnings": [],
        }
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "orchestrator-no-file",
                "messages": [{"role": "user", "content": "继续写当前章节"}],
                "current_file": None,
                "active_file_content": None,
                "active_file_hash": None,
                "vault_files": [],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "partial_success"
        assert payload["actions"] == []
        assert "当前" in payload["assistant_message"] or "上下文" in payload["assistant_message"]
        trace = json.loads((tmp_path / "traces" / "orchestrator-no-file.json").read_text(encoding="utf-8"))
        assert trace["selected_workflow"] == "clarify_or_unsupported"
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_low_confidence_falls_back_to_general_chat(tmp_path, monkeypatch):
    set_provider_outputs(
        {
            "target_workflow": "planning_expand",
            "planning_mode": "chapter_to_scene_list",
            "user_prompt": "随便聊聊",
            "summary": "我不确定是否需要进入规划流程。",
            "confidence": 0.2,
            "warnings": ["planner confidence below threshold"],
        },
        {
            "assistant_message": "可以，我们先聊你的章节方向。",
            "actions": [],
            "proposal_suggestions": [],
            "warnings": [],
        },
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "orchestrator-low-confidence",
                "messages": [{"role": "user", "content": "随便聊聊"}],
                "current_file": "正文/第001章.md",
                "active_file_content": "# 第001章\n\n正文",
                "active_file_hash": "hash-draft",
                "nearby_text": "正文",
                "vault_files": ["正文/第001章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "success"
        assert payload["actions"] == []
        assert "章节方向" in payload["assistant_message"]
        trace = json.loads((tmp_path / "traces" / "orchestrator-low-confidence.json").read_text(encoding="utf-8"))
        assert trace["selected_workflow"] == "general_agent_chat"
        assert "planner confidence below threshold" in trace["warnings"]
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_multi_chapter_loop_creates_chapter_files(tmp_path, monkeypatch):
    set_provider_outputs(
        "not planner json",
        {
            "chapter_title": "第002章 星砂照夜",
            "chapter_summary": "沈照沿着玄铁令的秘火痕迹追到旧钟楼，发现星砂罗盘第一次指向城外。",
            "content": "# 第002章 星砂照夜\n\n沈照把玄铁令贴在掌心，秘火沿着旧纹亮起。",
            "proposal_suggestions": [
                {
                    "proposal_type": "new_fact",
                    "summary": "星砂罗盘指向城外",
                    "rationale": "新章节补充了罗盘指向。",
                    "risk_level": "medium",
                    "payload": {"fact": "星砂罗盘指向城外"},
                }
            ],
            "warnings": [],
        },
        reviewer_pass("第002章连续性通过。"),
        reviewer_pass("第002章规划对齐通过。"),
        reviewer_pass("第002章文风通过。"),
        {
            "chapter_title": "第003章 城外秘火",
            "chapter_summary": "沈照与顾砚抵达城外废驿，确认秘火旧伤和玄铁令存在同源反应。",
            "content": "# 第003章 城外秘火\n\n城外废驿的门半掩着，顾砚先一步按住剑柄。",
            "proposal_suggestions": [],
            "warnings": [],
        },
        reviewer_pass("第003章连续性通过。"),
        reviewer_warning("缺少第003章明确 beat，但连续性可接受。", ["missing beat"]),
        reviewer_pass("第003章文风通过。"),
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = '---\nnf_type: "draft_chunk"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "第001章"\n---\n\n# 第001章\n\n沈照握住玄铁令。\n'
        client.post(
            "/sync/apply",
            json={
                "request_id": "multi-chapter-sync",
                "files": [{"path": "05_正文/第01卷/第001章.md", "content": content, "content_hash": "hash-001"}],
            },
        )
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "multi-chapter",
                "messages": [{"role": "user", "content": "请连续写两章"}],
                "current_file": "05_正文/第01卷/第001章.md",
                "active_file_content": content,
                "active_file_hash": "hash-001",
                "nearby_text": content,
                "vault_files": ["05_正文/第01卷/第001章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "partial_success"
        assert [action["target_path"] for action in payload["actions"]] == [
            "05_正文/第01卷/第002章.md",
            "05_正文/第01卷/第003章.md",
        ]
        assert all(action["type"] == "create_file" for action in payload["actions"])
        assert 'nf_type: "draft_chunk"' in payload["actions"][0]["content"]
        assert 'summary: "沈照沿着玄铁令的秘火痕迹追到旧钟楼，发现星砂罗盘第一次指向城外。"' in payload["actions"][0]["content"]
        assert payload["proposal_suggestions"][0]["proposal_type"] == "new_fact"
        assert "本会话始终允许" in payload["assistant_message"]
        trace = json.loads((tmp_path / "traces" / "multi-chapter.json").read_text(encoding="utf-8"))
        assert trace["selected_workflow"] == "multi_chapter_write"
        assert len(trace["agent_loop"]["steps"]) >= 12
        assert trace["agent_loop"]["steps"][0]["tool_name"] == "retrieve_context"
        assert trace["agent_loop"]["final_decision"]["actions"] == 2
        assert trace["multi_agent"]["version"] == "writing-v1"
        assert len(trace["multi_agent"]["chapter_runs"]) == 2
        assert {"evidence_pack", "writer", "reviewers", "coordinator", "patch_safety"} <= set(trace["multi_agent"]["chapter_runs"][0])
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_explicit_next_chapter_creates_single_file(tmp_path, monkeypatch):
    set_provider_outputs(
        "not planner json",
        {
            "chapter_title": "第003章 城外秘火",
            "chapter_summary": "沈照与顾砚抵达城外废驿。",
            "content": "# 第003章 城外秘火\n\n城外废驿的门半掩着。",
            "proposal_suggestions": [],
            "warnings": [],
        },
        reviewer_pass("第003章连续性通过。"),
        reviewer_pass("第003章规划通过。"),
        reviewer_pass("第003章文风通过。"),
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = "# 第002章\n\n沈照握住玄铁令。"
        client.post(
            "/sync/apply",
            json={
                "request_id": "explicit-next-sync",
                "files": [{"path": "05_正文/第01卷/第002章.md", "content": content, "content_hash": "hash-002"}],
            },
        )
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "explicit-next",
                "messages": [{"role": "user", "content": "续写第三章"}],
                "current_file": "05_正文/第01卷/第002章.md",
                "active_file_content": content,
                "active_file_hash": "hash-002",
                "nearby_text": content,
                "vault_files": ["05_正文/第01卷/第002章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "partial_success"
        assert len(payload["actions"]) == 1
        assert payload["actions"][0]["type"] == "create_file"
        assert payload["actions"][0]["target_path"] == "05_正文/第01卷/第003章.md"
        trace = json.loads((tmp_path / "traces" / "explicit-next.json").read_text(encoding="utf-8"))
        assert trace["selected_workflow"] == "multi_chapter_write"
        assert trace["agent_loop"]["task_plan"]["target_chapter_no"] == 3
        assert trace["agent_loop"]["final_decision"]["actions"] == 1
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_explicit_zero_padded_next_chapter_creates_single_file(tmp_path, monkeypatch):
    set_provider_outputs(
        "not planner json",
        {
            "chapter_title": "第003章",
            "chapter_summary": "第三章摘要。",
            "content": "# 第003章\n\n第三章正文。",
            "proposal_suggestions": [],
            "warnings": [],
        },
        reviewer_pass("连续性通过。"),
        reviewer_pass("规划通过。"),
        reviewer_pass("文风通过。"),
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = "# 第002章\n\n第二章正文。"
        client.post(
            "/sync/apply",
            json={
                "request_id": "explicit-padded-sync",
                "files": [{"path": "05_正文/第01卷/第002章.md", "content": content, "content_hash": "hash-002"}],
            },
        )
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "explicit-padded",
                "messages": [{"role": "user", "content": "写第003章"}],
                "current_file": "05_正文/第01卷/第002章.md",
                "active_file_content": content,
                "active_file_hash": "hash-002",
                "nearby_text": content,
                "vault_files": ["05_正文/第01卷/第002章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "partial_success"
        assert [action["target_path"] for action in payload["actions"]] == ["05_正文/第01卷/第003章.md"]
        assert payload["actions"][0]["type"] == "create_file"
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_explicit_skip_chapter_asks_for_context(tmp_path, monkeypatch):
    set_provider_outputs("not planner json")
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = "# 第002章\n\n第二章正文。"
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "explicit-skip",
                "messages": [{"role": "user", "content": "续写第四章"}],
                "current_file": "05_正文/第01卷/第002章.md",
                "active_file_content": content,
                "active_file_hash": "hash-002",
                "nearby_text": content,
                "vault_files": ["05_正文/第01卷/第002章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "partial_success"
        assert payload["actions"] == []
        assert "第004章" in payload["assistant_message"]
        trace = json.loads((tmp_path / "traces" / "explicit-skip.json").read_text(encoding="utf-8"))
        assert trace["selected_workflow"] == "clarify_or_unsupported"
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_explicit_chapter_without_current_no_asks_for_context(tmp_path, monkeypatch):
    set_provider_outputs("not planner json")
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = "还没有章节标题。"
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "explicit-no-current-no",
                "messages": [{"role": "user", "content": "续写第三章"}],
                "current_file": "05_正文/第01卷/草稿.md",
                "active_file_content": content,
                "active_file_hash": "hash-draft",
                "nearby_text": content,
                "vault_files": ["05_正文/第01卷/草稿.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "partial_success"
        assert payload["actions"] == []
        assert "无法推断章节号" in payload["assistant_message"]
        trace = json.loads((tmp_path / "traces" / "explicit-no-current-no.json").read_text(encoding="utf-8"))
        assert trace["selected_workflow"] == "clarify_or_unsupported"
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_multi_chapter_merges_ai_tell_warnings(tmp_path, monkeypatch):
    ai_tell_content = "\n\n".join(
        [
            "沈照似乎听见风声。然而他没有回头，然而墙缝里的光仍在抖。",
            "沈照似乎听见脚步。然而他握紧玄铁令，空气仿佛凝固。",
            "沈照似乎听见低语。然而秘火照亮旧伤，空气仿佛凝固。",
            "沈照似乎听见笑声。然而暗门终于打开，空气仿佛凝固。",
        ]
    )
    set_provider_outputs(
        {
            "target_workflow": "multi_chapter_write",
            "user_prompt": "请写下一章",
            "summary": "我识别为多章节写作。",
            "confidence": 0.9,
            "task_plan": {"primary_task": "multi_chapter_write", "budget": {"max_chapters": 1}},
            "warnings": [],
        },
        {
            "chapter_title": "第002章 暗门风声",
            "chapter_summary": "沈照发现暗门后的异常风声。",
            "content": f"# 第002章 暗门风声\n\n{ai_tell_content}",
            "proposal_suggestions": [],
            "warnings": [],
        },
        reviewer_pass("第002章连续性通过。"),
        reviewer_pass("第002章规划通过。"),
        reviewer_pass("第002章文风通过。"),
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = '---\nnf_type: "draft_chunk"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "第001章"\n---\n\n# 第001章\n\n沈照握住玄铁令。\n'
        client.post(
            "/sync/apply",
            json={
                "request_id": "multi-ai-tell-sync",
                "files": [{"path": "05_正文/第01卷/第001章.md", "content": content, "content_hash": "hash-001"}],
            },
        )
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "multi-ai-tell",
                "messages": [{"role": "user", "content": "请写下一章"}],
                "current_file": "05_正文/第01卷/第001章.md",
                "active_file_content": content,
                "active_file_hash": "hash-001",
                "nearby_text": content,
                "vault_files": ["05_正文/第01卷/第001章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "partial_success"
        assert payload["actions"][0]["risk"] == "high"
        assert any("AI 腔检测" in warning for warning in payload["warnings"])
        trace = json.loads((tmp_path / "traces" / "multi-ai-tell.json").read_text(encoding="utf-8"))
        review_steps = [step for step in trace["agent_loop"]["steps"] if step["tool_name"] == "review_and_coordinate"]
        assert review_steps
        assert trace["multi_agent"]["chapter_runs"][0]["reviewers"]["style"]["raw"]["ai_tell_findings"]
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_multi_chapter_continuity_fail_retries_then_blocks(tmp_path, monkeypatch):
    set_provider_outputs(
        {
            "target_workflow": "multi_chapter_write",
            "user_prompt": "请写下一章",
            "summary": "我识别为多章节写作。",
            "confidence": 0.9,
            "task_plan": {"primary_task": "multi_chapter_write", "budget": {"max_chapters": 1}},
            "warnings": [],
        },
        {
            "chapter_title": "第002章 玉佩破局",
            "chapter_summary": "沈照使用已失去的玉佩破局。",
            "content": "# 第002章 玉佩破局\n\n沈照举起早已失去的玉佩。",
            "proposal_suggestions": [],
            "warnings": [],
        },
        reviewer_fail("玉佩已在上一章失去，本章仍使用玉佩破局。", category="fact"),
        reviewer_pass("规划通过。"),
        reviewer_pass("文风通过。"),
        {
            "chapter_title": "第002章 玉佩破局",
            "chapter_summary": "沈照再次误用玉佩设定。",
            "content": "# 第002章 玉佩破局\n\n沈照还是举起了玉佩。",
            "proposal_suggestions": [],
            "warnings": [],
        },
        reviewer_fail("返工后仍使用已失去的玉佩。", category="fact"),
        reviewer_pass("规划通过。"),
        reviewer_pass("文风通过。"),
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = "# 第001章\n\n沈照失去了玉佩。"
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "multi-continuity-block",
                "messages": [{"role": "user", "content": "请写下一章"}],
                "current_file": "05_正文/第01卷/第001章.md",
                "active_file_content": content,
                "active_file_hash": "hash-001",
                "nearby_text": content,
                "vault_files": ["05_正文/第01卷/第001章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "partial_success"
        assert payload["actions"] == []
        assert any("ContinuityReviewerAgent failed after retry" in warning for warning in payload["warnings"])
        trace = json.loads((tmp_path / "traces" / "multi-continuity-block.json").read_text(encoding="utf-8"))
        run = trace["multi_agent"]["chapter_runs"][0]
        assert run["coordinator"]["decision"] == "block"
        assert run["retry"]["revision_brief"]["retry_reason"] == "continuity_conflict"
        assert run["patch_safety"]["status"] == "fail"
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_multi_chapter_planning_warning_allows_action_and_proposal(tmp_path, monkeypatch):
    planning_warning = {
        "status": "warning",
        "summary": "正文合理偏离 scene beat，建议确认是否反向更新规划。",
        "findings": [{"severity": "medium", "category": "planning", "message": "scene beat 偏离", "evidence_refs": ["planning:beat"], "suggested_fix": ""}],
        "warnings": ["planning deviation"],
        "proposal_suggestions": [
            {
                "proposal_type": "planning_deviation",
                "target_path": "04_章节规划/第01卷/第002章.md",
                "summary": "第002章偏离 scene beat",
                "rationale": "草稿采用了更合理的剧情推进。",
                "risk_level": "medium",
                "payload": {"deviation": "scene beat 偏离"},
            }
        ],
    }
    set_provider_outputs(
        {
            "target_workflow": "multi_chapter_write",
            "user_prompt": "请写下一章",
            "summary": "我识别为多章节写作。",
            "confidence": 0.9,
            "task_plan": {"primary_task": "multi_chapter_write", "budget": {"max_chapters": 1}},
            "warnings": [],
        },
        {
            "chapter_title": "第002章",
            "chapter_summary": "第二章摘要。",
            "content": "# 第002章\n\n第二章正文。",
            "warnings": [],
        },
        reviewer_pass("连续性通过。"),
        planning_warning,
        reviewer_pass("文风通过。"),
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = "# 第001章\n\n第一章正文。"
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "multi-planning-warning",
                "messages": [{"role": "user", "content": "请写下一章"}],
                "current_file": "05_正文/第01卷/第001章.md",
                "active_file_content": content,
                "active_file_hash": "hash-001",
                "nearby_text": content,
                "vault_files": ["05_正文/第01卷/第001章.md"],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "partial_success"
        assert len(payload["actions"]) == 1
        assert payload["proposal_suggestions"][0]["proposal_type"] == "planning_deviation"
        trace = json.loads((tmp_path / "traces" / "multi-planning-warning.json").read_text(encoding="utf-8"))
        assert trace["multi_agent"]["chapter_runs"][0]["coordinator"]["decision"] == "pass_with_warnings"
    finally:
        app.dependency_overrides.clear()


def test_agent_orchestrator_multi_chapter_skips_existing_unknown_file(tmp_path, monkeypatch):
    set_provider_outputs(
        "not planner json",
        {
            "chapter_title": "第002章",
            "chapter_summary": "第二章摘要。",
            "content": "# 第002章\n\n第二章正文。",
            "warnings": [],
        },
        reviewer_pass("第002章连续性通过。"),
        reviewer_pass("第002章规划通过。"),
        reviewer_pass("第002章文风通过。"),
        {
            "chapter_title": "第003章",
            "chapter_summary": "第三章摘要。",
            "content": "# 第003章\n\n第三章正文。",
            "warnings": [],
        },
        reviewer_pass("第003章连续性通过。"),
        reviewer_pass("第003章规划通过。"),
        reviewer_pass("第003章文风通过。"),
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        content = "# 第001章\n\n第一章正文。"
        client.post(
            "/sync/apply",
            json={
                "request_id": "multi-skip-sync",
                "files": [{"path": "05_正文/第01卷/第001章.md", "content": content, "content_hash": "hash-001"}],
            },
        )
        payload = client.post(
            "/agent/chat",
            json={
                "request_id": "multi-skip",
                "messages": [{"role": "user", "content": "请连续写两章"}],
                "current_file": "05_正文/第01卷/第001章.md",
                "active_file_content": content,
                "active_file_hash": "hash-001",
                "nearby_text": content,
                "vault_files": [
                    "05_正文/第01卷/第001章.md",
                    "05_正文/第01卷/第002章.md",
                ],
                "max_output_tokens": 1000,
            },
        ).json()

        assert payload["status"] == "partial_success"
        assert [action["target_path"] for action in payload["actions"]] == ["05_正文/第01卷/第003章.md"]
        assert any("target file exists but full content was not provided" in warning for warning in payload["warnings"])
    finally:
        app.dependency_overrides.clear()


def test_rewrite_endpoint_runs_langgraph_and_saves_trace(tmp_path, monkeypatch):
    FakeWorkflowProvider.text = "新句子"
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeWorkflowProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        response = client.post(
            "/rewrite",
            json={
                "request_id": "rewrite-graph",
                "current_file": "正文/第001章.md",
                "cursor_position": {"line": 0, "ch": 0},
                "selection": "旧句子",
                "nearby_text": "旧句子",
                "user_prompt": "润色",
                "mode": "rewrite",
                "base_content_hash": "hash-current",
                "selection_range": {
                    "start": {"line": 0, "ch": 0},
                    "end": {"line": 0, "ch": 3},
                },
                "max_output_tokens": 1000,
            },
        )

        payload = response.json()
        assert payload["status"] == "success"
        assert payload["patch"]["operations"][0]["type"] == "replace_range"
        trace = json.loads((tmp_path / "traces" / "rewrite-graph.json").read_text(encoding="utf-8"))
        assert trace["runner"] == {"engine": "langgraph", "graph": "RewriteGraph"}
        assert trace["response"]["patch"]["operations"][0]["new_text"] == "新句子"
    finally:
        app.dependency_overrides.clear()
