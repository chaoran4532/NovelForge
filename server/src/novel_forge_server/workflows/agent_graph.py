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
from novel_forge_server.continue_writing import run_continue_writing_graph
from novel_forge_server.planning_workflow import run_planning_expand_workflow, run_planning_reconcile_workflow
from novel_forge_server.schemas import (
    AgentChatRequest,
    AgentChatResponse,
    AgentFileAction,
    AgentRouteResponse,
    CursorPosition,
    GenerationRequest,
    GenerationResponse,
    PlanningExpandMode,
    PlanningExpandRequest,
    PlanningReconcileRequest,
    RetrieveContextRequest,
    RetrieveContextResponse,
    TokenUsage,
    WritePolicy,
)

from .agent_tools import (
    CONTROLLED_TOOL_NAMES,
    build_budget_state,
    build_chapter_file_action,
    budget_exceeded,
    increment_budget,
    infer_chapter_no,
    infer_next_chapter_plan,
    infer_requested_chapter_no,
    observation_payload,
)
from .context_policy import ContextPolicyResult, run_context_policy
from .evidence_pack import build_evidence_pack
from .evidence_pack import EvidencePack
from .runtime import error_payload, load_json_object, provider_result_payload, route_on_error, workflow_trace_base
from .typing import WorkflowRuntime
from .writing_agents import (
    build_patch_safety_report,
    build_review_payload,
    coordinate_reviews,
    run_parallel_reviewers,
    run_writer_agent,
)


OrchestratorTarget = Literal[
    "planning_expand",
    "planning_reconcile",
    "continue_current_file",
    "general_agent_chat",
    "multi_chapter_write",
    "clarify_or_unsupported",
]


