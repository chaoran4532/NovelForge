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
    build_agent_chat_state_graph,
    build_agent_orchestrator_state_graph,
    default_plan_summary,
    infer_chapter_no,
    infer_planning_mode,
    infer_requested_chapter_no,
    is_continue_request,
    is_multi_chapter_request,
    is_reconcile_request,
    last_user_message,
)
from novel_forge_server.workflows.consistency_graph import build_consistency_check_graph
from novel_forge_server.workflows.context_policy import ContextPolicyResult, run_context_policy
from novel_forge_server.workflows.evidence_pack import EvidencePack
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
    context_policy_result: ContextPolicyResult
    evidence_pack: EvidencePack

    gen_request: GenerationRequest
    gen_response: GenerationResponse
    planning_response: PlanningWorkflowResponse
    chat_response: AgentChatResponse

    executor_trace_id: str | None
    executor_trace: dict[str, Any] | None
    executor_provider_result: Any
    agent_response: AgentChatResponse
    error: Exception


async def run_system_graph(
    request: AgentChatRequest,
    *,
    runtime: WorkflowRuntime,
) -> AgentChatResponse:
    graph = build_system_graph()
    final_state = await graph.ainvoke({"agent_request": request, "runtime": runtime})
    return final_state["agent_response"]


def build_system_graph():
    builder = StateGraph(SystemState)

    # orchestrator nodes
    builder.add_node("intake", _system_intake_node)
    builder.add_node("planner", _system_planner_node)
    builder.add_node("risk_gate", _system_risk_gate_node)
    builder.add_node("retrieve", _system_retrieve_node)
    builder.add_node("route", _system_route_node)
    builder.add_node("response_builder", _system_response_builder_node)
    builder.add_node("save_trace", _system_save_trace_node)
    builder.add_node("error_response", _system_error_node)

    # subgraph wrapper nodes
    builder.add_node("ContinueWritingGraph", _continue_node)
    builder.add_node("PlanningWorkflowGraph", _planning_node)
    builder.add_node("AgentChatGraph", _chat_node)
    builder.add_node("AgentOrchestratorGraph", _orchestrator_node)
    builder.add_node("RewriteGraph", _rewrite_node)
    builder.add_node("ConsistencyCheckGraph", _consistency_node)

    # edges
    builder.add_edge(START, "intake")
    builder.add_conditional_edges(
        "intake",
        _route_after_system_intake,
        {"planner": "planner", "risk_gate": "risk_gate", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "planner",
        lambda s: route_on_error(s, "risk_gate"),
        {"risk_gate": "risk_gate", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "risk_gate",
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
            "AgentOrchestratorGraph": "AgentOrchestratorGraph",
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
        "AgentOrchestratorGraph",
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
    "primary_task": "continue_current_file | planning_expand | planning_reconcile | general_agent_chat | multi_chapter_write | rewrite | consistency_check | clarify_or_unsupported",
    "planning_mode": "chapter_to_scene_list | scene_list_to_beats | null",
    "risk_level": "low | medium | high",
    "required_reviewers": ["grounding", "consistency", "patch_safety"],
    "write_mode": "append | replace | create | none"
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
        deterministic_plan = _deterministic_system_plan(request)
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
    payload: dict[str, Any] = {"planner_prompt": prompt}
    if deterministic_plan:
        payload["plan"] = deterministic_plan
    return payload


def _route_after_system_intake(state: SystemState) -> str:
    if state.get("error"):
        return "error_response"
    if state.get("plan"):
        return "risk_gate"
    return "planner"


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


def _system_risk_gate_node(state: SystemState) -> dict[str, Any]:
    try:
        plan = dict(state["plan"])
        task_plan = dict(plan.get("task_plan") or _task_plan_from_system_plan(plan))
        gated = _apply_system_risk_gate(task_plan, state["agent_request"])
        plan["task_plan"] = gated
        plan["risk_gate"] = {
            "risk_level": gated.get("risk_level", "medium"),
            "write_mode": gated.get("write_mode", "none"),
            "required_reviewers": gated.get("required_reviewers", []),
        }
    except Exception as exc:
        return {"error": exc}
    return {"plan": plan}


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
        task_type = _context_task_type(state.get("plan", {}).get("target_workflow"))
        context_result = await run_context_policy(
            request=request,
            retriever=state["runtime"].retriever,
            task_type=task_type,
            query=retrieval_request.query,
            request_id_suffix="orchestrator-retrieval",
            max_context_chars=retrieval_request.max_context_chars,
            limit=retrieval_request.limit,
        )
        retrieval_context = context_result.retrieval_context
    except Exception as exc:
        return {"error": exc}
    return {
        "retrieval_context": retrieval_context,
        "context_policy_result": context_result,
        "evidence_pack": context_result.evidence_pack,
    }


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
    warnings: list[str] = []
    if payload:
        task_plan = payload.get("task_plan") or {}
        target = task_plan.get("primary_task") or payload.get("target_workflow") or "general_agent_chat"
        planning_mode = task_plan.get("planning_mode") or payload.get("planning_mode")
    text = last_user_message(request)
    if target not in {
        "continue_current_file",
        "planning_expand",
        "planning_reconcile",
        "general_agent_chat",
        "rewrite",
        "consistency_check",
        "multi_chapter_write",
        "clarify_or_unsupported",
    }:
        warnings.append(f"Unsupported planner workflow {target}; falling back to Agent Chat.")
        target = "general_agent_chat"
    confidence = payload.get("confidence") if payload else None
    if not isinstance(confidence, int | float):
        confidence = None
    if any(kw in text for kw in ("继续写", "续写", "往后写")):
        target = "continue_current_file"
    if any(kw in text for kw in ("/reconcile", "对齐规划", "反向同步")):
        target = "planning_reconcile"
    if "/expand scenes" in text or "拆成场景" in text:
        target, planning_mode = "planning_expand", "chapter_to_scene_list"
    if "/expand beats" in text or "拆成节拍" in text:
        target, planning_mode = "planning_expand", "scene_list_to_beats"
    if "/check" in text or "一致性检查" in text or "检查事实" in text:
        target = "consistency_check"
    explicit_target = _explicit_chapter_target(request)
    if explicit_target:
        target = explicit_target
    elif is_multi_chapter_request(text) or _is_next_chapter_request(text):
        target = "multi_chapter_write"
    if request.mode == "rewrite" if hasattr(request, 'mode') else False:
        target = "rewrite"
    if confidence is not None and confidence < 0.55 and target not in {"general_agent_chat", "clarify_or_unsupported"}:
        target = "general_agent_chat"
        planning_mode = None
        warnings.append("Orchestrator planner confidence was low; falling back to Agent Chat.")
    if payload:
        warnings.extend(str(w) for w in payload.get("warnings") or [] if w)
    if target in {"planning_expand", "planning_reconcile", "continue_current_file", "multi_chapter_write", "rewrite"} and not _has_active_file(request):
        target = "clarify_or_unsupported"
        planning_mode = None
        warnings.append("Selected workflow needs an active Markdown file; asking the user for context.")
    task_plan = _task_plan_from_target(target, text, planning_mode)
    return {
        "target_workflow": target,
        "task_plan": task_plan,
        "planning_mode": planning_mode,
        "user_prompt": str(payload.get("user_prompt") or text) if payload else text,
        "summary": str(payload.get("summary") or default_plan_summary(target, planning_mode)) if payload else default_plan_summary(target, planning_mode),
        "confidence": confidence,
        "raw": payload or {},
        "warnings": warnings,
        "token_usage": token_usage,
    }


def _system_response_builder_node(state: SystemState) -> dict[str, Any]:
    plan = state["plan"]
    target = plan.get("target_workflow", "general_agent_chat")
    gen_response = state.get("gen_response")
    planning_response = state.get("planning_response")
    chat_response = state.get("chat_response")
    agent_response = state.get("agent_response")
    retrieval_context = state.get("retrieval_context")
    request = state["agent_request"]

    if agent_response:
        return {"agent_response": _agent_response_with_system_plan(request, agent_response, retrieval_context, plan)}
    if target == "continue_current_file" and gen_response:
        return {"agent_response": _gen_response_to_agent(request, gen_response)}
    if target == "rewrite" and gen_response:
        return {"agent_response": _gen_response_to_agent(request, gen_response)}
    if target in ("planning_expand", "planning_reconcile") and planning_response:
        response = _planning_response_to_agent(request, planning_response)
        return {"agent_response": _agent_response_with_system_plan(request, response, retrieval_context, plan)}
    if chat_response:
        return {"agent_response": _agent_response_with_system_plan(request, chat_response, retrieval_context, plan)}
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
    executor_trace = state.get("executor_trace") or {}
    delegated_fields = {
        key: executor_trace[key]
        for key in ("agent_loop", "multi_agent", "executor")
        if isinstance(executor_trace, dict) and key in executor_trace
    }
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
            "warnings": state.get("plan", {}).get("warnings", []),
            "risk_gate": state.get("plan", {}).get("risk_gate"),
            "retrieval_context": state.get("retrieval_context").model_dump() if state.get("retrieval_context") else None,
            "context_policy": state.get("context_policy_result").to_trace() if state.get("context_policy_result") else None,
            "evidence_pack": state.get("evidence_pack").to_trace() if state.get("evidence_pack") else None,
            "executor": {
                "trace_id": state.get("executor_trace_id"),
                "trace": state.get("executor_trace"),
            },
            **delegated_fields,
            "response": state["agent_response"].model_dump(),
        },
        trace_id=request.request_id,
    )
    return {"agent_response": state["agent_response"]}


def _context_task_type(target_workflow: Any):
    mapping = {
        "general_agent_chat": "general_agent_chat",
        "continue_current_file": "continue_current_file",
        "planning_expand": "planning_expand",
        "planning_reconcile": "planning_reconcile",
        "consistency_check": "consistency_check",
        "multi_chapter_write": "multi_chapter_write",
    }
    return mapping.get(str(target_workflow or ""), "general_agent_chat")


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
    if target == "multi_chapter_write":
        return "AgentOrchestratorGraph"
    if target == "rewrite":
        return "RewriteGraph"
    if target == "consistency_check":
        return "ConsistencyCheckGraph"
    return "response_builder"


# ─── state mappers ─────────────────────────────────────────────────────

async def _continue_node(state: SystemState) -> dict[str, Any]:
    result = await build_continue_writing_state_graph().ainvoke(_continue_input(state))
    return _continue_output(state, result)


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
        child_trace_id = getattr(gen_response, "trace_id", None)
        child_trace = state["runtime"].trace_store.get(child_trace_id) if child_trace_id else None
        return {
            "gen_response": gen_response,
            "retrieval_context": gen_response.retrieval_context or state.get("retrieval_context"),
            "executor_trace_id": child_trace_id,
            "executor_trace": child_trace,
        }
    return {}


async def _planning_node(state: SystemState) -> dict[str, Any]:
    result = await build_planning_workflow_graph().ainvoke(_planning_input(state))
    return _planning_output(state, result)


def _planning_input(state: SystemState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["agent_request"]
    plan = state.get("plan", {})
    planning_mode = plan.get("planning_mode") or "chapter_to_scene_list"
    target = plan.get("target_workflow", "planning_expand")

    if target == "planning_expand":
        req = PlanningExpandRequest(
            request_id=f"{request.request_id}-planning-expand",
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
            request_id=f"{request.request_id}-planning-reconcile",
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
        child_trace_id = getattr(response, "trace_id", None)
        child_trace = state["runtime"].trace_store.get(child_trace_id) if child_trace_id else None
        return {"planning_response": response, "executor_trace_id": child_trace_id, "executor_trace": child_trace}
    return {}


async def _chat_node(state: SystemState) -> dict[str, Any]:
    result = await build_agent_chat_state_graph().ainvoke(_chat_input(state))
    return _chat_output(state, result)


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
        child_trace_id = getattr(response, "trace_id", None)
        child_trace = state["runtime"].trace_store.get(child_trace_id) if child_trace_id else None
        return {"chat_response": response, "executor_trace_id": child_trace_id, "executor_trace": child_trace}
    return {}


async def _orchestrator_node(state: SystemState) -> dict[str, Any]:
    result = await build_agent_orchestrator_state_graph().ainvoke(_orchestrator_input(state))
    return _orchestrator_output(state, result)


def _orchestrator_input(state: SystemState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["agent_request"]
    return {
        "request": request.model_copy(update={"request_id": f"{request.request_id}-orchestrator"}),
        "runtime": runtime,
    }


def _orchestrator_output(state: SystemState, result: dict[str, Any]) -> dict[str, Any]:
    response = result.get("response")
    if response:
        child_trace_id = getattr(response, "trace_id", None)
        child_trace = state["runtime"].trace_store.get(child_trace_id) if child_trace_id else None
        return {"chat_response": response, "executor_trace_id": child_trace_id, "executor_trace": child_trace}
    return {}


async def _rewrite_node(state: SystemState) -> dict[str, Any]:
    result = await build_rewrite_state_graph().ainvoke(_rewrite_input(state))
    return _rewrite_output(state, result)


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
        child_trace_id = getattr(gen_response, "trace_id", None)
        child_trace = state["runtime"].trace_store.get(child_trace_id) if child_trace_id else None
        return {"gen_response": gen_response, "executor_trace_id": child_trace_id, "executor_trace": child_trace}
    return {}


async def _consistency_node(state: SystemState) -> dict[str, Any]:
    result = await build_consistency_check_graph().ainvoke(_consistency_input(state))
    return _consistency_output(state, result)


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
        child_trace_id = getattr(response, "trace_id", None)
        child_trace = state["runtime"].trace_store.get(child_trace_id) if child_trace_id else None
        return {"agent_response": AgentChatResponse(
            status=response.status,
            conversation_id=state["agent_request"].conversation_id or state["agent_request"].request_id,
            assistant_message=f"一致性检查完成，发现 {len(response.conflicts)} 个冲突。",
            proposal_suggestions=response.proposal_suggestions,
            warnings=response.warnings,
            trace_id=state["agent_request"].request_id,
            retrieval_context=response.retrieval_context,
        ), "executor_trace_id": child_trace_id, "executor_trace": child_trace}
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


def _deterministic_system_plan(request: AgentChatRequest) -> dict[str, Any] | None:
    text = last_user_message(request)
    lowered = text.lower()
    target: str | None = None
    planning_mode: str | None = None
    summary: str | None = None

    if "/expand scenes" in lowered:
        target, planning_mode = "planning_expand", "chapter_to_scene_list"
    elif "/expand beats" in lowered:
        target, planning_mode = "planning_expand", "scene_list_to_beats"
    elif "/reconcile" in lowered:
        target = "planning_reconcile"
    elif "/check" in lowered:
        target = "consistency_check"
    elif lowered.strip().startswith("/continue"):
        target = "continue_current_file"
    else:
        explicit_target = _explicit_chapter_target(request)
        if explicit_target:
            target = explicit_target
            summary = _explicit_chapter_summary(request) if explicit_target == "clarify_or_unsupported" else None
    if target is None and (is_multi_chapter_request(text) or _is_next_chapter_request(text)):
        target = "multi_chapter_write"
    elif _is_write_like_request(text) and not _has_active_file(request):
        target = "clarify_or_unsupported"

    if target is None:
        return None
    if target == "planning_expand" and planning_mode is None:
        planning_mode = infer_planning_mode(text)
    if target in {"planning_expand", "planning_reconcile", "continue_current_file", "multi_chapter_write"} and not _has_active_file(request):
        target = "clarify_or_unsupported"
        planning_mode = None

    task_plan = _task_plan_from_target(target, text, planning_mode)
    return {
        "target_workflow": target,
        "task_plan": task_plan,
        "planning_mode": planning_mode,
        "user_prompt": text,
        "summary": summary or default_plan_summary(target, planning_mode),
        "confidence": 1.0,
        "warnings": [],
        "raw": {"router": "deterministic"},
    }


def _task_plan_from_system_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return _task_plan_from_target(
        str(plan.get("target_workflow") or "general_agent_chat"),
        str(plan.get("user_prompt") or ""),
        plan.get("planning_mode"),
    )


def _task_plan_from_target(target: str, user_prompt: str, planning_mode: str | None) -> dict[str, Any]:
    write_mode = (
        "append"
        if target == "continue_current_file"
        else "replace"
        if target in {"planning_reconcile", "rewrite"}
        else "create"
        if target == "multi_chapter_write"
        else "none"
    )
    risk_level = "low" if target in {"general_agent_chat", "consistency_check"} else "medium"
    if target == "multi_chapter_write":
        risk_level = "high"
    return {
        "primary_task": target,
        "goal": user_prompt,
        "subtasks": [],
        "allowed_tools": [],
        "risk_level": risk_level,
        "budget": {
            "max_steps": 18,
            "max_model_calls": 18,
            "max_tool_calls": 16,
            "max_chapters": 3,
            "max_retrieval_calls": 5,
            "max_retry_per_chapter": 1,
            "max_model_calls_per_chapter": 6,
        },
        "required_reviewers": [],
        "write_mode": write_mode,
        "planning_mode": planning_mode,
    }


def _apply_system_risk_gate(task_plan: dict[str, Any], request: AgentChatRequest) -> dict[str, Any]:
    primary = str(task_plan.get("primary_task") or "general_agent_chat")
    risk_level = str(task_plan.get("risk_level") or "medium")
    if risk_level not in {"low", "medium", "high"}:
        risk_level = "medium"
    required = {str(item) for item in task_plan.get("required_reviewers") or [] if item}
    text = last_user_message(request)

    if primary in {"continue_current_file", "rewrite"}:
        required.add("patch_safety")
        if risk_level == "medium":
            required.add("grounding")
    if primary in {"planning_reconcile", "consistency_check"}:
        required.add("consistency")
    if primary == "multi_chapter_write":
        risk_level = "high"
        required.update({"grounding", "consistency", "patch_safety"})
    if any(kw in text for kw in ("世界观", "世界设定", "力量体系", "魔法体系", "修炼体系", "势力", "种族")):
        required.update({"grounding", "consistency"})
        if risk_level == "low":
            risk_level = "medium"
    if any(kw in text for kw in ("新人物", "新角色", "新势力", "新设定", "新组织", "新增")):
        required.add("consistency")
        if risk_level == "low":
            risk_level = "medium"
    if risk_level == "high":
        required.update({"grounding", "consistency", "patch_safety"})
    if risk_level == "low" and primary == "general_agent_chat":
        required.discard("patch_safety")
        required.discard("grounding")
    return {**task_plan, "risk_level": risk_level, "required_reviewers": sorted(required)}


def _has_active_file(request: AgentChatRequest) -> bool:
    return bool(request.current_file and request.active_file_content is not None and request.active_file_hash)


def _is_write_like_request(text: str) -> bool:
    return is_continue_request(text) or is_reconcile_request(text) or bool(infer_planning_mode(text)) or is_multi_chapter_request(text)


def _explicit_chapter_target(request: AgentChatRequest) -> str | None:
    text = last_user_message(request)
    requested_no = infer_requested_chapter_no(text)
    if requested_no is None:
        return None
    if not any(keyword in text for keyword in ("续写", "写第", "写 第", "写出第", "撰写第", "生成第", "创作第")):
        return None
    current_no, _ = infer_chapter_no(request.current_file or "", request.active_file_content or "")
    if current_no is None:
        return "clarify_or_unsupported"
    if requested_no != current_no + 1:
        return "clarify_or_unsupported"
    return "multi_chapter_write"


def _explicit_chapter_summary(request: AgentChatRequest) -> str:
    text = last_user_message(request)
    requested_no = infer_requested_chapter_no(text)
    current_no, _ = infer_chapter_no(request.current_file or "", request.active_file_content or "")
    if current_no is None:
        return "我检测到你要写指定章节，但当前文件无法推断章节号。请打开目标章节的前一章正文后再试。"
    if requested_no is not None and requested_no != current_no + 1:
        return f"我检测到你要写第{requested_no:03d}章，但当前打开的是第{current_no:03d}章。请先打开第{requested_no - 1:03d}章，或改为继续写当前章节。"
    return default_plan_summary("clarify_or_unsupported", None)


def _is_next_chapter_request(text: str) -> bool:
    if is_reconcile_request(text) or infer_planning_mode(text):
        return False
    return any(keyword in text for keyword in ("写下一章", "写下章", "下一章", "生成下一章", "续写下一章"))


def _agent_response_with_system_plan(
    request: AgentChatRequest,
    response: AgentChatResponse,
    retrieval_context: RetrieveContextResponse | None,
    plan: dict[str, Any],
) -> AgentChatResponse:
    summary = str(plan.get("summary") or default_plan_summary(plan.get("target_workflow", ""), plan.get("planning_mode")))
    message = response.assistant_message.strip()
    if summary and message and not message.startswith(summary):
        message = f"{summary}\n\n{message}"
    elif summary and not message:
        message = summary
    return response.model_copy(
        update={
            "trace_id": request.request_id,
            "conversation_id": request.conversation_id or request.request_id,
            "assistant_message": message,
            "retrieval_context": response.retrieval_context or retrieval_context,
        }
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
