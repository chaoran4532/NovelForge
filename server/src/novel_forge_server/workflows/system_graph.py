from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from novel_forge_server.continue_writing import build_continue_writing_state_graph
from novel_forge_server.planning_workflow import build_planning_workflow_graph
from novel_forge_server.schemas import (
    AgentChatRequest,
    AgentChatResponse,
    AgentFileAction,
    CursorPosition,
    GenerationRequest,
    GenerationResponse,
    PlanningExpandRequest,
    PlanningReconcileRequest,
    PlanningWorkflowResponse,
    RetrieveContextResponse,
    WritePolicy,
)
from novel_forge_server.workflows.agent_graph import (
    AgentChatState,
    AgentOrchestratorState,
    build_agent_chat_state_graph,
    build_agent_route_state_graph,
    last_user_message,
)
from novel_forge_server.workflows.consistency_graph import build_consistency_check_graph
from novel_forge_server.workflows.rewrite_graph import build_rewrite_state_graph
from novel_forge_server.workflows.runtime import error_payload, load_json_object, route_on_error, workflow_trace_base
from novel_forge_server.workflows.typing import WorkflowRuntime


class SystemState(TypedDict, total=False):
    runtime: WorkflowRuntime
    agent_request: AgentChatRequest
    planner_prompt: list[dict[str, str]]
    planner_result: Any
    plan: dict[str, Any]
    retrieval_context: RetrieveContextResponse

    gen_request: GenerationRequest
    gen_response: GenerationResponse
    planning_response: PlanningWorkflowResponse
    chat_response: AgentChatResponse

    executor_trace_id: str | None
    executor_provider_result: Any
    agent_response: AgentChatResponse
    error: Exception