ORCHESTRATOR_SYSTEM_PROMPT = """你是 NovelForge 的 Agent Orchestrator。
你只负责理解用户请求、选择受控执行路径、评估风险、输出计划 JSON；不要生成正文、不要生成文件 actions。

只输出 JSON 对象，不要输出 Markdown 代码块。

JSON schema（新 task_plan 格式，推荐）:
{
  "task_plan": {
    "primary_task": "planning_expand | planning_reconcile | continue_current_file | general_agent_chat | multi_chapter_write | clarify_or_unsupported",
    "goal": "用户目标",
    "subtasks": [],
    "allowed_tools": ["retrieve_context", "build_evidence_pack", "write_chapter", "review_and_coordinate", "patch_safety", "build_file_action", "finish"],
    "risk_level": "low | medium | high",
    "budget": {
      "max_steps": 18,
      "max_model_calls": 18,
      "max_tool_calls": 16,
      "max_chapters": 3,
      "max_retry_per_chapter": 1,
      "max_model_calls_per_chapter": 6
    },
    "required_reviewers": ["grounding", "consistency", "patch_safety"],
    "write_mode": "append | replace | create | none"
  },
  "planning_mode": "chapter_to_scene_list | scene_list_to_beats | null",
  "user_prompt": "转发给目标 workflow 的补充要求",
  "summary": "一句中文计划摘要",
  "confidence": 0.0,
  "warnings": []
}

兼容模式：也可以只用 target_workflow 字段（旧格式），后台会自动推导 task_plan。

risk_level 判定：
- low: 纯问答、查询、不涉及文件写入或设定变更。
- medium: 需要写入文件但变更范围可控（续写、改写）。
- high: 引入新实体、核心人物/世界观变更、批量创建规划文件。

路由规则：
- 用户要求拆场景、生成场景列表、把章节目标细化成场景，或输入 /expand scenes → primary_task=planning_expand + planning_mode=chapter_to_scene_list。
- 用户要求拆 beat、生成节拍、把场景列表细化成 beat，或输入 /expand beats → primary_task=planning_expand + planning_mode=scene_list_to_beats。
- 用户要求对齐规划、反向更新规划、检查正文是否偏离规划、同步正文变化到规划，或输入 /reconcile → primary_task=planning_reconcile。
- 用户要求连续写两三章、写更多章节、生成后面几章、下一批章节 → primary_task=multi_chapter_write。
- 用户要求续写/写“第 N 章”，且 N 是当前章节的下一章 → primary_task=multi_chapter_write，max_chapters=1。
- 用户要求续写/写“第 N 章”，但 N 不是当前章节的下一章 → primary_task=clarify_or_unsupported。
- 用户要求继续写、续写、往当前章节后面写 → primary_task=continue_current_file。
- 普通问答、整理设定、创建文件、自由文件操作、无法明确归入受控规划/续写的请求 → primary_task=general_agent_chat。
- 需要写入但没有当前文件时 → primary_task=clarify_or_unsupported。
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
    context_policy_result: ContextPolicyResult
    evidence_pack: EvidencePack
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
    context_policy_result: ContextPolicyResult
    evidence_pack: EvidencePack
    pending_tool_call: dict[str, Any]
    tool_result: dict[str, Any]
    agent_loop_steps: list[dict[str, Any]]
    observations: list[dict[str, Any]]
    accumulated_actions: list[AgentFileAction]
    accumulated_proposals: list[Any]
    accumulated_warnings: list[str]
    budget_state: dict[str, int]
    chapter_plan: list[dict[str, Any]]
    current_chapter_index: int
    current_retrieval_context: RetrieveContextResponse
    current_context_policy_result: ContextPolicyResult
    current_evidence_pack_obj: EvidencePack
    current_evidence_pack: dict[str, Any]
    current_chapter_draft: dict[str, Any]
    current_chapter_review: dict[str, Any]
    current_patch_safety: dict[str, Any]
    current_chapter_run: dict[str, Any]
    multi_agent_chapter_runs: list[dict[str, Any]]
    previous_chapter_summary: str
    final_agent_message: str
    final_status: Literal["success", "error", "partial_success"]
    loop_done: bool
    loop_should_continue: bool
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
    builder.add_node("agent_loop_controller", orchestrator_agent_loop_controller_node)
    builder.add_node("tool_executor", orchestrator_tool_executor_node)
    builder.add_node("observe", orchestrator_observe_node)
    builder.add_node("should_continue", orchestrator_should_continue_node)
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
        lambda state: route_on_error(state, "agent_loop_controller"),
        {"agent_loop_controller": "agent_loop_controller", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "agent_loop_controller",
        route_after_agent_loop_controller,
        {
            "tool_executor": "tool_executor",
            "response_builder": "response_builder",
            "error_response": "error_response",
        },
    )
    builder.add_conditional_edges(
        "tool_executor",
        lambda state: route_on_error(state, "observe"),
        {"observe": "observe", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "observe",
        lambda state: route_on_error(state, "should_continue"),
        {"should_continue": "should_continue", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "should_continue",
        route_after_should_continue,
        {
            "agent_loop_controller": "agent_loop_controller",
            "response_builder": "response_builder",
            "error_response": "error_response",
        },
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
        context_result = await run_context_policy(
            request=state["request"],
            retriever=state["runtime"].retriever,
            task_type="multi_chapter_write",
            query=state["retrieval_request"].query,
            request_id_suffix="orchestrator-retrieval",
            max_context_chars=state["retrieval_request"].max_context_chars,
            limit=state["retrieval_request"].limit,
        )
        retrieval_context = context_result.retrieval_context
    except Exception as exc:
        return {"error": exc}
    return {
        "retrieval_request": context_result.retrieval_request,
        "retrieval_context": retrieval_context,
        "context_policy_result": context_result,
        "evidence_pack": context_result.evidence_pack,
    }


def orchestrator_agent_loop_controller_node(state: AgentOrchestratorState) -> dict[str, Any]:
    try:
        initialized = initialize_agent_loop_state(state)
        current = {**state, **initialized}
        if current.get("loop_done"):
            return initialized

        target = current["plan"]["target_workflow"]
        observations = current.get("observations") or []
        chapter_plan = current.get("chapter_plan") or []
        current_index = current.get("current_chapter_index", 0)

        if target == "clarify_or_unsupported":
            return {**initialized, "pending_tool_call": {"tool_name": "clarify_or_unsupported", "tool_input": {}}}
        if target in {"planning_expand", "planning_reconcile", "continue_current_file", "general_agent_chat"} and not observations:
            return {**initialized, "pending_tool_call": {"tool_name": target_to_tool_name(target), "tool_input": {}}}
        if target in {"planning_expand", "planning_reconcile", "continue_current_file", "general_agent_chat"}:
            return {**initialized, "loop_done": True}

        if target == "multi_chapter_write":
            if current_index >= len(chapter_plan):
                return {**initialized, "loop_done": True}
            last_tool = observations[-1]["tool_name"] if observations else ""
            chapter = chapter_plan[current_index]
            if not observations or last_tool == "build_file_action":
                if current_index >= len(chapter_plan):
                    return {**initialized, "loop_done": True}
                query = f"{chapter.get('chapter_label')} {chapter.get('user_prompt') or current['plan'].get('user_prompt', '')}"
                return {
                    **initialized,
                    "pending_tool_call": {
                        "tool_name": "retrieve_context",
                        "tool_input": {
                            "query": query,
                            "chapter_index": current_index,
                            "chapter": chapter,
                        },
                    },
                }
            if last_tool == "retrieve_context":
                return {
                    **initialized,
                    "pending_tool_call": {
                        "tool_name": "build_evidence_pack",
                        "tool_input": {"chapter_index": current_index, "chapter": chapter},
                    },
                }
            if last_tool == "build_evidence_pack":
                return {
                    **initialized,
                    "pending_tool_call": {
                        "tool_name": "write_chapter",
                        "tool_input": {"chapter_index": current_index, "chapter": chapter},
                    },
                }
            if last_tool == "write_chapter":
                return {
                    **initialized,
                    "pending_tool_call": {
                        "tool_name": "review_and_coordinate",
                        "tool_input": {"chapter_index": current_index, "chapter": chapter},
                    },
                }
            if last_tool == "review_and_coordinate":
                return {
                    **initialized,
                    "pending_tool_call": {
                        "tool_name": "patch_safety",
                        "tool_input": {"chapter_index": current_index, "chapter": chapter},
                    },
                }
            if last_tool == "patch_safety":
                return {
                    **initialized,
                    "pending_tool_call": {
                        "tool_name": "build_file_action",
                        "tool_input": {"chapter_index": current_index, "chapter": chapter},
                    },
                }

        return {**initialized, "loop_done": True}
    except Exception as exc:
        return {"error": exc}


def initialize_agent_loop_state(state: AgentOrchestratorState) -> dict[str, Any]:
    if state.get("budget_state"):
        return {}
    plan = state["plan"]
    task_plan = plan.get("task_plan") or {}
    budget_state = build_budget_state(task_plan)
    chapter_plan = []
    if plan.get("target_workflow") == "multi_chapter_write":
        chapter_plan = infer_next_chapter_plan(
            state["request"],
            {**task_plan, "goal": plan.get("user_prompt")},
            max_chapters=budget_state.get("max_chapters", 3),
        )
    return {
        "agent_loop_steps": [],
        "observations": [],
        "accumulated_actions": [],
        "accumulated_proposals": [],
        "accumulated_warnings": [],
        "budget_state": budget_state,
        "chapter_plan": chapter_plan,
        "current_chapter_index": 0,
        "multi_agent_chapter_runs": [],
        "previous_chapter_summary": "",
        "final_status": "success",
        "loop_done": False,
        "loop_should_continue": True,
    }


def route_after_agent_loop_controller(state: AgentOrchestratorState) -> str:
    if state.get("error"):
        return "error_response"
    if state.get("loop_done") and not state.get("pending_tool_call"):
        return "response_builder"
    return "tool_executor"


async def orchestrator_tool_executor_node(state: AgentOrchestratorState) -> dict[str, Any]:
    tool_call = state.get("pending_tool_call") or {}
    tool_name = str(tool_call.get("tool_name") or "")
    if tool_name not in CONTROLLED_TOOL_NAMES:
        return {
            "tool_result": {
                "tool_name": tool_name or "unknown",
                "status": "error",
                "warnings": [f"Unsupported agent tool: {tool_name}"],
            }
        }
    budget_warning = budget_exceeded(state["budget_state"], tool_name)
    if budget_warning:
        return {
            "tool_result": {
                "tool_name": tool_name,
                "status": "partial_success",
                "finish": True,
                "warnings": [budget_warning],
            }
        }
    try:
        if tool_name == "clarify_or_unsupported":
            response = build_clarify_response(state)
            return {"tool_result": {"tool_name": tool_name, "status": response.status, "response": response, "finish": True}}
        if tool_name == "agent_chat":
            result = await execute_general_agent_chat(state)
            return {"tool_result": {"tool_name": tool_name, "status": "success", **result, "finish": True}}
        if tool_name == "continue_current_file":
            result = await execute_continue_current_file(state)
            return {"tool_result": {"tool_name": tool_name, "status": "success", **result, "finish": True}}
        if tool_name == "planning_expand":
            result = await execute_planning_expand(state)
            return {"tool_result": {"tool_name": tool_name, "status": "success", **result, "finish": True}}
        if tool_name == "planning_reconcile":
            result = await execute_planning_reconcile(state)
            return {"tool_result": {"tool_name": tool_name, "status": "success", **result, "finish": True}}
        if tool_name == "retrieve_context":
            return await execute_agent_retrieve_context_tool(state)
        if tool_name == "build_evidence_pack":
            return await execute_build_evidence_pack_tool(state)
        if tool_name == "write_chapter":
            return await execute_write_chapter_tool(state)
        if tool_name == "review_and_coordinate":
            return await execute_review_and_coordinate_tool(state)
        if tool_name == "patch_safety":
            return execute_patch_safety_tool(state)
        if tool_name == "build_file_action":
            return execute_build_file_action_tool(state)
        if tool_name == "finish":
            return {"tool_result": {"tool_name": tool_name, "status": "success", "finish": True}}
    except Exception as exc:
        return {"error": exc}
    return {"tool_result": {"tool_name": tool_name, "status": "error", "warnings": [f"Tool was not handled: {tool_name}"]}}


def orchestrator_observe_node(state: AgentOrchestratorState) -> dict[str, Any]:
    try:
        tool_result = state.get("tool_result") or {}
        tool_name = str(tool_result.get("tool_name") or state.get("pending_tool_call", {}).get("tool_name") or "unknown")
        warnings = string_list(tool_result.get("warnings"))
        budget_state = increment_budget(state["budget_state"], tool_name)
        model_calls = tool_result.get("model_calls")
        if isinstance(model_calls, int) and model_calls > 1:
            budget_state["model_calls_used"] = budget_state.get("model_calls_used", 0) + model_calls - 1
        observations = [
            *(state.get("observations") or []),
            {
                "tool_name": tool_name,
                "status": tool_result.get("status", "success"),
                "summary": tool_result.get("summary") or "",
                "warnings": warnings,
            },
        ]
        loop_steps = [
            *(state.get("agent_loop_steps") or []),
            {
                "step_index": len(state.get("agent_loop_steps") or []),
                "tool_name": tool_name,
                "tool_input": observation_payload((state.get("pending_tool_call") or {}).get("tool_input") or {}),
                "observation": observation_payload(tool_result),
                "warnings": warnings,
                "token_usage": tool_result.get("token_usage"),
            },
        ]
        updates: dict[str, Any] = {
            "observations": observations,
            "agent_loop_steps": loop_steps,
            "budget_state": budget_state,
            "pending_tool_call": {},
            "tool_result": {},
            "accumulated_warnings": dedupe_preserve_order([*(state.get("accumulated_warnings") or []), *warnings]),
        }
        response = tool_result.get("executor_response") or tool_result.get("response")
        if response:
            updates.update(
                {
                    "executor_response": response,
                    "executor_trace_id": tool_result.get("executor_trace_id") or getattr(response, "trace_id", None),
                    "executor_trace": tool_result.get("executor_trace"),
                    "loop_done": True,
                }
            )
        if tool_result.get("retrieval_context"):
            updates["current_retrieval_context"] = tool_result["retrieval_context"]
        if tool_result.get("context_policy_result"):
            updates["current_context_policy_result"] = tool_result["context_policy_result"]
        if tool_result.get("evidence_pack_obj"):
            updates["current_evidence_pack_obj"] = tool_result["evidence_pack_obj"]
        if tool_result.get("evidence_pack"):
            evidence_pack = tool_result["evidence_pack"]
            updates["current_evidence_pack"] = evidence_pack
            updates["current_chapter_run"] = merge_chapter_run(
                state.get("current_chapter_run") or {},
                tool_result.get("chapter_run") or {},
            )
        if tool_result.get("chapter_draft"):
            updates["current_chapter_draft"] = tool_result["chapter_draft"]
            updates["current_chapter_run"] = merge_chapter_run(
                updates.get("current_chapter_run") or state.get("current_chapter_run") or {},
                tool_result.get("chapter_run") or {},
            )
            if tool_name not in {"write_chapter", "review_and_coordinate"}:
                updates["accumulated_proposals"] = [
                    *(state.get("accumulated_proposals") or []),
                    *tool_result["chapter_draft"].get("proposal_suggestions", []),
                ]
        if tool_result.get("chapter_review"):
            updates["current_chapter_review"] = tool_result["chapter_review"]
            updates["accumulated_proposals"] = [
                *(updates.get("accumulated_proposals") or state.get("accumulated_proposals") or []),
                *tool_result["chapter_review"].get("proposal_suggestions", []),
            ]
            if tool_result["chapter_review"].get("status") in {"warning", "fail"}:
                updates["final_status"] = "partial_success"
            updates["current_chapter_run"] = merge_chapter_run(
                updates.get("current_chapter_run") or state.get("current_chapter_run") or {},
                tool_result.get("chapter_run") or {},
            )
        if tool_result.get("patch_safety"):
            updates["current_patch_safety"] = tool_result["patch_safety"]
            updates["current_chapter_run"] = merge_chapter_run(
                updates.get("current_chapter_run") or state.get("current_chapter_run") or {},
                tool_result.get("chapter_run") or {},
            )
            if tool_result["patch_safety"].get("status") != "pass":
                updates["final_status"] = "partial_success"
        if "action" in tool_result:
            action = tool_result.get("action")
            actions = list(state.get("accumulated_actions") or [])
            if action:
                actions.append(action)
            updates["accumulated_actions"] = actions
            final_draft = updates.get("current_chapter_draft") or state.get("current_chapter_draft") or {}
            updates["previous_chapter_summary"] = str(final_draft.get("chapter_summary") or state.get("previous_chapter_summary") or "")
            updates["current_chapter_index"] = state.get("current_chapter_index", 0) + 1
            chapter_run = merge_chapter_run(
                updates.get("current_chapter_run") or state.get("current_chapter_run") or {},
                tool_result.get("chapter_run") or {},
            )
            updates["multi_agent_chapter_runs"] = [
                *(state.get("multi_agent_chapter_runs") or []),
                chapter_run,
            ]
            updates["current_chapter_run"] = {}
            updates["current_chapter_draft"] = {}
            updates["current_chapter_review"] = {}
            updates["current_patch_safety"] = {}
            updates["current_evidence_pack"] = {}
        if tool_result.get("finish"):
            updates["loop_done"] = True
        return updates
    except Exception as exc:
        return {"error": exc}


def orchestrator_should_continue_node(state: AgentOrchestratorState) -> dict[str, Any]:
    if state.get("loop_done"):
        return {"loop_should_continue": False}
    target = state.get("plan", {}).get("target_workflow")
    if target == "multi_chapter_write" and state.get("current_chapter_index", 0) < len(state.get("chapter_plan") or []):
        return {"loop_should_continue": True}
    return {"loop_should_continue": False, "loop_done": True}


def route_after_should_continue(state: AgentOrchestratorState) -> str:
    if state.get("error"):
        return "error_response"
    if state.get("loop_should_continue"):
        return "agent_loop_controller"
    return "response_builder"


def target_to_tool_name(target: str) -> str:
    if target == "general_agent_chat":
        return "agent_chat"
    return target


def merge_chapter_run(existing: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    if not existing:
        return dict(update)
    merged = dict(existing)
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_chapter_run(merged[key], value)
        else:
            merged[key] = value
    return merged


async def execute_agent_retrieve_context_tool(state: AgentOrchestratorState) -> dict[str, Any]:
    tool_input = (state.get("pending_tool_call") or {}).get("tool_input") or {}
    request = state["request"]
    retrieval_request = RetrieveContextRequest(
        request_id=f"{request.request_id}-loop-retrieval-{len(state.get('agent_loop_steps') or [])}",
        query=str(tool_input.get("query") or last_user_message(request)),
        current_file=request.current_file,
        selection=request.selection,
        nearby_text=request.nearby_text,
        limit=12,
        max_context_chars=10000,
        include_debug=True,
    )
    context_result = await run_context_policy(
        request=request,
        retriever=state["runtime"].retriever,
        task_type="multi_chapter_write",
        query=retrieval_request.query,
        request_id_suffix=f"loop-retrieval-{len(state.get('agent_loop_steps') or [])}",
        max_context_chars=retrieval_request.max_context_chars,
        limit=retrieval_request.limit,
    )
    retrieval_context = context_result.retrieval_context
    return {
        "tool_result": {
            "tool_name": "retrieve_context",
            "status": "success",
            "summary": "Retrieved context for agent loop.",
            "retrieval_request": context_result.retrieval_request,
            "retrieval_context": retrieval_context,
            "context_policy_result": context_result,
            "evidence_pack_obj": context_result.evidence_pack,
            "evidence_pack": context_result.evidence_pack.to_trace(),
            "warnings": retrieval_context.warnings,
        }
    }


async def execute_build_evidence_pack_tool(state: AgentOrchestratorState) -> dict[str, Any]:
    tool_input = (state.get("pending_tool_call") or {}).get("tool_input") or {}
    chapter = tool_input.get("chapter") or {}
    retrieval_context = state.get("current_retrieval_context") or state.get("retrieval_context")
    evidence_pack = state.get("current_evidence_pack_obj") or state.get("evidence_pack")
    context_result = None
    if retrieval_context is None:
        context_result = await run_context_policy(
            request=state["request"],
            retriever=state["runtime"].retriever,
            task_type="multi_chapter_write",
            query=str(chapter.get("user_prompt") or last_user_message(state["request"])),
            target_scope=chapter,
            chapter=chapter,
            previous_summary=state.get("previous_chapter_summary") or "",
            request_id_suffix=f"evidence-{state.get('current_chapter_index', 0)}",
            max_context_chars=12000,
        )
        retrieval_context = context_result.retrieval_context
        evidence_pack = context_result.evidence_pack
    elif evidence_pack is None:
        evidence_pack = build_evidence_pack(
            request=state["request"],
            chapter=chapter,
            retrieval_context=retrieval_context,
            previous_summary=state.get("previous_chapter_summary") or "",
            task_type="multi_chapter_write",
            target_scope=chapter,
        )
    chapter_index = tool_input.get("chapter_index", state.get("current_chapter_index", 0))
    return {
        "tool_result": {
            "tool_name": "build_evidence_pack",
            "status": "partial_success" if evidence_pack.gaps else "success",
            "summary": "Built deterministic EvidencePack for multi-agent writing.",
            "retrieval_context": retrieval_context,
            "context_policy_result": context_result,
            "evidence_pack_obj": evidence_pack,
            "evidence_pack": evidence_pack.to_trace(),
            "warnings": [gap.message for gap in evidence_pack.gaps],
            "chapter_run": {
                "chapter_index": chapter_index,
                "chapter_label": chapter.get("chapter_label"),
                "target_path": chapter.get("target_path"),
                "evidence_pack": evidence_pack.to_trace(),
            },
        }
    }


async def execute_write_chapter_tool(state: AgentOrchestratorState) -> dict[str, Any]:
    tool_input = (state.get("pending_tool_call") or {}).get("tool_input") or {}
    chapter = tool_input.get("chapter") or {}
    evidence_pack = state.get("current_evidence_pack_obj")
    if evidence_pack is None:
        evidence_result = await execute_build_evidence_pack_tool(state)
        tool_result = evidence_result["tool_result"]
        evidence_pack = tool_result["evidence_pack_obj"]
    draft, writer_run = await run_writer_agent(
        runtime=state["runtime"],
        request=state["request"],
        chapter=chapter,
        evidence_pack=evidence_pack,
        previous_summary=state.get("previous_chapter_summary") or "",
    )
    chapter_index = tool_input.get("chapter_index", state.get("current_chapter_index", 0))
    return {
        "tool_result": {
            "tool_name": "write_chapter",
            "status": "partial_success" if draft.get("warnings") else "success",
            "summary": draft.get("chapter_summary") or "",
            "chapter_draft": draft,
            "warnings": string_list(draft.get("warnings")),
            "token_usage": writer_run.token_usage,
            "model_calls": 1,
            "chapter_run": {
                "chapter_index": chapter_index,
                "chapter_label": chapter.get("chapter_label"),
                "target_path": chapter.get("target_path"),
                "writer": writer_run.to_trace(),
                "draft_v1": {
                    "chapter_title": draft.get("chapter_title"),
                    "chapter_summary": draft.get("chapter_summary"),
                    "warnings": draft.get("warnings", []),
                },
            },
        }
    }


async def execute_review_and_coordinate_tool(state: AgentOrchestratorState) -> dict[str, Any]:
    tool_input = (state.get("pending_tool_call") or {}).get("tool_input") or {}
    chapter = tool_input.get("chapter") or {}
    draft = state.get("current_chapter_draft") or {}
    evidence_pack = state.get("current_evidence_pack_obj")
    if evidence_pack is None:
        evidence_result = await execute_build_evidence_pack_tool(state)
        tool_result = evidence_result["tool_result"]
        evidence_pack = tool_result["evidence_pack_obj"]
    reports = await run_parallel_reviewers(
        runtime=state["runtime"],
        request=state["request"],
        chapter=chapter,
        draft=draft,
        evidence_pack=evidence_pack,
    )
    decision = coordinate_reviews(reports, retry_count=0)
    final_draft = draft
    final_reports = reports
    retry_trace = None
    model_calls = 3

    if decision.decision == "retry_once" and decision.revision_brief:
        retry_draft, retry_writer = await run_writer_agent(
            runtime=state["runtime"],
            request=state["request"],
            chapter=chapter,
            evidence_pack=evidence_pack,
            previous_summary=state.get("previous_chapter_summary") or "",
            revision_brief=decision.revision_brief,
        )
        retry_reports = await run_parallel_reviewers(
            runtime=state["runtime"],
            request=state["request"],
            chapter=chapter,
            draft=retry_draft,
            evidence_pack=evidence_pack,
        )
        retry_decision = coordinate_reviews(retry_reports, retry_count=1)
        retry_trace = {
            "revision_brief": decision.revision_brief.to_trace(),
            "writer": retry_writer.to_trace(),
            "draft_v2": {
                "chapter_title": retry_draft.get("chapter_title"),
                "chapter_summary": retry_draft.get("chapter_summary"),
                "warnings": retry_draft.get("warnings", []),
            },
            "reviewers": {name: report.to_trace() for name, report in retry_reports.items()},
            "coordinator": retry_decision.to_trace(),
        }
        final_draft = retry_draft
        final_reports = retry_reports
        decision = retry_decision
        model_calls += 4

    review = build_review_payload(
        final_decision=decision,
        reports=final_reports,
        draft=final_draft,
    )
    warnings = string_list(review.get("warnings"))
    chapter_index = tool_input.get("chapter_index", state.get("current_chapter_index", 0))
    return {
        "tool_result": {
            "tool_name": "review_and_coordinate",
            "status": review.get("status", "warning"),
            "summary": review.get("summary") or "",
            "chapter_draft": final_draft,
            "chapter_review": review,
            "warnings": warnings,
            "model_calls": model_calls,
            "chapter_run": {
                "chapter_index": chapter_index,
                "chapter_label": chapter.get("chapter_label"),
                "target_path": chapter.get("target_path"),
                "reviewers": {name: report.to_trace() for name, report in reports.items()},
                "coordinator": decision.to_trace(),
                "retry": retry_trace,
                "final_selected_draft": {
                    "chapter_title": final_draft.get("chapter_title"),
                    "chapter_summary": final_draft.get("chapter_summary"),
                    "from_retry": retry_trace is not None,
                },
            },
        }
    }


def execute_patch_safety_tool(state: AgentOrchestratorState) -> dict[str, Any]:
    tool_input = (state.get("pending_tool_call") or {}).get("tool_input") or {}
    chapter = tool_input.get("chapter") or {}
    review = state.get("current_chapter_review") or {}
    safety = build_patch_safety_report(
        request=state["request"],
        chapter=chapter,
        coordinator_decision=review.get("coordinator_decision"),
    )
    chapter_index = tool_input.get("chapter_index", state.get("current_chapter_index", 0))
    return {
        "tool_result": {
            "tool_name": "patch_safety",
            "status": "success" if safety.get("status") == "pass" else "partial_success",
            "summary": safety.get("summary") or "",
            "patch_safety": safety,
            "warnings": string_list(safety.get("warnings")),
            "chapter_run": {
                "chapter_index": chapter_index,
                "chapter_label": chapter.get("chapter_label"),
                "target_path": chapter.get("target_path"),
                "patch_safety": safety,
            },
        }
    }


def execute_build_file_action_tool(state: AgentOrchestratorState) -> dict[str, Any]:
    tool_input = (state.get("pending_tool_call") or {}).get("tool_input") or {}
    chapter = tool_input.get("chapter") or {}
    safety = state.get("current_patch_safety") or {}
    if safety.get("status") != "pass":
        action = None
        warnings = string_list(safety.get("warnings")) or ["PatchSafety did not allow chapter action."]
    else:
        action, warnings = build_chapter_file_action(
            state["request"],
            chapter,
            state.get("current_chapter_draft") or {},
            state.get("current_chapter_review") or {},
        )
    chapter_index = tool_input.get("chapter_index", state.get("current_chapter_index", 0))
    return {
        "tool_result": {
            "tool_name": "build_file_action",
            "status": "partial_success" if warnings else "success",
            "summary": getattr(action, "summary", "") if action else "",
            "action": action,
            "warnings": warnings,
            "chapter_run": {
                "chapter_index": chapter_index,
                "chapter_label": chapter.get("chapter_label"),
                "target_path": chapter.get("target_path"),
                "action": action.model_dump() if action else None,
                "action_warnings": warnings,
            },
        }
    }


def orchestrator_response_builder_node(state: AgentOrchestratorState) -> dict[str, Any]:
    try:
        request = state["request"]
        plan = state["plan"]
        if state.get("executor_response"):
            executor_response = state["executor_response"]
        else:
            executor_response = build_agent_loop_response(state)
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


def build_agent_loop_response(state: AgentOrchestratorState) -> AgentChatResponse:
    request = state["request"]
    actions = state.get("accumulated_actions") or []
    proposals = state.get("accumulated_proposals") or []
    warnings = state.get("accumulated_warnings") or []
    chapter_count = len(actions)
    if chapter_count:
        assistant_message = (
            f"已生成 {chapter_count} 个章节文件操作，请在下方授权 Write/Edit。"
            "如果选择“本会话始终允许”，同类后续写入会复用会话授权。"
        )
    else:
        assistant_message = state.get("final_agent_message") or "Agent loop completed without file actions."
        if state.get("plan", {}).get("target_workflow") == "multi_chapter_write":
            warnings = [*warnings, "No chapter file actions were produced."]
    status: Literal["success", "error", "partial_success"] = state.get("final_status", "success")
    if warnings and not actions:
        status = "partial_success"
    elif warnings and status == "success":
        status = "partial_success"
    return AgentChatResponse(
        status=status,
        conversation_id=request.conversation_id or request.request_id,
        assistant_message=assistant_message,
        actions=actions,
        proposal_suggestions=proposals,
        warnings=dedupe_preserve_order(warnings),
        trace_id=request.request_id,
        retrieval_context=state.get("current_retrieval_context") or state.get("retrieval_context"),
    )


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
        context_result = await run_context_policy(
            request=state["request"],
            retriever=state["runtime"].retriever,
            task_type="general_agent_chat",
            query=state["retrieval_request"].query,
            request_id_suffix="retrieval",
            max_context_chars=state["retrieval_request"].max_context_chars,
            limit=state["retrieval_request"].limit,
        )
        retrieval_context = context_result.retrieval_context
    except Exception as exc:
        return {"error": exc}
    return {
        "retrieval_request": context_result.retrieval_request,
        "retrieval_context": retrieval_context,
        "context_policy_result": context_result,
        "evidence_pack": context_result.evidence_pack,
    }


def agent_chat_prompt_builder_node(state: AgentChatState) -> dict[str, Any]:
    try:
        return {"prompt": build_agent_messages(state["request"], state["retrieval_context"], state.get("evidence_pack"))}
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

    task_plan = _normalize_task_plan(payload, request, warnings)
    target = task_plan["primary_task"]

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
            task_plan["primary_task"] = target

    target, planning_mode, task_plan, override_summary = _apply_explicit_chapter_override(
        request,
        target,
        planning_mode,
        task_plan,
        warnings,
    )

    confidence = payload.get("confidence")
    if not isinstance(confidence, int | float):
        confidence = None
    if confidence is not None:
        confidence = max(0.0, min(1.0, float(confidence)))
    if (
        override_summary is None
        and confidence is not None
        and confidence < 0.55
        and target not in {"general_agent_chat", "clarify_or_unsupported"}
    ):
        warnings.append("Orchestrator planner confidence was low; falling back to Agent Chat.")
        target = "general_agent_chat"
        planning_mode = None
        task_plan["primary_task"] = target

    if target in {"planning_expand", "planning_reconcile", "continue_current_file", "multi_chapter_write"} and not (
        request.current_file and request.active_file_content is not None and request.active_file_hash
    ):
        warnings.append("Selected workflow needs an active Markdown file; asking the user for context.")
        target = "clarify_or_unsupported"
        planning_mode = None
        task_plan["primary_task"] = target

    task_plan = _apply_risk_gate(task_plan, request)

    warnings.extend(string_list(payload.get("warnings")))
    summary = override_summary or str(payload.get("summary") or default_plan_summary(target, planning_mode))
    return {
        "target_workflow": target,
        "task_plan": task_plan,
        "planning_mode": planning_mode,
        "user_prompt": str(payload.get("user_prompt") or last_user_message(request)),
        "summary": summary,
        "confidence": confidence,
        "warnings": dedupe_preserve_order(warnings),
        "raw": payload,
        "token_usage": token_usage,
    }


def _apply_explicit_chapter_override(
    request: AgentChatRequest,
    target: str,
    planning_mode: str | None,
    task_plan: dict[str, Any],
    warnings: list[str],
) -> tuple[str, str | None, dict[str, Any], str | None]:
    message = last_user_message(request)
    requested_no = infer_requested_chapter_no(message)
    if requested_no is None:
        return target, planning_mode, task_plan, None
    if not _is_explicit_chapter_write_request(message):
        return target, planning_mode, task_plan, None

    current_no, _ = infer_chapter_no(request.current_file or "", request.active_file_content or "")
    if current_no is None:
        warnings.append("检测到明确目标章节，但无法从当前文件推断当前章节号。")
        return (
            "clarify_or_unsupported",
            None,
            {
                **task_plan,
                "primary_task": "clarify_or_unsupported",
                "write_mode": "none",
                "target_chapter_no": requested_no,
            },
            "我检测到你要写指定章节，但当前文件无法推断章节号。请打开目标章节的前一章正文后再试。",
        )

    expected_no = current_no + 1
    if requested_no != expected_no:
        warnings.append(f"检测到目标第{requested_no:03d}章，但当前文件是第{current_no:03d}章；只允许创建下一章。")
        return (
            "clarify_or_unsupported",
            None,
            {
                **task_plan,
                "primary_task": "clarify_or_unsupported",
                "write_mode": "none",
                "target_chapter_no": requested_no,
            },
            f"我检测到你要写第{requested_no:03d}章，但当前打开的是第{current_no:03d}章。请先打开第{requested_no - 1:03d}章，或改为继续写当前章节。",
        )

    budget = dict(task_plan.get("budget") or _default_budget())
    budget["max_chapters"] = 1
    return (
        "multi_chapter_write",
        None,
        {
            **task_plan,
            "primary_task": "multi_chapter_write",
            "write_mode": "create",
            "risk_level": "high",
            "budget": budget,
            "target_chapter_no": requested_no,
        },
        f"我识别为下一章写作请求，将生成第{requested_no:03d}章文件操作。",
    )


def _is_explicit_chapter_write_request(text: str) -> bool:
    if infer_planning_mode(text) or is_reconcile_request(text):
        return False
    return any(
        keyword in text
        for keyword in (
            "续写",
            "写第",
            "写 第",
            "写出第",
            "撰写第",
            "生成第",
            "创作第",
        )
    )


def _normalize_task_plan(
    payload: dict,
    request: AgentChatRequest,
    warnings: list[str],
) -> dict[str, Any]:
    task_plan = payload.get("task_plan")
    if isinstance(task_plan, dict):
        primary = task_plan.get("primary_task")
        if primary not in {
            "planning_expand", "planning_reconcile", "continue_current_file",
            "general_agent_chat", "multi_chapter_write", "clarify_or_unsupported",
        }:
            primary = None
        risk_level = task_plan.get("risk_level")
        if risk_level not in {"low", "medium", "high"}:
            risk_level = "medium"
        budget = task_plan.get("budget")
        if not isinstance(budget, dict):
            budget = _default_budget()
        required_reviewers = task_plan.get("required_reviewers")
        if not isinstance(required_reviewers, list):
            required_reviewers = []
        write_mode = task_plan.get("write_mode")
        if write_mode not in {"append", "replace", "create", "none"}:
            write_mode = "none"
        subtasks = task_plan.get("subtasks")
        if not isinstance(subtasks, list):
            subtasks = []
        allowed_tools = task_plan.get("allowed_tools")
        if not isinstance(allowed_tools, list):
            allowed_tools = []
        return {
            "primary_task": primary or _legacy_target(payload, request),
            "goal": str(task_plan.get("goal") or payload.get("user_prompt") or last_user_message(request)),
            "subtasks": subtasks,
            "allowed_tools": [str(tool) for tool in allowed_tools if str(tool) in CONTROLLED_TOOL_NAMES],
            "risk_level": risk_level,
            "budget": budget,
            "required_reviewers": required_reviewers,
            "write_mode": write_mode,
        }

    return _task_plan_from_legacy(payload, request)


def _task_plan_from_legacy(payload: dict, request: AgentChatRequest) -> dict[str, Any]:
    target = _legacy_target(payload, request)
    write_mode = "append" if target == "continue_current_file" else "replace" if target == "planning_reconcile" else "create" if target == "multi_chapter_write" else "none"
    return {
        "primary_task": target,
        "goal": last_user_message(request),
        "subtasks": [],
        "allowed_tools": [],
        "risk_level": "medium",
        "budget": _default_budget(),
        "required_reviewers": [],
        "write_mode": write_mode,
    }


def _legacy_target(payload: dict, request: AgentChatRequest) -> str:
    target = payload.get("target_workflow")
    if target in {
        "planning_expand", "planning_reconcile", "continue_current_file",
        "general_agent_chat", "multi_chapter_write", "clarify_or_unsupported",
    }:
        return target
    if is_multi_chapter_request(last_user_message(request)):
        return "multi_chapter_write"
    return "general_agent_chat"


def _default_budget() -> dict[str, int]:
    return {
        "max_steps": 18,
        "max_model_calls": 18,
        "max_tool_calls": 16,
        "max_chapters": 3,
        "max_retrieval_calls": 5,
        "max_retry_per_chapter": 1,
        "max_model_calls_per_chapter": 6,
    }


def _apply_risk_gate(task_plan: dict[str, Any], request: AgentChatRequest) -> dict[str, Any]:
    primary = task_plan.get("primary_task", "general_agent_chat")
    risk_level = task_plan.get("risk_level", "medium")
    required = set(task_plan.get("required_reviewers") or [])
    user_prompt = last_user_message(request)

    if risk_level == "high":
        required.update({"grounding", "consistency", "patch_safety"})

    if primary == "continue_current_file":
        required.add("patch_safety")
        if risk_level == "medium":
            required.add("grounding")

    if primary == "planning_reconcile":
        required.add("consistency")

    if primary == "multi_chapter_write":
        required.update({"grounding", "consistency", "patch_safety"})
        risk_level = "high"

    if _is_worldbuilding_request(user_prompt):
        required.update({"grounding", "consistency"})

    if _introduces_new_entity(user_prompt):
        required.add("consistency")

    if risk_level == "low" and primary == "general_agent_chat":
        required.discard("patch_safety")
        required.discard("grounding")

    return {
        **task_plan,
        "risk_level": risk_level,
        "required_reviewers": sorted(required),
    }


def _is_worldbuilding_request(text: str) -> bool:
    return any(kw in text for kw in ("世界观", "世界设定", "力量体系", "魔法体系", "修炼体系", "势力", "种族"))


def _introduces_new_entity(text: str) -> bool:
    return any(kw in text for kw in ("新人物", "新角色", "新势力", "新设定", "新组织", "新增"))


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
    if is_multi_chapter_request(text):
        target = "multi_chapter_write"
    elif is_continue_request(text):
        target = "continue_current_file"
    if is_reconcile_request(text):
        target = "planning_reconcile"
    inferred_mode = infer_planning_mode(text)
    if inferred_mode:
        target = "planning_expand"
        planning_mode = inferred_mode
    task_plan = {
        "primary_task": target,
        "goal": text,
        "subtasks": [],
        "allowed_tools": [],
        "risk_level": "medium",
        "budget": _default_budget(),
        "required_reviewers": [],
        "write_mode": (
            "append"
            if target == "continue_current_file"
            else "replace"
            if target == "planning_reconcile"
            else "create"
            if target == "multi_chapter_write"
            else "none"
        ),
    }
    target, planning_mode, task_plan, override_summary = _apply_explicit_chapter_override(
        request,
        target,
        planning_mode,
        task_plan,
        warnings,
    )
    if target in {"planning_expand", "planning_reconcile", "continue_current_file", "multi_chapter_write"} and not (
        request.current_file and request.active_file_content is not None and request.active_file_hash
    ):
        target = "clarify_or_unsupported"
        task_plan["primary_task"] = target
        task_plan["write_mode"] = "none"
    return {
        "target_workflow": target,
        "task_plan": task_plan,
        "planning_mode": planning_mode,
        "user_prompt": text,
        "summary": override_summary or default_plan_summary(target, planning_mode),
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

    gen_request = _build_continue_generation_request(request, plan)
    try:
        gen_response = await run_continue_writing_graph(
            gen_request,
            provider=state["runtime"].provider,
            retriever=state["runtime"].retriever,
            model=state["runtime"].model,
            max_output_tokens=state["runtime"].max_output_tokens,
            trace_store=state["runtime"].trace_store,
        )
    except Exception as exc:
        return {"error": exc}

    agent_response = _generation_response_to_agent_response(request, gen_response)
    return {
        "executor_response": agent_response,
        "executor_trace_id": gen_response.trace_id,
        "executor_trace": state["runtime"].trace_store.get(gen_response.trace_id) if gen_response.trace_id else None,
    }


def _build_continue_generation_request(
    request: AgentChatRequest,
    plan: dict[str, Any],
) -> GenerationRequest:
    cursor = _end_of_file_cursor(request.active_file_content or "")
    user_prompt = plan.get("user_prompt") or last_user_message(request)
    return GenerationRequest(
        request_id=f"{request.request_id}-continue",
        current_file=request.current_file or "",
        cursor_position=cursor,
        selection=request.selection,
        nearby_text=request.nearby_text or (request.active_file_content or "")[-1200:],
        user_prompt=user_prompt,
        mode="continue",
        write_policy=WritePolicy(link_density="light"),
        base_content_hash=request.active_file_hash or "",
        max_output_tokens=request.max_output_tokens,
    )


def _end_of_file_cursor(content: str) -> CursorPosition:
    lines = content.split("\n")
    last_line = max(0, len(lines) - 1)
    last_ch = len(lines[-1]) if lines else 0
    return CursorPosition(line=last_line, ch=last_ch)


def _generation_response_to_agent_response(
    request: AgentChatRequest,
    gen_response: GenerationResponse,
) -> AgentChatResponse:
    warnings = list(gen_response.warnings)
    actions: list[AgentFileAction] = []
    proposal_suggestions = list(gen_response.proposal_suggestions)

    if gen_response.patch and gen_response.generated_text.strip():
        actions = _patch_to_agent_actions(
            gen_response.patch,
            gen_response.generated_text,
            request.active_file_content or "",
            request.active_file_hash or "",
        )
    elif gen_response.generated_text.strip():
        old_text = request.active_file_content or ""
        separator = "" if old_text.endswith("\n") else "\n"
        new_text = f"{old_text}{separator}\n{gen_response.generated_text}\n"
        actions = [
            AgentFileAction(
                action_id=str(uuid4()),
                type="modify_file",
                target_path=request.current_file or "",
                summary="追加续写到当前文件末尾",
                risk="medium",
                base_content_hash=request.active_file_hash,
                old_text=old_text,
                new_text=new_text,
            )
        ]

    if gen_response.planning_review:
        planning_review = gen_response.planning_review
        if planning_review.status == "fail":
            if not actions:
                warnings.append("Planning review failed and no patch actions were generated.")
            else:
                warnings.append(
                    f"Planning review flagged issues: {planning_review.summary}"
                )

    status: Literal["success", "error", "partial_success"] = gen_response.status
    if gen_response.planning_review and gen_response.planning_review.status == "fail":
        status = "partial_success"

    assistant_message = gen_response.summary or "已生成一段续写。"
    if gen_response.planning_review:
        assistant_message = f"{assistant_message}\n\n[审阅] {gen_response.planning_review.summary}"

    return AgentChatResponse(
        status=status,
        conversation_id=request.conversation_id or request.request_id,
        assistant_message=assistant_message,
        actions=actions,
        proposal_suggestions=proposal_suggestions,
        warnings=warnings,
        trace_id=request.request_id,
        token_usage=gen_response.token_usage,
        retrieval_context=gen_response.retrieval_context,
    )


def _patch_to_agent_actions(
    patch,
    generated_text: str,
    active_file_content: str,
    active_file_hash: str,
) -> list[AgentFileAction]:
    actions: list[AgentFileAction] = []
    for op in patch.operations:
        if op.type == "insert_text":
            line = op.line or 0
            ch = op.ch or 0
            old_text = active_file_content
            lines = active_file_content.split("\n")
            if line < len(lines):
                before = "\n".join(lines[:line])
                after_line_start = lines[line][:ch] if ch <= len(lines[line]) else ""
                after_line_end = lines[line][ch:] if ch < len(lines[line]) else ""
                after = "\n".join([f"{after_line_start}{after_line_end}"] + lines[line + 1 :])
            else:
                before = active_file_content
                after = ""
            new_text = f"{before}{generated_text}{after}"
            actions.append(
                AgentFileAction(
                    action_id=str(uuid4()),
                    type="modify_file",
                    target_path=patch.target_file,
                    summary=patch.summary,
                    risk="medium",
                    base_content_hash=patch.base_content_hash or active_file_hash,
                    old_text=old_text,
                    new_text=new_text,
                )
            )
        elif op.type == "replace_range":
            actions.append(
                AgentFileAction(
                    action_id=str(uuid4()),
                    type="modify_file",
                    target_path=patch.target_file,
                    summary=patch.summary,
                    risk="medium",
                    base_content_hash=patch.base_content_hash or active_file_hash,
                    old_text=op.old_text or "",
                    new_text=generated_text,
                )
            )
    return actions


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
    context_policy_result = state.get("context_policy_result")
    evidence_pack = state.get("evidence_pack")
    plan = state.get("plan") or {}
    return {
        **workflow_trace_base(
            graph="AgentOrchestratorGraph",
            stages=[
                "Request Intake",
                "Planner",
                "Retrieve Context",
                "Agent Loop Controller",
                "Tool Executor",
                "Observe",
                "Should Continue",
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
        "context_policy": context_policy_result.to_trace() if context_policy_result else None,
        "evidence_pack": evidence_pack.to_trace() if evidence_pack else None,
        "agent_loop": {
            "task_plan": plan.get("task_plan"),
            "budget": state.get("budget_state"),
            "steps": state.get("agent_loop_steps", []),
            "observations": state.get("observations", []),
            "final_decision": {
                "loop_done": state.get("loop_done"),
                "status": state.get("final_status"),
                "actions": len(state.get("accumulated_actions") or []),
                "proposal_suggestions": len(state.get("accumulated_proposals") or []),
            },
        },
        "multi_agent": {
            "version": "writing-v1",
            "chapter_runs": [
                *(state.get("multi_agent_chapter_runs") or []),
                *([state.get("current_chapter_run")] if state.get("current_chapter_run") else []),
            ],
        },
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


def is_multi_chapter_request(text: str) -> bool:
    return any(
        keyword in text
        for keyword in (
            "连续写",
            "写两三章",
            "两三章",
            "写更多章节",
            "生成后面几章",
            "后面几章",
            "下一批章节",
            "多写几章",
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
    if target == "multi_chapter_write":
        return "我识别为多章节写作请求，将在受控 Agent 循环中逐章生成正文、摘要和待授权写入动作。"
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
    context_policy_result = state.get("context_policy_result")
    evidence_pack = state.get("evidence_pack")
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
        "context_policy": context_policy_result.to_trace() if context_policy_result else None,
        "evidence_pack": evidence_pack.to_trace() if evidence_pack else None,
        "prompt": state.get("prompt", []),
    }


def build_agent_chat_success_trace_payload(state: AgentChatState) -> dict[str, Any]:
    return {
        **build_agent_chat_trace_payload(state),
        "provider_result": provider_result_payload(state["provider_result"], include_text=True),
        "persisted_proposals": [],
        "response": state["response"].model_dump(),
    }
