import json
from uuid import uuid4

from pydantic import ValidationError

from .schemas import (
    AgentChatRequest,
    AgentChatResponse,
    AgentFileAction,
    AgentRouteResponse,
    ProposalSuggestion,
    RetrieveContextResponse,
)
from .workflows.evidence_pack import EvidencePack


AGENT_SYSTEM_PROMPT = """你是 NovelForge 的本地写作 Agent，运行在 Obsidian 插件中。
你要像 Claude Code 一样和作者对话：理解请求，说明你打算做什么，并返回需要用户授权的文件操作。

硬性规则：
- 你不能声称已经修改、创建或删除文件。你只能提出 actions，由 Obsidian 插件在用户授权后执行。
- 用户可以用 @文件路径 指定要读取的文件；这些文件会出现在“本轮新增或更新的已读文件内容”中。
- 修改文件时优先使用最小范围修改，只返回需要替换的 old_text 和 new_text。
- old_text 必须逐字来自用户提供的文件内容；如果找不到可靠片段，就不要生成 modify_file action，而是在 assistant_message 中说明需要更多上下文。
- 新建文件使用 create_file；新建文件夹使用 create_folder；删除文件使用 delete_file，并把 risk 设为 high。
- 如果用户要求生成章节、长文、设定文件等，正文全文只能放在 create_file.content 或 modify_file.new_text 中。
- assistant_message 必须简短，只说明计划和需要授权的文件操作；不要在 assistant_message 里重复正文全文。
- 返回内容必须是完整可解析 JSON。宁可生成较短章节，也不要输出半截 JSON。
- 不要输出 Markdown 代码块。
- 只输出 JSON 对象，不要输出 JSON 之外的文字。

JSON 格式：
{
  "assistant_message": "给用户看的中文回复",
  "actions": [
    {
      "type": "modify_file | create_file | create_folder | delete_file",
      "target_path": "相对 vault 的路径",
      "summary": "一句话说明",
      "risk": "low | medium | high",
      "old_text": "仅 modify_file 必填",
      "new_text": "仅 modify_file 必填",
      "content": "仅 create_file 必填"
    }
  ],
  "proposal_suggestions": [
    {
      "proposal_type": "new_entity | new_alias | new_fact | new_relation | planning_asset_update | planning_deviation",
      "target_path": "可选目标 Markdown 路径",
      "summary": "建议摘要",
      "rationale": "为什么需要作者确认",
      "risk_level": "low | medium | high",
      "confidence": 0.75,
      "evidence_refs": ["..."],
      "payload": {}
    }
  ],
  "warnings": []
}
"""

ALLOWED_AGENT_PROPOSAL_TYPES = {
    "planning_deviation",
    "planning_asset_update",
    "new_entity",
    "new_alias",
    "new_fact",
    "new_relation",
}

AGENT_ROUTE_SYSTEM_PROMPT = """你是 NovelForge 的轻量 Request Planner。
你只负责判断用户自然语言应走哪个受控 workflow，不生成正文、不生成文件 actions、不生成 proposal。
保守原则：只有用户明确要求规划拆解或正文反向对齐规划时，才选择 planning workflow；普通写作、问答、润色、整理设定、自由文件操作都选 agent_chat。
只输出 JSON 对象，不要输出 Markdown 代码块。

JSON schema:
{
  "route": "agent_chat | planning_expand | planning_reconcile | unsupported",
  "planning_mode": "chapter_to_scene_list | scene_list_to_beats | null",
  "user_prompt": "转发给目标 workflow 的补充要求；没有则为空字符串",
  "confidence": 0.0,
  "reason": "一句中文理由",
  "warnings": []
}

路由规则：
- 用户要求拆场景、生成场景列表、把章节目标细化成场景，且当前文件像 chapter_goal，选择 planning_expand + chapter_to_scene_list。
- 用户要求拆 beat、生成节拍、把场景列表细化成 beat，且当前文件像 scene_list，选择 planning_expand + scene_list_to_beats。
- 用户要求对齐规划、反向更新规划、检查正文是否偏离规划、同步正文变化到规划，且当前文件像正文 draft_chunk，选择 planning_reconcile。
- 用户明确要求不能由当前最小 workflow 支持的复杂规划图，选择 unsupported。
- 其他情况选择 agent_chat。
"""

LOW_ROUTE_CONFIDENCE = 0.55