def build_system_graph():
    continue_graph = build_continue_writing_state_graph()
    planning_graph = build_planning_workflow_graph()
    agent_chat_graph = build_agent_chat_state_graph()
    rewrite_graph = build_rewrite_state_graph()
    consistency_graph = build_consistency_check_graph()

    builder = StateGraph(SystemState)

    # orchestrator nodes
    builder.add_node("intake", _system_intake_node)
    builder.add_node("planner", _system_planner_node)
    builder.add_node("retrieve", _system_retrieve_node)
    builder.add_node("route", _system_route_node)
    builder.add_node("response_builder", _system_response_builder_node)
    builder.add_node("save_trace", _system_save_trace_node)
    builder.add_node("error_response", _system_error_node)

    # subgraph nodes
    builder.add_node(
        "ContinueWritingGraph",
        continue_graph,
        input=_continue_input,
        output=_continue_output,
    )
    builder.add_node(
        "PlanningWorkflowGraph",
        planning_graph,
        input=_planning_input,
        output=_planning_output,
    )
    builder.add_node(
        "AgentChatGraph",
        agent_chat_graph,
        input=_chat_input,
        output=_chat_output,
    )
    builder.add_node(
        "RewriteGraph",
        rewrite_graph,
        input=_rewrite_input,
        output=_rewrite_output,
    )
    builder.add_node(
        "ConsistencyCheckGraph",
        consistency_graph,
        input=_consistency_input,
        output=_consistency_output,
    )

    # edges
    builder.add_edge(START, "intake")
    builder.add_conditional_edges(
        "intake",
        lambda s: route_on_error(s, "planner"),
        {"planner": "planner", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "planner",
        lambda s: route_on_error(s, "retrieve"),
        {"retrieve": "retrieve", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "retrieve",
        lambda s: route_on_error(s, "route"),
        {"route": "route", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "route",
        _route_to_subgraph,
        {
            "error_response": "error_response",
            "ContinueWritingGraph": "ContinueWritingGraph",
            "PlanningWorkflowGraph": "PlanningWorkflowGraph",
            "AgentChatGraph": "AgentChatGraph",
            "RewriteGraph": "RewriteGraph",
            "ConsistencyCheckGraph": "ConsistencyCheckGraph",
            "response_builder": "response_builder",
        },
    )
    builder.add_conditional_edges(
        "ContinueWritingGraph",
        lambda s: route_on_error(s, "response_builder"),
        {"response_builder": "response_builder", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "PlanningWorkflowGraph",
        lambda s: route_on_error(s, "response_builder"),
        {"response_builder": "response_builder", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "AgentChatGraph",
        lambda s: route_on_error(s, "response_builder"),
        {"response_builder": "response_builder", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "RewriteGraph",
        lambda s: route_on_error(s, "response_builder"),
        {"response_builder": "response_builder", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "ConsistencyCheckGraph",
        lambda s: route_on_error(s, "response_builder"),
        {"response_builder": "response_builder", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "response_builder",
        lambda s: route_on_error(s, "save_trace"),
        {"save_trace": "save_trace", "error_response": "error_response"},
    )
    builder.add_edge("save_trace", END)
    builder.add_edge("error_response", END)
    return builder.compile(name="SystemGraph")


# ─── orchestrator nodes ────────────────────────────────────────────────

ORCHESTRATOR_SYSTEM_PROMPT = """你是 NovelForge 的 Agent Orchestrator。
你只负责理解用户请求、选择受控执行路径、评估风险、输出计划 JSON；不要生成正文、不要生成文件 actions。

只输出 JSON 对象，不要输出 Markdown 代码块。JSON schema:
{
  "task_plan": {
    "primary_task": "continue_current_file | planning_expand | planning_reconcile | general_agent_chat | rewrite | consistency_check | clarify_or_unsupported",
    "planning_mode": "chapter_to_scene_list | scene_list_to_beats | null",
    "risk_level": "low | medium | high",
    "required_reviewers": ["grounding", "consistency", "patch_safety"],
    "write_mode": "append | replace | none"
  },
  "user_prompt": "转发给目标 workflow 的补充要求",
  "summary": "一句中文计划摘要",
  "confidence": 0.0,
  "warnings": []
}

路由规则：
- 续写、继续写 → primary_task=continue_current_file。
- 拆场景 /expand scenes → primary_task=planning_expand + planning_mode=chapter_to_scene_list。
- 拆 beat /expand beats → primary_task=planning_expand + planning_mode=scene_list_to_beats。
- 对齐规划 /reconcile → primary_task=planning_reconcile。
- 选区改写 → primary_task=rewrite。
- 检查事实一致性 /check → primary_task=consistency_check。
- 普通问答、文件操作等 → primary_task=general_agent_chat。
- 需要写入但没有当前文件 → primary_task=clarify_or_unsupported。
"""


def _system_intake_node(state: SystemState) -> dict[str, Any]:
    request = state["agent_request"]
    try:
        visible_files = "\n".join(f"- {p}" for p in request.vault_files[:200]) or "(未提供)"
        latest = last_user_message(request)
        content = f"""最后一条用户消息：
{latest or "(无)"}

当前文件摘录：
--- current file excerpt
{(request.active_file_content or "")[:2600]}
--- end current file excerpt

当前选区：{request.selection or "(无)"}
光标附近正文：{request.nearby_text or "(未提供)"}
当前 vault 文件列表：
{visible_files}

请判断本次应选择哪个受控 workflow。"""
        prompt = [
            {"role": "system", "content": ORCHESTRATOR_SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ]
    except Exception as exc:
        return {"error": exc}
    return {"planner_prompt": prompt}


async def _system_planner_node(state: SystemState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["agent_request"]
    try:
        planner_result = await runtime.provider.generate(
            state["planner_prompt"],
            model=runtime.model,
            max_output_tokens=min(request.max_output_tokens or runtime.max_output_tokens, 1000),
            temperature=0,
        )
        plan = _parse_system_plan(planner_result.text, request, token_usage=planner_result.token_usage)
    except Exception as exc:
        return {"error": exc}
    return {"planner_result": planner_result, "plan": plan}


async def _system_retrieve_node(state: SystemState) -> dict[str, Any]:
    from novel_forge_server.schemas import RetrieveContextRequest
    request = state["agent_request"]
    retrieval_request = RetrieveContextRequest(
        request_id=f"{request.request_id}-orchestrator-retrieval",
        query=last_user_message(request),
        current_file=request.current_file,
        selection=request.selection,
        nearby_text=request.nearby_text,
        limit=12,
        max_context_chars=10000,
        include_debug=True,
    )
    try:
        retrieval_context = await state["runtime"].retriever.retrieve(retrieval_request)
    except Exception as exc:
        return {"error": exc}
    return {"retrieval_context": retrieval_context}


def _system_route_node(state: SystemState) -> dict[str, Any]:
    plan = state["plan"]
    target = plan.get("target_workflow", "general_agent_chat")
    if target == "continue_current_file":
        gen_req = _build_continue_gen_request(state)
        return {"gen_request": gen_req}
    return {}


def _parse_system_plan(raw_text: str, request: AgentChatRequest, *, token_usage: dict) -> dict[str, Any]:
    payload = load_json_object(raw_text)
    target: str = "general_agent_chat"
    planning_mode = None
    if payload:
        task_plan = payload.get("task_plan") or {}
        target = task_plan.get("primary_task") or payload.get("target_workflow") or "general_agent_chat"
        planning_mode = task_plan.get("planning_mode") or payload.get("planning_mode")
    text = last_user_message(request)
    if any(kw in text for kw in ("继续写", "续写", "往后写")):
        target = "continue_current_file"
    if any(kw in text for kw in ("/reconcile", "对齐规划", "反向同步")):
        target = "planning_reconcile"
    if "/expand scenes" in text or "拆成场景" in text:
        target, planning_mode = "planning_expand", "chapter_to_scene_list"
    if "/expand beats" in text or "拆成节拍" in text:
        target, planning_mode = "planning_expand", "scene_list_to_beats"
    if request.mode == "rewrite" if hasattr(request, 'mode') else False:
        target = "rewrite"
    return {
        "target_workflow": target,
        "planning_mode": planning_mode,
        "user_prompt": str(payload.get("user_prompt") or text) if payload else text,
        "summary": str(payload.get("summary") or "") if payload else "",
        "confidence": payload.get("confidence") if payload else None,
        "raw": payload or {},
        "warnings": [],
    }


def _system_response_builder_node(state: SystemState) -> dict[str, Any]:
    plan = state["plan"]
    target = plan.get("target_workflow", "general_agent_chat")
    gen_response = state.get("gen_response")
    planning_response = state.get("planning_response")
    chat_response = state.get("chat_response")
    retrieval_context = state.get("retrieval_context")
    request = state["agent_request"]

    if target == "continue_current_file" and gen_response:
        return {"agent_response": _gen_response_to_agent(request, gen_response)}
    if target in ("planning_expand", "planning_reconcile") and planning_response:
        return {"agent_response": _planning_response_to_agent(request, planning_response)}
    if chat_response:
        return {"agent_response": chat_response}
    return {
        "agent_response": AgentChatResponse(
            status="partial_success",
            conversation_id=request.conversation_id or request.request_id,
            assistant_message=plan.get("summary", "无法执行该请求。"),
            actions=[],
            proposal_suggestions=[],
            warnings=[],
            trace_id=request.request_id,
            retrieval_context=retrieval_context,
        )
    }


def _system_save_trace_node(state: SystemState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["agent_request"]
    runtime.trace_store.save(
        {
            **workflow_trace_base(
                graph="SystemGraph",
                stages=["Intake", "Planner", "Retrieve", "Route", "SubGraph", "Response Builder"],
                request_payload=request.model_dump(),
                model=runtime.model,
                workflow="system",
            ),
            "plan": state.get("plan"),
            "selected_workflow": state.get("plan", {}).get("target_workflow"),
            "response": state["agent_response"].model_dump(),
        },
        trace_id=request.request_id,
    )
    return {"agent_response": state["agent_response"]}


def _system_error_node(state: SystemState) -> dict[str, Any]:
    request = state["agent_request"]
    error = state.get("error") or RuntimeError("SystemGraph failed.")
    response = AgentChatResponse(
        status="error",
        conversation_id=request.conversation_id or request.request_id,
        assistant_message="Agent 系统请求失败。",
        actions=[],
        proposal_suggestions=[],
        warnings=[str(error)],
        trace_id=request.request_id,
    )
    state["runtime"].trace_store.save(
        {"error": error_payload(error), "response": response.model_dump()},
        trace_id=request.request_id,
    )
    return {"agent_response": response}


def _route_to_subgraph(state: SystemState) -> str:
    if state.get("error"):
        return "error_response"
    target = state.get("plan", {}).get("target_workflow", "general_agent_chat")
    if target == "continue_current_file":
        return "ContinueWritingGraph"
    if target in ("planning_expand", "planning_reconcile"):
        return "PlanningWorkflowGraph"
    if target == "general_agent_chat":
        return "AgentChatGraph"
    if target == "rewrite":
        return "RewriteGraph"
    if target == "consistency_check":
        return "ConsistencyCheckGraph"
    return "response_builder"


# ─── state mappers ─────────────────────────────────────────────────────

def _continue_input(state: SystemState) -> dict[str, Any]:
    runtime = state["runtime"]
    gen_req = state.get("gen_request")
    if gen_req is None:
        gen_req = _build_continue_gen_request(state)
        state["gen_request"] = gen_req
    return {
        "request": gen_req,
        "provider": runtime.provider,
        "retriever": runtime.retriever,
        "model": runtime.model,
        "max_output_tokens": runtime.max_output_tokens,
        "trace_store": runtime.trace_store,
    }


def _continue_output(state: SystemState, result: dict[str, Any]) -> dict[str, Any]:
    gen_response = result.get("response")
    if gen_response:
        return {"gen_response": gen_response, "retrieval_context": gen_response.retrieval_context or state.get("retrieval_context")}
    return {}


def _planning_input(state: SystemState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["agent_request"]
    plan = state.get("plan", {})
    planning_mode = plan.get("planning_mode") or "chapter_to_scene_list"
    target = plan.get("target_workflow", "planning_expand")

    if target == "planning_expand":
        req = PlanningExpandRequest(
            request_id=f"{request.request_id}-planning",
            mode=planning_mode,
            current_file=request.current_file or "",
            current_file_content=request.active_file_content or "",
            current_file_hash=request.active_file_hash or "",
            user_prompt=plan.get("user_prompt", ""),
            nearby_text=request.nearby_text or (request.active_file_content or "")[-1200:],
            vault_files=request.vault_files,
        )
    else:
        req = PlanningReconcileRequest(
            request_id=f"{request.request_id}-planning",
            current_file=request.current_file or "",
            current_file_content=request.active_file_content or "",
            current_file_hash=request.active_file_hash or "",
            selection=request.selection,
            nearby_text=request.nearby_text or (request.active_file_content or "")[-1200:],
            user_prompt=plan.get("user_prompt", ""),
            vault_files=request.vault_files,
        )
    return {
        "request": req,
        "runtime": runtime,
        "workflow": "planning_expand" if target == "planning_expand" else "planning_reconcile",
        "request_payload": req.model_dump(),
        "current_file": request.current_file or "",
        "current_file_hash": request.active_file_hash or "",
    }


def _planning_output(state: SystemState, result: dict[str, Any]) -> dict[str, Any]:
    response = result.get("response")
    if response:
        return {"planning_response": response}
    return {}


def _chat_input(state: SystemState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["agent_request"]
    return {
        "request": request.model_copy(update={"request_id": f"{request.request_id}-chat"}),
        "runtime": runtime,
        "route": "agent_chat",
    }


def _chat_output(state: SystemState, result: dict[str, Any]) -> dict[str, Any]:
    response = result.get("response")
    if response:
        return {"chat_response": response}
    return {}


def _rewrite_input(state: SystemState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["agent_request"]
    cursor = CursorPosition(line=0, ch=0)
    gen_req = GenerationRequest(
        request_id=f"{request.request_id}-rewrite",
        current_file=request.current_file or "",
        cursor_position=cursor,
        selection=request.selection,
        nearby_text=request.nearby_text,
        user_prompt=last_user_message(request),
        mode="rewrite",
        write_policy=WritePolicy(link_density="light"),
        base_content_hash=request.active_file_hash or "",
    )
    return {
        "request": gen_req,
        "runtime": runtime,
    }


def _rewrite_output(state: SystemState, result: dict[str, Any]) -> dict[str, Any]:
    gen_response = result.get("response")
    if gen_response:
        return {"gen_response": gen_response}
    return {}


def _consistency_input(state: SystemState) -> dict[str, Any]:
    from novel_forge_server.schemas import ConsistencyCheckRequest
    runtime = state["runtime"]
    request = state["agent_request"]
    text = request.selection or request.active_file_content or ""
    return {
        "request": ConsistencyCheckRequest(
            request_id=f"{request.request_id}-consistency",
            text=text[:20000],
            current_file=request.current_file,
        ),
        "runtime": runtime,
    }


def _consistency_output(state: SystemState, result: dict[str, Any]) -> dict[str, Any]:
    response = result.get("response")
    if response:
        return {"agent_response": AgentChatResponse(
            status=response.status,
            conversation_id=state["agent_request"].conversation_id or state["agent_request"].request_id,
            assistant_message=f"一致性检查完成，发现 {len(response.conflicts)} 个冲突。",
            proposal_suggestions=response.proposal_suggestions,
            warnings=response.warnings,
            trace_id=state["agent_request"].request_id,
            retrieval_context=response.retrieval_context,
        )}
    return {}


# ─── helpers ────────────────────────────────────────────────────────────

def _build_continue_gen_request(state: SystemState) -> GenerationRequest:
    request = state["agent_request"]
    plan = state.get("plan", {})
    content = request.active_file_content or ""
    lines = content.split("\n")
    cursor = CursorPosition(line=max(0, len(lines) - 1), ch=len(lines[-1]) if lines else 0)
    return GenerationRequest(
        request_id=f"{request.request_id}-continue",
        current_file=request.current_file or "",
        cursor_position=cursor,
        selection=request.selection,
        nearby_text=request.nearby_text or content[-1200:],
        user_prompt=plan.get("user_prompt") or last_user_message(request),
        mode="continue",
        write_policy=WritePolicy(link_density="light"),
        base_content_hash=request.active_file_hash or "",
        max_output_tokens=request.max_output_tokens,
    )


def _gen_response_to_agent(request: AgentChatRequest, gen_response: GenerationResponse) -> AgentChatResponse:
    from uuid import uuid4
    actions: list[AgentFileAction] = []
    if gen_response.generated_text.strip():
        old = request.active_file_content or ""
        sep = "" if old.endswith("\n") else "\n"
        actions.append(AgentFileAction(
            action_id=str(uuid4()),
            type="modify_file",
            target_path=request.current_file or "",
            summary=gen_response.summary or "续写追加",
            risk="medium",
            base_content_hash=request.active_file_hash,
            old_text=old,
            new_text=f"{old}{sep}\n{gen_response.generated_text}\n",
        ))
    return AgentChatResponse(
        status=gen_response.status,
        conversation_id=request.conversation_id or request.request_id,
        assistant_message=gen_response.summary or "已生成续写。",
        actions=actions,
        proposal_suggestions=gen_response.proposal_suggestions,
        warnings=gen_response.warnings,
        trace_id=request.request_id,
        token_usage=gen_response.token_usage,
        retrieval_context=gen_response.retrieval_context,
    )


def _planning_response_to_agent(request: AgentChatRequest, response: PlanningWorkflowResponse) -> AgentChatResponse:
    return AgentChatResponse(
        status=response.status,
        conversation_id=request.conversation_id or request.request_id,
        assistant_message=response.assistant_message,
        actions=response.actions,
        proposal_suggestions=response.proposal_suggestions,
        warnings=response.warnings,
        trace_id=request.request_id,
        token_usage=response.token_usage,
        retrieval_context=response.retrieval_context,
    )
