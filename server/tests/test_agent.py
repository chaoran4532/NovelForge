import json

from novel_forge_server.agent import build_agent_messages, parse_agent_response
from novel_forge_server.schemas import AgentChatRequest, AgentContextFile, AgentKnownContextFile, ChatMessage


def make_request():
    return AgentChatRequest(
        request_id="req-agent-1",
        conversation_id=None,
        messages=[ChatMessage(role="user", content="润色当前段落")],
        current_file="第一卷/第1章.md",
        active_file_content="旧文本",
        active_file_hash="hash-1",
        selection="旧文本",
        nearby_text="旧文本",
        vault_files=["第一卷/第1章.md"],
    )


def test_parse_agent_response_builds_actions():
    raw = json.dumps(
        {
            "assistant_message": "我会局部修改当前段落。",
            "actions": [
                {
                    "type": "modify_file",
                    "target_path": "第一卷/第1章.md",
                    "summary": "润色段落",
                    "risk": "medium",
                    "old_text": "旧文本",
                    "new_text": "新文本",
                }
            ],
            "warnings": [],
        }
    )

    response = parse_agent_response(make_request(), raw, token_usage={}, trace_id="req-agent-1")

    assert response.status == "success"
    assert response.assistant_message == "我会局部修改当前段落。"
    assert len(response.actions) == 1
    assert response.actions[0].type == "modify_file"
    assert response.actions[0].base_content_hash == "hash-1"
    assert response.actions[0].old_text == "旧文本"


def test_parse_agent_response_falls_back_without_json():
    response = parse_agent_response(make_request(), "普通回复", token_usage={}, trace_id="req-agent-1")

    assert response.status == "partial_success"
    assert response.actions == []
    assert response.warnings


def test_parse_agent_response_uses_mentioned_file_hash():
    request = AgentChatRequest(
        request_id="req-agent-2",
        messages=[ChatMessage(role="user", content="修改 @设定/人物.md")],
        current_file="第一卷/第1章.md",
        active_file_hash="chapter-hash",
        context_files=[
            AgentContextFile(
                path="设定/人物.md",
                content="旧设定",
                content_hash="lore-hash",
                reason="mention",
            )
        ],
        known_context_files=[
            AgentKnownContextFile(path="第一卷/第1章.md", content_hash="chapter-hash")
        ],
    )
    raw = json.dumps(
        {
            "assistant_message": "我会修改设定文件。",
            "actions": [
                {
                    "type": "modify_file",
                    "target_path": "设定/人物.md",
                    "summary": "补充设定",
                    "old_text": "旧设定",
                    "new_text": "新设定",
                }
            ],
        }
    )

    response = parse_agent_response(request, raw, token_usage={}, trace_id="req-agent-2")

    assert response.actions[0].base_content_hash == "lore-hash"


def test_agent_prompt_keeps_long_content_out_of_assistant_message():
    from novel_forge_server.agent import AGENT_SYSTEM_PROMPT

    assert "assistant_message 必须简短" in AGENT_SYSTEM_PROMPT
    assert "create_file.content" in AGENT_SYSTEM_PROMPT
    assert "完整可解析 JSON" in AGENT_SYSTEM_PROMPT


def test_agent_prompt_omits_hash_metadata():
    request = AgentChatRequest(
        request_id="req-agent-3",
        messages=[ChatMessage(role="user", content="润色 @设定/人物.md")],
        current_file="第一卷/第1章.md",
        active_file_content="当前正文",
        active_file_hash="chapter-hash",
        context_files=[
            AgentContextFile(
                path="设定/人物.md",
                content="人物设定",
                content_hash="lore-hash",
                reason="mention",
            )
        ],
        known_context_files=[
            AgentKnownContextFile(path="设定/上轮.md", content_hash="known-hash")
        ],
    )

    messages = build_agent_messages(request)
    prompt = messages[1]["content"]

    assert "当前文件 SHA-256" not in prompt
    assert "chapter-hash" not in prompt
    assert "lore-hash" not in prompt
    assert "known-hash" not in prompt
    assert "reason: mention" not in prompt
    assert "--- file: 设定/人物.md" in prompt
    assert "--- file: 第一卷/第1章.md" in prompt