def build_agent_messages(
    request: AgentChatRequest,
    retrieval_context: RetrieveContextResponse | None = None,
    evidence_pack: EvidencePack | None = None,
) -> list[dict[str, str]]:
    visible_files = "\n".join(f"- {path}" for path in request.vault_files[:200]) or "(未提供)"
    chat_history = "\n".join(
        f"{message.role}: {message.content}" for message in request.messages[-12:]
    )
    context_files = _format_context_files(request)
    known_context_files = "\n".join(f"- {item.path}" for item in request.known_context_files) or "(无)"
    rag_context = evidence_pack.to_prompt_text() if evidence_pack else (
        retrieval_context.packed_context if retrieval_context and retrieval_context.packed_context else "(未检索到)"
    )
    content = f"""当前 Obsidian vault 文件列表：
{visible_files}

当前文件：{request.current_file or "(无)"}

本轮新增或更新的已读文件内容：
{context_files}

本会话已读但本轮未重复发送全文的文件：
{known_context_files}

当前选区：
{request.selection or "(无)"}

光标附近正文：
{request.nearby_text or "(未提供)"}

RAG 检索上下文 / EvidencePack：
{rag_context}

最近对话：
{chat_history or "(无)"}

请根据最后一条 user 消息回复，并在需要改文件时返回 actions。涉及事实、冲突或 proposal 时优先引用 EvidencePack 的 ref_id。"""
    return [
        {"role": "system", "content": AGENT_SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


def build_agent_route_messages(request: AgentChatRequest) -> list[dict[str, str]]:
    visible_files = "\n".join(f"- {path}" for path in request.vault_files[:200]) or "(未提供)"
    latest_user = last_user_message(request)
    current_excerpt = (request.active_file_content or "")[:2600]
    content = f"""最后一条用户消息：
{latest_user or "(无)"}

当前文件：{request.current_file or "(无)"}

当前文件摘录：
--- current file excerpt
{current_excerpt or "(未提供)"}
--- end current file excerpt

当前选区：
{request.selection or "(无)"}

光标附近正文：
{request.nearby_text or "(未提供)"}

当前 vault 文件列表：
{visible_files}

请只判断应走哪个 route。"""
    return [
        {"role": "system", "content": AGENT_ROUTE_SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


def context_hash_for_path(request: AgentChatRequest, target_path: str) -> str | None:
    if target_path == request.current_file and request.active_file_hash:
        return request.active_file_hash
    for context_file in request.context_files:
        if context_file.path == target_path:
            return context_file.content_hash
    for context_file in request.known_context_files:
        if context_file.path == target_path:
            return context_file.content_hash
    return None


def parse_agent_response(
    request: AgentChatRequest,
    raw_text: str,
    *,
    token_usage: dict,
    trace_id: str,
) -> AgentChatResponse:
    warnings: list[str] = []
    payload = _load_json_object(raw_text)
    if payload is None:
        return AgentChatResponse(
            status="partial_success",
            conversation_id=request.conversation_id or str(uuid4()),
            assistant_message=raw_text.strip() or "模型没有返回可显示内容。",
            actions=[],
            proposal_suggestions=[],
            warnings=["Agent response was not valid JSON; no file actions were produced."],
            trace_id=trace_id,
            token_usage=_token_usage_from_dict(token_usage),
        )

    assistant_message = str(payload.get("assistant_message") or "").strip()
    if not assistant_message:
        assistant_message = "我整理好了一个操作计划，请查看并决定是否授权。"

    parsed_actions: list[AgentFileAction] = []
    for raw_action in payload.get("actions") or []:
        if not isinstance(raw_action, dict):
            warnings.append("Skipped a non-object action.")
            continue
        normalized = {
            **raw_action,
            "action_id": str(raw_action.get("action_id") or uuid4()),
            "summary": str(raw_action.get("summary") or raw_action.get("type") or "文件操作"),
        }
        if normalized.get("type") in {"modify_file", "delete_file"} and not normalized.get("base_content_hash"):
            normalized["base_content_hash"] = context_hash_for_path(request, str(normalized.get("target_path") or ""))
        if normalized.get("type") == "delete_file":
            normalized["risk"] = "high"
        try:
            parsed_actions.append(AgentFileAction.model_validate(normalized))
        except ValidationError as exc:
            warnings.append(f"Skipped invalid action: {exc.errors()[0]['msg']}")

    raw_warnings = payload.get("warnings") or []
    warnings.extend(str(warning) for warning in raw_warnings if warning)
    proposal_suggestions = parse_agent_proposal_suggestions(payload.get("proposal_suggestions"), warnings)

    return AgentChatResponse(
        status="success",
        conversation_id=request.conversation_id or str(uuid4()),
        assistant_message=assistant_message,
        actions=parsed_actions,
        proposal_suggestions=proposal_suggestions,
        warnings=warnings,
        trace_id=trace_id,
        token_usage=_token_usage_from_dict(token_usage),
    )


def parse_agent_route_response(
    raw_text: str,
    *,
    token_usage: dict,
    trace_id: str,
) -> AgentRouteResponse:
    payload = _load_json_object(raw_text)
    if payload is None:
        return AgentRouteResponse(
            status="partial_success",
            route="agent_chat",
            planning_mode=None,
            user_prompt="",
            confidence=None,
            reason="Route planner returned invalid JSON; falling back to Agent Chat.",
            warnings=["Agent route response was not valid JSON; falling back to Agent Chat."],
            trace_id=trace_id,
            token_usage=_token_usage_from_dict(token_usage),
        )

    warnings = [str(warning) for warning in payload.get("warnings") or [] if warning]
    route = payload.get("route")
    if route not in {"agent_chat", "planning_expand", "planning_reconcile", "unsupported"}:
        warnings.append(f"Unsupported route from planner: {route}")
        route = "agent_chat"
    planning_mode = payload.get("planning_mode")
    if planning_mode not in {"chapter_to_scene_list", "scene_list_to_beats"}:
        planning_mode = None
    if route == "planning_expand" and planning_mode is None:
        warnings.append("Planning expand route did not include a supported planning_mode; falling back to Agent Chat.")
        route = "agent_chat"

    confidence = payload.get("confidence")
    if not isinstance(confidence, int | float):
        confidence = None
    if confidence is not None:
        confidence = max(0.0, min(1.0, float(confidence)))
    if confidence is not None and confidence < LOW_ROUTE_CONFIDENCE and route != "agent_chat":
        warnings.append("Route planner confidence was low; falling back to Agent Chat.")
        route = "agent_chat"
        planning_mode = None

    return AgentRouteResponse(
        status="success" if not warnings else "partial_success",
        route=route,
        planning_mode=planning_mode,
        user_prompt=str(payload.get("user_prompt") or ""),
        confidence=confidence,
        reason=str(payload.get("reason") or ""),
        warnings=warnings,
        trace_id=trace_id,
        token_usage=_token_usage_from_dict(token_usage),
    )


def last_user_message(request: AgentChatRequest) -> str:
    for message in reversed(request.messages):
        if message.role == "user":
            return message.content
    return ""


def parse_agent_proposal_suggestions(raw_items, warnings: list[str]) -> list[ProposalSuggestion]:
    if not isinstance(raw_items, list):
        return []
    suggestions: list[ProposalSuggestion] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            warnings.append("Skipped a non-object proposal suggestion.")
            continue
        proposal_type = raw_item.get("proposal_type")
        if proposal_type not in ALLOWED_AGENT_PROPOSAL_TYPES:
            warnings.append(f"Skipped unsupported proposal type: {proposal_type}")
            continue
        risk_level = raw_item.get("risk_level")
        payload_value = raw_item.get("payload")
        normalized = {
            "proposal_type": proposal_type,
            "target_path": raw_item.get("target_path"),
            "summary": str(raw_item.get("summary") or "待确认变更"),
            "rationale": str(raw_item.get("rationale") or ""),
            "risk_level": risk_level if risk_level in {"low", "medium", "high"} else "medium",
            "confidence": raw_item.get("confidence"),
            "evidence_refs": [str(item) for item in raw_item.get("evidence_refs") or []],
            "payload": payload_value if isinstance(payload_value, dict) else {},
        }
        try:
            suggestions.append(ProposalSuggestion.model_validate(normalized))
        except ValidationError as exc:
            warnings.append(f"Skipped invalid proposal suggestion: {exc.errors()[0]['msg']}")
    return suggestions


def _load_json_object(raw_text: str) -> dict | None:
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            payload = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    return payload if isinstance(payload, dict) else None


def _format_context_files(request: AgentChatRequest) -> str:
    context_files = list(request.context_files)
    if request.active_file_content and request.current_file:
        already_included = any(context_file.path == request.current_file for context_file in context_files)
        if not already_included:
            from .schemas import AgentContextFile

            context_files.append(
                AgentContextFile(
                    path=request.current_file,
                    content=request.active_file_content,
                    content_hash=request.active_file_hash or "",
                    reason="active",
                )
            )

    if not context_files:
        return "(本轮未新增读取文件)"

    blocks: list[str] = []
    for context_file in context_files:
        blocks.append(
            "\n".join(
                [
                    f"--- file: {context_file.path}",
                    context_file.content or "(未提供内容)",
                    "--- end file",
                ]
            )
        )
    return "\n\n".join(blocks)


def _token_usage_from_dict(token_usage: dict):
    from .schemas import TokenUsage

    return TokenUsage(
        prompt_tokens=token_usage.get("prompt_tokens"),
        completion_tokens=token_usage.get("completion_tokens"),
        total_tokens=token_usage.get("total_tokens"),
        raw=token_usage,
    )
