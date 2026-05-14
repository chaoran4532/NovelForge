from typing import Any, Literal, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from novel_forge_server.agent import (
    build_agent_messages,
    build_agent_route_messages,
    last_user_message,
    parse_agent_response,
    parse_agent_route_response,
)
from novel_forge_server.planning_workflow import run_planning_expand_workflow, run_planning_reconcile_workflow
from novel_forge_server.schemas import (
    AgentChatRequest,
    AgentChatResponse,
    AgentFileAction,
    AgentRouteResponse,
    PlanningExpandMode,
    PlanningExpandRequest,
    PlanningReconcileRequest,
    RetrieveContextRequest,
    RetrieveContextResponse,
    TokenUsage,
)

from .runtime import error_payload, load_json_object, provider_result_payload, route_on_error, workflow_trace_base
from .typing import WorkflowRuntime


OrchestratorTarget = Literal[
    "planning_expand",
    "planning_reconcile",
    "continue_current_file",
    "general_agent_chat",
    "clarify_or_unsupported",
]


ORCHESTRATOR_SYSTEM_PROMPT = """你是 NovelForge 的 Agent Orchestrator。
你只负责理解用户请求、选择受控执行路径、输出简短计划 JSON；不要生成正文、不要生成文件 actions。

只输出 JSON 对象，不要输出 Markdown 代码块。

JSON schema:
{
  "target_workflow": "planning_expand | planning_reconcile | continue_current_file | general_agent_chat | clarify_or_unsupported",
  "planning_mode": "chapter_to_scene_list | scene_list_to_beats | null",
  "user_prompt": "转发给目标 workflow 的补充要求",
  "summary": "一句中文计划摘要",
  "confidence": 0.0,
  "warnings": []
}

路由规则：
- 用户要求拆场景、生成场景列表、把章节目标细化成场景，或输入 /expand scenes，选择 planning_expand + chapter_to_scene_list。
- 用户要求拆 beat、生成节拍、把场景列表细化成 beat，或输入 /expand beats，选择 planning_expand + scene_list_to_beats。
- 用户要求对齐规划、反向更新规划、检查正文是否偏离规划、同步正文变化到规划，或输入 /reconcile，选择 planning_reconcile。
- 用户要求继续写、续写、往当前章节后面写，选择 continue_current_file。
- 普通问答、整理设定、创建文件、自由文件操作、无法明确归入受控规划/续写的请求，选择 general_agent_chat。
- 需要写入但没有当前文件时，选择 clarify_or_unsupported。
"""


class AgentRouteState(TypedDict, total=False):
    request: AgentChatRequest
    runtime: WorkflowRuntime
    prompt: list[dict[str, str]]
    provider_result: Any
    response: AgentRouteResponse
    error: Exception


class AgentChatState(TypedDict, total=False):
    request: AgentChatRequest
    runtime: WorkflowRuntime
    route: Literal["agent_chat"]
    retrieval_request: RetrieveContextRequest
    retrieval_context: RetrieveContextResponse
    prompt: list[dict[str, str]]
    provider_result: Any
    response: AgentChatResponse
    error: Exception


class AgentOrchestratorState(TypedDict, total=False):
    request: AgentChatRequest
    runtime: WorkflowRuntime
    planner_prompt: list[dict[str, str]]
    planner_result: Any
    plan: dict[str, Any]
    retrieval_request: RetrieveContextRequest
    retrieval_context: RetrieveContextResponse
    executor_response: AgentChatResponse
    executor_trace_id: str | None
    executor_trace: dict[str, Any] | None
    executor_provider_result: Any
    response: AgentChatResponse
    error: Exception


async def run_agent_route_graph(
    request: AgentChatRequest,
    *,
    runtime: WorkflowRuntime,
) -> AgentRouteResponse:
    graph = build_agent_route_state_graph()
    final_state = await graph.ainvoke({"request": request, "runtime": runtime})
    return final_state["response"]


async def run_agent_chat_graph(
    request: AgentChatRequest,
    *,
    runtime: WorkflowRuntime,
) -> AgentChatResponse:
    graph = build_agent_chat_state_graph()
    final_state = await graph.ainvoke({"request": request, "runtime": runtime})
    return final_state["response"]


async def run_agent_orchestrator_graph(
    request: AgentChatRequest,
    *,
    runtime: WorkflowRuntime,
) -> AgentChatResponse:
    graph = build_agent_orchestrator_state_graph()
    final_state = await graph.ainvoke({"request": request, "runtime": runtime})
    return final_state["response"]


def build_agent_orchestrator_state_graph():
    builder = StateGraph(AgentOrchestratorState)
    builder.add_node("request_intake", orchestrator_request_intake_node)
    builder.add_node("planner", orchestrator_planner_node)
    builder.add_node("retrieve_context", orchestrator_retrieve_context_node)
    builder.add_node("execute_route", orchestrator_execute_route_node)
    builder.add_node("response_builder", orchestrator_response_builder_node)
    builder.add_node("save_trace", orchestrator_save_trace_node)
    builder.add_node("error_response", orchestrator_error_response_node)

    builder.add_edge(START, "request_intake")
    builder.add_conditional_edges(
        "request_intake",
        lambda state: route_on_error(state, "planner"),
        {"planner": "planner", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "planner",
        lambda state: route_on_error(state, "retrieve_context"),
        {"retrieve_context": "retrieve_context", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "retrieve_context",
        lambda state: route_on_error(state, "execute_route"),
        {"execute_route": "execute_route", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "execute_route",
        lambda state: route_on_error(state, "response_builder"),
        {"response_builder": "response_builder", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "response_builder",
        lambda state: route_on_error(state, "save_trace"),
        {"save_trace": "save_trace", "error_response": "error_response"},
    )
    builder.add_edge("save_trace", END)
    builder.add_edge("error_response", END)
    return builder.compile(name="AgentOrchestratorGraph")


def build_agent_route_state_graph():
    builder = StateGraph(AgentRouteState)
    builder.add_node("prompt_builder", agent_route_prompt_builder_node)
    builder.add_node("provider", agent_route_provider_node)
    builder.add_node("response_parser", agent_route_response_parser_node)
    builder.add_node("save_trace", agent_route_save_trace_node)
    builder.add_node("error_response", agent_route_error_response_node)

    builder.add_edge(START, "prompt_builder")
    builder.add_conditional_edges(
        "prompt_builder",
        lambda state: route_on_error(state, "provider"),
        {"provider": "provider", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "provider",
        lambda state: route_on_error(state, "response_parser"),
        {"response_parser": "response_parser", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "response_parser",
        lambda state: route_on_error(state, "save_trace"),
        {"save_trace": "save_trace", "error_response": "error_response"},
    )
    builder.add_edge("save_trace", END)
    builder.add_edge("error_response", END)
    return builder.compile(name="AgentRouterGraph")


def build_agent_chat_state_graph():
    builder = StateGraph(AgentChatState)
    builder.add_node("request_planner", agent_chat_request_planner_node)
    builder.add_node("retrieve_context", agent_chat_retrieve_context_node)
    builder.add_node("prompt_builder", agent_chat_prompt_builder_node)
    builder.add_node("provider", agent_chat_provider_node)
    builder.add_node("response_parser", agent_chat_response_parser_node)
    builder.add_node("save_trace", agent_chat_save_trace_node)
    builder.add_node("error_response", agent_chat_error_response_node)

    builder.add_edge(START, "request_planner")
    builder.add_conditional_edges(
        "request_planner",
        lambda state: route_on_error(state, "retrieve_context"),
        {"retrieve_context": "retrieve_context", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "retrieve_context",
        lambda state: route_on_error(state, "prompt_builder"),
        {"prompt_builder": "prompt_builder", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "prompt_builder",
        lambda state: route_on_error(state, "provider"),
        {"provider": "provider", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "provider",
        lambda state: route_on_error(state, "response_parser"),
        {"response_parser": "response_parser", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "response_parser",
        lambda state: route_on_error(state, "save_trace"),
        {"save_trace": "save_trace", "error_response": "error_response"},
    )
    builder.add_edge("save_trace", END)
    builder.add_edge("error_response", END)
    return builder.compile(name="AgentChatGraph")


def orchestrator_request_intake_node(state: AgentOrchestratorState) -> dict[str, Any]:
    request = state["request"]
    try:
        planner_prompt = build_orchestrator_planner_messages(request)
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
    except Exception as exc:
        return {"error": exc}
    return {
        "planner_prompt": planner_prompt,
        "retrieval_request": retrieval_request,
    }


async def orchestrator_planner_node(state: AgentOrchestratorState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["request"]
    try:
        planner_result = await runtime.provider.generate(
            state["planner_prompt"],
            model=runtime.model,
            max_output_tokens=min(request.max_output_tokens or runtime.max_output_tokens, 1000),
            temperature=0,
        )
        plan = parse_orchestrator_plan(
            planner_result.text,
            request,
            token_usage=planner_result.token_usage,
        )
    except Exception as exc:
        return {"error": exc}
    return {
        "planner_result": planner_result,
        "plan": plan,
    }


async def orchestrator_retrieve_context_node(state: AgentOrchestratorState) -> dict[str, Any]:
    try:
        retrieval_context = await state["runtime"].retriever.retrieve(state["retrieval_request"])
    except Exception as exc:
        return {"error": exc}
    return {"retrieval_context": retrieval_context}


async def orchestrator_execute_route_node(state: AgentOrchestratorState) -> dict[str, Any]:
    target = state["plan"]["target_workflow"]
    if target == "planning_expand":
        return await execute_planning_expand(state)
    if target == "planning_reconcile":
        return await execute_planning_reconcile(state)
    if target == "continue_current_file":
        return await execute_continue_current_file(state)
    if target == "clarify_or_unsupported":
        return {"executor_response": build_clarify_response(state)}
    return await execute_general_agent_chat(state)


def orchestrator_response_builder_node(state: AgentOrchestratorState) -> dict[str, Any]:
    try:
        request = state["request"]
        executor_response = state["executor_response"]
        plan = state["plan"]
        response = executor_response.model_copy(
            update={
                "trace_id": request.request_id,
                "assistant_message": with_plan_summary(
                    executor_response.assistant_message,
                    plan,
                ),
                "warnings": dedupe_preserve_order(
                    [
                        *string_list(plan.get("warnings")),
                        *executor_response.warnings,
                        *state["retrieval_context"].warnings,
                    ]
                ),
                "token_usage": combine_token_usage(
                    state.get("planner_result"),
                    state.get("executor_provider_result"),
                    executor_response.token_usage,
                ),
                "retrieval_context": executor_response.retrieval_context or state["retrieval_context"],
            }
        )
    except Exception as exc:
        return {"error": exc}
    return {"response": response}


def orchestrator_save_trace_node(state: AgentOrchestratorState) -> dict[str, Any]:
    state["runtime"].trace_store.save(build_orchestrator_success_trace_payload(state), trace_id=state["request"].request_id)
    return {"response": state["response"]}


def orchestrator_error_response_node(state: AgentOrchestratorState) -> dict[str, Any]:
    request = state["request"]
    error = state.get("error") or RuntimeError("AgentOrchestratorGraph failed.")
    retrieval_context = state.get("retrieval_context")
    response = AgentChatResponse(
        status="error",
        conversation_id=request.conversation_id or request.request_id,
        assistant_message="Agent Orchestrator 请求失败，没有生成文件操作。",
        actions=[],
        proposal_suggestions=[],
        warnings=[str(error), *(retrieval_context.warnings if retrieval_context else [])],
        trace_id=request.request_id,
        retrieval_context=retrieval_context,
    )
    state["runtime"].trace_store.save(
        {
            **build_orchestrator_trace_payload(state),
            "error": error_payload(error),
            "response": response.model_dump(),
        },
        trace_id=request.request_id,
    )
    return {"response": response}


def agent_route_prompt_builder_node(state: AgentRouteState) -> dict[str, Any]:
    try:
        return {"prompt": build_agent_route_messages(state["request"])}
    except Exception as exc:
        return {"error": exc}


async def agent_route_provider_node(state: AgentRouteState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["request"]
    try:
        provider_result = await runtime.provider.generate(
            state["prompt"],
            model=runtime.model,
            max_output_tokens=min(request.max_output_tokens or runtime.max_output_tokens, 1000),
            temperature=0,
        )
    except Exception as exc:
        return {"error": exc}
    return {"provider_result": provider_result}


def agent_route_response_parser_node(state: AgentRouteState) -> dict[str, Any]:
    try:
        response = parse_agent_route_response(
            state["provider_result"].text,
            token_usage=state["provider_result"].token_usage,
            trace_id=state["request"].request_id,
        )
    except Exception as exc:
        return {"error": exc}
    return {"response": response}


def agent_route_save_trace_node(state: AgentRouteState) -> dict[str, Any]:
    state["runtime"].trace_store.save(build_agent_route_success_trace_payload(state), trace_id=state["request"].request_id)
    return {"response": state["response"]}


def agent_route_error_response_node(state: AgentRouteState) -> dict[str, Any]:
    request = state["request"]
    error = state.get("error") or RuntimeError("AgentRouterGraph failed.")
    response = AgentRouteResponse(
        status="partial_success",
        route="agent_chat",
        planning_mode=None,
        user_prompt="",
        confidence=None,
        reason="Route planner failed; falling back to Agent Chat.",
        warnings=[str(error)],
        trace_id=request.request_id,
    )
    state["runtime"].trace_store.save(
        {
            **build_agent_route_trace_payload(state),
            "error": error_payload(error),
            "response": response.model_dump(),
        },
        trace_id=request.request_id,
    )
    return {"response": response}


def agent_chat_request_planner_node(state: AgentChatState) -> dict[str, Any]:
    request = state["request"]
    try:
        return {
            "route": "agent_chat",
            "retrieval_request": RetrieveContextRequest(
                request_id=request.request_id,
                query=last_user_message(request),
                current_file=request.current_file,
                selection=request.selection,
                nearby_text=request.nearby_text,
                limit=12,
                max_context_chars=10000,
                include_debug=True,
            ),
        }
    except Exception as exc:
        return {"error": exc}


async def agent_chat_retrieve_context_node(state: AgentChatState) -> dict[str, Any]:
    try:
        retrieval_context = await state["runtime"].retriever.retrieve(state["retrieval_request"])
    except Exception as exc:
        return {"error": exc}
    return {"retrieval_context": retrieval_context}


def agent_chat_prompt_builder_node(state: AgentChatState) -> dict[str, Any]:
    try:
        return {"prompt": build_agent_messages(state["request"], state["retrieval_context"])}
    except Exception as exc:
        return {"error": exc}


async def agent_chat_provider_node(state: AgentChatState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["request"]
    try:
        provider_result = await runtime.provider.generate(
            state["prompt"],
            model=runtime.model,
            max_output_tokens=max(request.max_output_tokens or runtime.max_output_tokens, 6000),
            temperature=0.2,
        )
    except Exception as exc:
        return {"error": exc}
    return {"provider_result": provider_result}


def agent_chat_response_parser_node(state: AgentChatState) -> dict[str, Any]:
    try:
        response = parse_agent_response(
            state["request"],
            state["provider_result"].text,
            token_usage=state["provider_result"].token_usage,
            trace_id=state["request"].request_id,
        )
        response = response.model_copy(update={"retrieval_context": state["retrieval_context"]})
    except Exception as exc:
        return {"error": exc}
    return {"response": response}


def agent_chat_save_trace_node(state: AgentChatState) -> dict[str, Any]:
    state["runtime"].trace_store.save(build_agent_chat_success_trace_payload(state), trace_id=state["request"].request_id)
    return {"response": state["response"]}


def agent_chat_error_response_node(state: AgentChatState) -> dict[str, Any]:
    request = state["request"]
    error = state.get("error") or RuntimeError("AgentChatGraph failed.")
    retrieval_context = state.get("retrieval_context")
    response = AgentChatResponse(
        status="error",
        conversation_id=request.conversation_id or request.request_id,
        assistant_message="Agent 请求失败，没有生成文件操作。",
        actions=[],
        proposal_suggestions=[],
        warnings=[str(error)],
        trace_id=request.request_id,
        retrieval_context=retrieval_context,
    )
    state["runtime"].trace_store.save(
        {
            **build_agent_chat_trace_payload(state),
            "error": error_payload(error),
            "response": response.model_dump(),
        },
        trace_id=request.request_id,
    )
    return {"response": response}


def build_orchestrator_planner_messages(request: AgentChatRequest) -> list[dict[str, str]]:
    latest_user = last_user_message(request)
    visible_files = "\n".join(f"- {path}" for path in request.vault_files[:200]) or "(未提供)"
    current_excerpt = (request.active_file_content or "")[:2600]
    content = f"""最后一条用户消息：
{latest_user or "(无)"}

当前文件：{request.current_file or "(无)"}

当前文件摘录：
--- current file excerpt
{current_excerpt or "(未提供)"}
--- end current file excerpt

当前选区文本：
{request.selection or "(无)"}

光标附近正文：
{request.nearby_text or "(未提供)"}

当前 vault 文件列表：
{visible_files}

请判断本次应选择哪个受控 workflow。"""
    return [
        {"role": "system", "content": ORCHESTRATOR_SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


def parse_orchestrator_plan(
    raw_text: str,
    request: AgentChatRequest,
    *,
    token_usage: dict,
) -> dict[str, Any]:
    payload = load_json_object(raw_text)
    warnings: list[str] = []
    if payload is None:
        return fallback_orchestrator_plan(
            request,
            warnings=["Orchestrator planner returned invalid JSON; falling back to Agent Chat."],
            raw=raw_text,
            token_usage=token_usage,
        )

    target = payload.get("target_workflow")
    if target not in {
        "planning_expand",
        "planning_reconcile",
        "continue_current_file",
        "general_agent_chat",
        "clarify_or_unsupported",
    }:
        warnings.append(f"Unsupported orchestrator target_workflow: {target}")
        target = "general_agent_chat"

    planning_mode = payload.get("planning_mode")
    if planning_mode not in {"chapter_to_scene_list", "scene_list_to_beats"}:
        planning_mode = None
    if target == "planning_expand" and planning_mode is None:
        inferred = infer_planning_mode(last_user_message(request))
        if inferred:
            planning_mode = inferred
        else:
            warnings.append("Planning expand target did not include a supported planning_mode; falling back to Agent Chat.")
            target = "general_agent_chat"

    confidence = payload.get("confidence")
    if not isinstance(confidence, int | float):
        confidence = None
    if confidence is not None:
        confidence = max(0.0, min(1.0, float(confidence)))
    if confidence is not None and confidence < 0.55 and target not in {"general_agent_chat", "clarify_or_unsupported"}:
        warnings.append("Orchestrator planner confidence was low; falling back to Agent Chat.")
        target = "general_agent_chat"
        planning_mode = None

    if target in {"planning_expand", "planning_reconcile", "continue_current_file"} and not (
        request.current_file and request.active_file_content is not None and request.active_file_hash
    ):
        warnings.append("Selected workflow needs an active Markdown file; asking the user for context.")
        target = "clarify_or_unsupported"
        planning_mode = None

    warnings.extend(string_list(payload.get("warnings")))
    summary = str(payload.get("summary") or default_plan_summary(target, planning_mode))
    return {
        "target_workflow": target,
        "planning_mode": planning_mode,
        "user_prompt": str(payload.get("user_prompt") or last_user_message(request)),
        "summary": summary,
        "confidence": confidence,
        "warnings": dedupe_preserve_order(warnings),
        "raw": payload,
        "token_usage": token_usage,
    }


def fallback_orchestrator_plan(
    request: AgentChatRequest,
    *,
    warnings: list[str],
    raw: str,
    token_usage: dict,
) -> dict[str, Any]:
    text = last_user_message(request)
    target: OrchestratorTarget = "general_agent_chat"
    planning_mode = None
    if is_continue_request(text):
        target = "continue_current_file"
    if is_reconcile_request(text):
        target = "planning_reconcile"
    inferred_mode = infer_planning_mode(text)
    if inferred_mode:
        target = "planning_expand"
        planning_mode = inferred_mode
    if target in {"planning_expand", "planning_reconcile", "continue_current_file"} and not (
        request.current_file and request.active_file_content is not None and request.active_file_hash
    ):
        target = "clarify_or_unsupported"
    return {
        "target_workflow": target,
        "planning_mode": planning_mode,
        "user_prompt": text,
        "summary": default_plan_summary(target, planning_mode),
        "confidence": None,
        "warnings": warnings,
        "raw": raw,
        "token_usage": token_usage,
    }


async def execute_planning_expand(state: AgentOrchestratorState) -> dict[str, Any]:
    request = state["request"]
    plan = state["plan"]
    child_request = PlanningExpandRequest(
        request_id=f"{request.request_id}-planning-expand",
        mode=plan["planning_mode"],
        current_file=request.current_file or "",
        current_file_content=request.active_file_content or "",
        current_file_hash=request.active_file_hash or "",
        user_prompt=plan.get("user_prompt") or "",
        nearby_text=request.nearby_text or (request.active_file_content or "")[-1200:],
        vault_files=request.vault_files,
        max_output_tokens=request.max_output_tokens,
    )
    planning_response = await run_planning_expand_workflow(
        child_request,
        provider=state["runtime"].provider,
        retriever=state["runtime"].retriever,
        model=state["runtime"].model,
        max_output_tokens=state["runtime"].max_output_tokens,
        trace_store=state["runtime"].trace_store,
    )
    return {
        "executor_response": agent_response_from_planning_response(request, planning_response),
        "executor_trace_id": planning_response.trace_id,
        "executor_trace": state["runtime"].trace_store.get(planning_response.trace_id) if planning_response.trace_id else None,
    }


async def execute_planning_reconcile(state: AgentOrchestratorState) -> dict[str, Any]:
    request = state["request"]
    plan = state["plan"]
    child_request = PlanningReconcileRequest(
        request_id=f"{request.request_id}-planning-reconcile",
        current_file=request.current_file or "",
        current_file_content=request.active_file_content or "",
        current_file_hash=request.active_file_hash or "",
        selection=request.selection,
        nearby_text=request.nearby_text or (request.active_file_content or "")[-1200:],
        user_prompt=plan.get("user_prompt") or "",
        vault_files=request.vault_files,
        max_output_tokens=request.max_output_tokens,
    )
    planning_response = await run_planning_reconcile_workflow(
        child_request,
        provider=state["runtime"].provider,
        retriever=state["runtime"].retriever,
        model=state["runtime"].model,
        max_output_tokens=state["runtime"].max_output_tokens,
        trace_store=state["runtime"].trace_store,
    )
    return {
        "executor_response": agent_response_from_planning_response(request, planning_response),
        "executor_trace_id": planning_response.trace_id,
        "executor_trace": state["runtime"].trace_store.get(planning_response.trace_id) if planning_response.trace_id else None,
    }


async def execute_general_agent_chat(state: AgentOrchestratorState) -> dict[str, Any]:
    child_request = state["request"].model_copy(update={"request_id": f"{state['request'].request_id}-general"})
    response = await run_agent_chat_graph(child_request, runtime=state["runtime"])
    return {
        "executor_response": response,
        "executor_trace_id": response.trace_id,
        "executor_trace": state["runtime"].trace_store.get(response.trace_id) if response.trace_id else None,
    }


async def execute_continue_current_file(state: AgentOrchestratorState) -> dict[str, Any]:
    request = state["request"]
    plan = state["plan"]
    if not request.current_file or request.active_file_content is None or not request.active_file_hash:
        return {"executor_response": build_clarify_response(state)}
    prompt = build_continue_current_file_prompt(request, state["retrieval_context"], plan)
    try:
        provider_result = await state["runtime"].provider.generate(
            prompt,
            model=state["runtime"].model,
            max_output_tokens=state["runtime"].max_output_tokens,
            temperature=0.7,
        )
        generated_text = provider_result.text.strip()
    except Exception as exc:
        return {"error": exc}

    warnings: list[str] = []
    if not generated_text:
        warnings.append("Continuation writer returned empty output.")
    old_text = request.active_file_content
    separator = "" if old_text.endswith("\n") else "\n"
    new_text = f"{old_text}{separator}\n{generated_text}\n" if generated_text else old_text
    action = AgentFileAction(
        action_id=str(uuid4()),
        type="modify_file",
        target_path=request.current_file,
        summary="追加续写到当前文件末尾",
        risk="medium",
        base_content_hash=request.active_file_hash,
        old_text=old_text,
        new_text=new_text,
    )
    response = AgentChatResponse(
        status="partial_success" if warnings else "success",
        conversation_id=request.conversation_id or str(uuid4()),
        assistant_message="已生成一段续写，并准备追加到当前文件末尾，请确认下方 Edit 操作。",
        actions=[] if warnings else [action],
        proposal_suggestions=[],
        warnings=warnings,
        trace_id=request.request_id,
        token_usage=token_usage_from_provider_result(provider_result),
        retrieval_context=state["retrieval_context"],
    )
    return {
        "executor_response": response,
        "executor_provider_result": provider_result,
        "executor_trace_id": None,
    }


def build_continue_current_file_prompt(
    request: AgentChatRequest,
    retrieval_context: RetrieveContextResponse,
    plan: dict[str, Any],
) -> list[dict[str, str]]:
    content = f"""任务：根据作者要求续写当前章节。只输出要追加到文件末尾的正文，不要解释，不要输出 Markdown 代码块。

当前文件：{request.current_file}

作者要求：
{plan.get("user_prompt") or last_user_message(request) or "(无)"}

当前文件全文：
--- current file
{request.active_file_content or ""}
--- end current file

RAG / planning context：
{retrieval_context.packed_context or "(未检索到)"}

输出要求：
- 只输出正文。
- 不要说“以下是续写”。
- 不要重复当前文件全文。"""
    return [
        {"role": "system", "content": "你是网文正文续写器，只输出可直接追加的中文正文。"},
        {"role": "user", "content": content},
    ]


def build_clarify_response(state: AgentOrchestratorState) -> AgentChatResponse:
    request = state["request"]
    plan = state.get("plan", {})
    return AgentChatResponse(
        status="partial_success",
        conversation_id=request.conversation_id or str(uuid4()),
        assistant_message=str(
            plan.get("summary")
            or "我需要更多上下文才能安全执行这个请求。请打开目标 Markdown 文件，或把需要处理的文本复制到聊天窗口。"
        ),
        actions=[],
        proposal_suggestions=[],
        warnings=string_list(plan.get("warnings")),
        trace_id=request.request_id,
        retrieval_context=state.get("retrieval_context"),
    )


def agent_response_from_planning_response(request: AgentChatRequest, planning_response) -> AgentChatResponse:
    return AgentChatResponse(
        status=planning_response.status,
        conversation_id=request.conversation_id or str(uuid4()),
        assistant_message=planning_response.assistant_message,
        actions=planning_response.actions,
        proposal_suggestions=planning_response.proposal_suggestions,
        warnings=planning_response.warnings,
        trace_id=request.request_id,
        token_usage=planning_response.token_usage,
        retrieval_context=planning_response.retrieval_context,
    )


def build_orchestrator_trace_payload(state: AgentOrchestratorState) -> dict[str, Any]:
    runtime = state["runtime"]
    retrieval_request = state.get("retrieval_request")
    retrieval_context = state.get("retrieval_context")
    plan = state.get("plan") or {}
    return {
        **workflow_trace_base(
            graph="AgentOrchestratorGraph",
            stages=[
                "Request Intake",
                "Planner",
                "Retrieve Context",
                "Execute Route",
                "Response Builder",
                "Trace Payload",
            ],
            request_payload=state["request"].model_dump(),
            model=runtime.model,
            workflow="agent_orchestrator",
        ),
        "planner": {
            "prompt": state.get("planner_prompt", []),
            "result": provider_result_payload(state["planner_result"]) if state.get("planner_result") else None,
            "plan": state.get("plan"),
        },
        "selected_workflow": plan.get("target_workflow"),
        "warnings": dedupe_preserve_order(
            [
                *string_list(plan.get("warnings")),
                *(retrieval_context.warnings if retrieval_context else []),
                *(state["response"].warnings if state.get("response") else []),
            ]
        ),
        "retrieval_request": retrieval_request.model_dump() if retrieval_request else None,
        "retrieval_context": retrieval_context.model_dump() if retrieval_context else None,
        "executor": {
            "trace_id": state.get("executor_trace_id"),
            "trace": state.get("executor_trace"),
            "provider_result": provider_result_payload(state["executor_provider_result"])
            if state.get("executor_provider_result")
            else None,
            "response": state.get("executor_response").model_dump() if state.get("executor_response") else None,
        },
    }


def build_orchestrator_success_trace_payload(state: AgentOrchestratorState) -> dict[str, Any]:
    return {
        **build_orchestrator_trace_payload(state),
        "response": state["response"].model_dump(),
    }


def infer_planning_mode(text: str) -> PlanningExpandMode | None:
    lower = text.lower()
    if "/expand scenes" in lower or "拆成场景" in text or "场景列表" in text or "细化成场景" in text:
        return "chapter_to_scene_list"
    if "/expand beats" in lower or "拆 beat" in lower or "拆成 beat" in lower or "拆成节拍" in text or "细化成 beat" in lower:
        return "scene_list_to_beats"
    return None


def is_reconcile_request(text: str) -> bool:
    lower = text.lower()
    return any(
        keyword in lower
        for keyword in (
            "/reconcile",
            "反向同步",
            "同步规划",
            "对齐规划",
            "偏离规划",
            "reconcile",
        )
    )


def is_continue_request(text: str) -> bool:
    return any(keyword in text for keyword in ("继续写", "续写", "往后写", "接着写", "继续当前章节"))


def default_plan_summary(target: str, planning_mode: str | None) -> str:
    if target == "planning_expand" and planning_mode == "chapter_to_scene_list":
        return "我识别为章节目标拆场景列表，将进入受控规划扩展流程。"
    if target == "planning_expand" and planning_mode == "scene_list_to_beats":
        return "我识别为场景列表拆 beat，将进入受控规划扩展流程。"
    if target == "planning_reconcile":
        return "我识别为正文与规划反向对齐，将进入规划 reconcile 流程。"
    if target == "continue_current_file":
        return "我识别为章节续写，将基于当前文件末尾追加一段正文。"
    if target == "clarify_or_unsupported":
        return "我需要更多上下文才能安全执行这个请求。"
    return "我识别为普通 Agent Chat 请求，将结合上下文生成回复或待授权文件操作。"


def with_plan_summary(message: str, plan: dict[str, Any]) -> str:
    summary = str(plan.get("summary") or default_plan_summary(plan.get("target_workflow", ""), plan.get("planning_mode")))
    message = message.strip()
    if not message:
        return summary
    return f"{summary}\n\n{message}"


def token_usage_from_provider_result(result) -> TokenUsage:
    usage = result.token_usage
    return TokenUsage(
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        total_tokens=usage.get("total_tokens"),
        raw=usage,
    )


def combine_token_usage(planner_result, executor_result, executor_usage: TokenUsage) -> TokenUsage:
    raw: dict[str, Any] = {}
    usages: list[dict[str, Any]] = []
    if planner_result is not None:
        raw["planner"] = planner_result.token_usage
        usages.append(planner_result.token_usage)
    if executor_result is not None:
        raw["executor"] = executor_result.token_usage
        usages.append(executor_result.token_usage)
    if executor_usage.raw:
        raw["executor_response"] = executor_usage.raw
        if isinstance(executor_usage.raw, dict):
            usages.append(executor_usage.raw)

    def add(key: str) -> int | None:
        values = [usage.get(key) for usage in usages if isinstance(usage, dict)]
        ints = [value for value in values if isinstance(value, int)]
        return sum(ints) if ints else None

    return TokenUsage(
        prompt_tokens=add("prompt_tokens"),
        completion_tokens=add("completion_tokens"),
        total_tokens=add("total_tokens"),
        raw=raw or None,
    )


def string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item]


def dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            output.append(item)
    return output


def build_agent_route_trace_payload(state: AgentRouteState) -> dict[str, Any]:
    runtime = state["runtime"]
    return {
        **workflow_trace_base(
            graph="AgentRouterGraph",
            stages=["Prompt Builder", "Provider", "Response Parser", "Trace Payload"],
            request_payload=state["request"].model_dump(),
            model=runtime.model,
            workflow="agent_route",
        ),
        "prompt": state.get("prompt", []),
    }


def build_agent_route_success_trace_payload(state: AgentRouteState) -> dict[str, Any]:
    return {
        **build_agent_route_trace_payload(state),
        "provider_result": provider_result_payload(state["provider_result"]),
        "response": state["response"].model_dump(),
    }


def build_agent_chat_trace_payload(state: AgentChatState) -> dict[str, Any]:
    runtime = state["runtime"]
    retrieval_context = state.get("retrieval_context")
    retrieval_request = state.get("retrieval_request")
    return {
        **workflow_trace_base(
            graph="AgentChatGraph",
            stages=[
                "Request Planner",
                "Retrieve Context",
                "Prompt Builder",
                "Provider",
                "Response Parser",
                "Trace Payload",
            ],
            request_payload=state["request"].model_dump(),
            model=runtime.model,
            workflow="agent_chat",
        ),
        "route": state.get("route", "agent_chat"),
        "retrieval_request": retrieval_request.model_dump() if retrieval_request else None,
        "retrieval_context": retrieval_context.model_dump() if retrieval_context else None,
        "prompt": state.get("prompt", []),
    }


def build_agent_chat_success_trace_payload(state: AgentChatState) -> dict[str, Any]:
    return {
        **build_agent_chat_trace_payload(state),
        "provider_result": provider_result_payload(state["provider_result"], include_text=True),
        "persisted_proposals": [],
        "response": state["response"].model_dump(),
    }
