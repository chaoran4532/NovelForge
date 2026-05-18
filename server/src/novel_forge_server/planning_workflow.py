import json
from pathlib import PurePosixPath
from typing import Any
from typing import TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from .providers.base import GenerationProvider, ProviderResult
from .retrieval import HybridRetriever
from .schemas import (
    AgentFileAction,
    PlanningExpandRequest,
    PlanningReconcileRequest,
    PlanningWorkflowResponse,
    ProposalSuggestion,
    RetrieveContextRequest,
    RetrieveContextResponse,
    TokenUsage,
)
from .trace_store import TraceStore
from .workflows.context_policy import ContextPolicyResult, run_context_policy
from .workflows.evidence_pack import EvidencePack
from .workflows.runtime import error_payload, route_on_error, workflow_trace_base
from .workflows.typing import WorkflowRuntime


PLANNING_SYSTEM_PROMPT = """你是 NovelForge 的规划类 Agent Workflow。
你只返回完整 JSON，不要输出 Markdown 代码块，不要输出 JSON 之外的文字。
后端不会直接写 Obsidian vault；你只能返回需要用户授权的 actions 或 proposal_suggestions。

action 规则：
- create_file 用 content 写入完整 Markdown 文件。
- modify_file 必须提供 old_text 和 new_text，old_text 必须逐字来自请求或检索上下文。
- 不要返回 delete_file。
- 规划文件必须包含 YAML frontmatter。
- scene_list 必须包含 nf_type: "scene_list"、project、volume、chapter。
- scene_beat 必须包含 nf_type: "scene_beat"、project、volume、chapter、scene、beat。

JSON schema:
{
  "assistant_message": "简短中文说明",
  "actions": [
    {
      "type": "create_file | modify_file",
      "target_path": "相对 vault 的路径",
      "summary": "一句话说明",
      "risk": "low | medium | high",
      "old_text": "modify_file 必填",
      "new_text": "modify_file 必填",
      "content": "create_file 必填"
    }
  ],
  "proposal_suggestions": [
    {
      "proposal_type": "planning_deviation | planning_asset_update",
      "target_path": "可选规划文件路径",
      "summary": "建议摘要",
      "rationale": "原因",
      "risk_level": "low | medium | high",
      "evidence_refs": ["..."],
      "payload": {}
    }
  ],
  "warnings": []
}
"""


MAX_PLANNING_REVISIONS = 1


class PlanningWorkflowState(TypedDict, total=False):
    request: PlanningExpandRequest | PlanningReconcileRequest
    runtime: WorkflowRuntime
    workflow: str
    request_payload: dict[str, Any]
    current_file: str
    current_file_hash: str
    retrieval_request: RetrieveContextRequest
    retrieval_context: RetrieveContextResponse
    context_policy_result: ContextPolicyResult
    evidence_pack: EvidencePack
    prompt: list[dict[str, str]]
    provider_result: ProviderResult
    planning_review: dict[str, Any]
    revision_count: int
    response: PlanningWorkflowResponse
    error: Exception


async def run_planning_expand_workflow(
    request: PlanningExpandRequest,
    *,
    provider: GenerationProvider,
    retriever: HybridRetriever,
    model: str,
    max_output_tokens: int,
    trace_store: TraceStore,
) -> PlanningWorkflowResponse:
    graph = build_planning_workflow_graph()
    final_state = await graph.ainvoke(
        {
            "request": request,
            "runtime": WorkflowRuntime(
                provider=provider,
                retriever=retriever,
                model=model,
                max_output_tokens=max_output_tokens,
                trace_store=trace_store,
            ),
            "workflow": "planning_expand",
            "request_payload": request.model_dump(),
            "current_file": request.current_file,
            "current_file_hash": request.current_file_hash,
        }
    )
    return final_state["response"]


async def run_planning_reconcile_workflow(
    request: PlanningReconcileRequest,
    *,
    provider: GenerationProvider,
    retriever: HybridRetriever,
    model: str,
    max_output_tokens: int,
    trace_store: TraceStore,
) -> PlanningWorkflowResponse:
    graph = build_planning_workflow_graph()
    final_state = await graph.ainvoke(
        {
            "request": request,
            "runtime": WorkflowRuntime(
                provider=provider,
                retriever=retriever,
                model=model,
                max_output_tokens=max_output_tokens,
                trace_store=trace_store,
            ),
            "workflow": "planning_reconcile",
            "request_payload": request.model_dump(),
            "current_file": request.current_file,
            "current_file_hash": request.current_file_hash,
        }
    )
    return final_state["response"]


def build_planning_workflow_graph():
    builder = StateGraph(PlanningWorkflowState)
    builder.add_node("request_planner", planning_request_planner_node)
    builder.add_node("retrieve_expand", planning_retrieve_expand_node)
    builder.add_node("retrieve_reconcile", planning_retrieve_reconcile_node)
    builder.add_node("prompt_expand_c2s", planning_prompt_expand_c2s_node)
    builder.add_node("prompt_expand_s2b", planning_prompt_expand_s2b_node)
    builder.add_node("prompt_reconcile", planning_prompt_reconcile_node)
    builder.add_node("provider", planning_provider_node)
    builder.add_node("response_parser", planning_response_parser_node)
    builder.add_node("planning_reviewer", planning_reviewer_node)
    builder.add_node("save_trace", planning_save_trace_node)
    builder.add_node("error_response", planning_error_response_node)

    builder.add_edge(START, "request_planner")
    builder.add_conditional_edges(
        "request_planner",
        route_by_workflow_and_mode,
        {
            "error_response": "error_response",
            "retrieve_expand": "retrieve_expand",
            "retrieve_reconcile": "retrieve_reconcile",
        },
    )
    builder.add_conditional_edges(
        "retrieve_expand",
        route_after_retrieve_expand,
        {"error_response": "error_response", "prompt_expand_c2s": "prompt_expand_c2s", "prompt_expand_s2b": "prompt_expand_s2b"},
    )
    builder.add_conditional_edges(
        "retrieve_reconcile",
        lambda state: route_on_error(state, "prompt_reconcile"),
        {"prompt_reconcile": "prompt_reconcile", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "prompt_expand_c2s",
        lambda state: route_on_error(state, "provider"),
        {"provider": "provider", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "prompt_expand_s2b",
        lambda state: route_on_error(state, "provider"),
        {"provider": "provider", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "prompt_reconcile",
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
        lambda state: route_on_error(state, "planning_reviewer"),
        {"planning_reviewer": "planning_reviewer", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "planning_reviewer",
        route_after_planning_review,
        {
            "error_response": "error_response",
            "prompt_expand_c2s": "prompt_expand_c2s",
            "prompt_expand_s2b": "prompt_expand_s2b",
            "prompt_reconcile": "prompt_reconcile",
            "save_trace": "save_trace",
        },
    )
    builder.add_edge("save_trace", END)
    builder.add_edge("error_response", END)
    return builder.compile(name="PlanningWorkflowGraph")


def planning_request_planner_node(state: PlanningWorkflowState) -> dict[str, Any]:
    try:
        return {"revision_count": state.get("revision_count", 0)}
    except Exception as exc:
        return {"error": exc}


def route_by_workflow_and_mode(state: PlanningWorkflowState) -> str:
    if state.get("error"):
        return "error_response"
    if state["workflow"] == "planning_expand":
        return "retrieve_expand"
    return "retrieve_reconcile"


def route_after_retrieve_expand(state: PlanningWorkflowState) -> str:
    if state.get("error"):
        return "error_response"
    request = state["request"]
    if isinstance(request, PlanningExpandRequest) and request.mode == "scene_list_to_beats":
        return "prompt_expand_s2b"
    return "prompt_expand_c2s"


async def planning_retrieve_expand_node(state: PlanningWorkflowState) -> dict[str, Any]:
    try:
        request = state["request"]
        retrieval_request = build_expand_retrieval_request(request)
        context_result = await run_context_policy(
            request=request,
            retriever=state["runtime"].retriever,
            task_type="planning_expand",
            query=retrieval_request.query,
            request_id_suffix="retrieval",
            max_context_chars=retrieval_request.max_context_chars,
            limit=retrieval_request.limit,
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


async def planning_retrieve_reconcile_node(state: PlanningWorkflowState) -> dict[str, Any]:
    try:
        request = state["request"]
        retrieval_request = build_reconcile_retrieval_request(request)
        context_result = await run_context_policy(
            request=request,
            retriever=state["runtime"].retriever,
            task_type="planning_reconcile",
            query=retrieval_request.query,
            request_id_suffix="retrieval",
            max_context_chars=retrieval_request.max_context_chars,
            limit=retrieval_request.limit,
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


def planning_prompt_expand_c2s_node(state: PlanningWorkflowState) -> dict[str, Any]:
    try:
        prompt = build_expand_prompt(state["request"], state["retrieval_context"], state.get("evidence_pack"))
        if state.get("revision_count", 0) > 0:
            review = state.get("planning_review", {})
            if review.get("status") == "fail":
                prompt[-1]["content"] += f"\n\n[修正请求] 上一版存在问题：{review.get('reason', '请检查并修正。')}"
    except Exception as exc:
        return {"error": exc}
    return {"prompt": prompt}


def planning_prompt_expand_s2b_node(state: PlanningWorkflowState) -> dict[str, Any]:
    try:
        prompt = build_expand_prompt(state["request"], state["retrieval_context"], state.get("evidence_pack"))
        if state.get("revision_count", 0) > 0:
            review = state.get("planning_review", {})
            if review.get("status") == "fail":
                prompt[-1]["content"] += f"\n\n[修正请求] 上一版存在问题：{review.get('reason', '请检查并修正。')}"
    except Exception as exc:
        return {"error": exc}
    return {"prompt": prompt}


def planning_prompt_reconcile_node(state: PlanningWorkflowState) -> dict[str, Any]:
    try:
        prompt = build_reconcile_prompt(state["request"], state["retrieval_context"], state.get("evidence_pack"))
        if state.get("revision_count", 0) > 0:
            review = state.get("planning_review", {})
            if review.get("status") == "fail":
                prompt[-1]["content"] += f"\n\n[修正请求] 上一版存在问题：{review.get('reason', '请检查并修正。')}"
    except Exception as exc:
        return {"error": exc}
    return {"prompt": prompt}


async def planning_provider_node(state: PlanningWorkflowState) -> dict[str, Any]:
    runtime = state["runtime"]
    try:
        provider_result = await runtime.provider.generate(
            state["prompt"],
            model=runtime.model,
            max_output_tokens=runtime.max_output_tokens,
        )
    except Exception as exc:
        return {"error": exc}
    return {"provider_result": provider_result}


def planning_response_parser_node(state: PlanningWorkflowState) -> dict[str, Any]:
    try:
        response = parse_planning_response(
            state["provider_result"].text,
            token_usage=state["provider_result"].token_usage,
            trace_id=state["request"].request_id,
            retrieval_context=state["retrieval_context"],
            current_file=state["current_file"],
            current_file_hash=state["current_file_hash"],
        )
    except Exception as exc:
        return {"error": exc}
    return {"response": response}


def planning_reviewer_node(state: PlanningWorkflowState) -> dict[str, Any]:
    response = state["response"]
    revision_count = state.get("revision_count", 0)
    review = _review_planning_actions(response)
    return {
        "planning_review": review,
        "revision_count": revision_count + 1,
    }


def _review_planning_actions(response: PlanningWorkflowResponse) -> dict[str, Any]:
    if not response.actions:
        return {"status": "pass", "reason": "No actions to review."}

    issues: list[str] = []
    for action in response.actions:
        if action.type == "create_file":
            if not action.target_path or not action.target_path.endswith(".md"):
                issues.append(f"Create action target_path is not a .md file: {action.target_path}")
            if action.content and "nf_type" not in action.content:
                issues.append(f"Created file {action.target_path} may be missing nf_type in frontmatter.")

        if action.type == "modify_file":
            if not action.old_text:
                issues.append(f"Modify action on {action.target_path} is missing old_text.")

    if issues:
        return {"status": "fail", "reason": "; ".join(issues)}
    return {"status": "pass", "reason": "Planning actions pass structural review."}


def route_after_planning_review(state: PlanningWorkflowState) -> str:
    if state.get("error"):
        return "error_response"
    review = state.get("planning_review", {})
    revision_count = state.get("revision_count", 0)
    if review.get("status") == "fail" and revision_count < MAX_PLANNING_REVISIONS:
        workflow = state.get("workflow", "")
        if workflow == "planning_expand":
            request = state["request"]
            if isinstance(request, PlanningExpandRequest) and request.mode == "scene_list_to_beats":
                return "prompt_expand_s2b"
            return "prompt_expand_c2s"
        return "prompt_reconcile"
    return "save_trace"


def planning_save_trace_node(state: PlanningWorkflowState) -> dict[str, Any]:
    state["runtime"].trace_store.save(build_planning_success_trace_payload(state), trace_id=state["request"].request_id)
    return {"response": state["response"]}


def planning_error_response_node(state: PlanningWorkflowState) -> dict[str, Any]:
    request = state["request"]
    error = state.get("error") or RuntimeError("PlanningWorkflowGraph failed.")
    retrieval_context = state.get("retrieval_context")
    response = PlanningWorkflowResponse(
        status="error",
        assistant_message="规划 workflow 请求失败，没有生成文件操作。",
        actions=[],
        proposal_suggestions=[],
        warnings=[str(error), *(retrieval_context.warnings if retrieval_context else [])],
        trace_id=request.request_id,
        retrieval_context=retrieval_context,
    )
    state["runtime"].trace_store.save(
        {
            **build_planning_trace_payload(state),
            "error": error_payload(error),
            "response": response.model_dump(),
        },
        trace_id=request.request_id,
    )
    return {"response": response}


def build_planning_trace_payload(state: PlanningWorkflowState) -> dict[str, Any]:
    runtime = state["runtime"]
    retrieval_request = state.get("retrieval_request")
    retrieval_context = state.get("retrieval_context")
    context_policy_result = state.get("context_policy_result")
    evidence_pack = state.get("evidence_pack")
    return {
        **workflow_trace_base(
            graph="PlanningWorkflowGraph",
            stages=[
                "Request Planner",
                "Retrieve Context (branch)",
                "Prompt Builder (branch)",
                "Provider",
                "Response Parser",
                "Planning Reviewer",
                "Trace Payload",
            ],
            request_payload=state["request_payload"],
            model=runtime.model,
            workflow=state["workflow"],
        ),
        "retrieval_request": retrieval_request.model_dump() if retrieval_request else None,
        "retrieval_context": retrieval_context.model_dump() if retrieval_context else None,
        "context_policy": context_policy_result.to_trace() if context_policy_result else None,
        "evidence_pack": evidence_pack.to_trace() if evidence_pack else None,
        "prompt": state.get("prompt", []),
    }


def build_planning_success_trace_payload(state: PlanningWorkflowState) -> dict[str, Any]:
    return {
        **build_planning_trace_payload(state),
        "provider_result": provider_result_payload(state["provider_result"]),
        "response": state["response"].model_dump(),
    }


def build_expand_retrieval_request(request: PlanningExpandRequest) -> RetrieveContextRequest:
    query = " ".join(
        part
        for part in [
            request.user_prompt,
            request.current_file,
            request.current_file_content[:1600],
            "章节目标 场景 beat 规划",
        ]
        if part
    )
    return RetrieveContextRequest(
        request_id=f"{request.request_id}-retrieval",
        query=query,
        current_file=request.current_file,
        nearby_text=request.nearby_text or request.current_file_content[-1200:],
        limit=12,
        max_context_chars=12000,
        include_debug=True,
    )


def build_reconcile_retrieval_request(request: PlanningReconcileRequest) -> RetrieveContextRequest:
    query = " ".join(
        part
        for part in [
            request.user_prompt,
            request.current_file,
            request.selection,
            request.nearby_text,
            request.current_file_content[:1600],
            "正文 偏离 章节目标 场景 beat reconcile",
        ]
        if part
    )
    return RetrieveContextRequest(
        request_id=f"{request.request_id}-retrieval",
        query=query,
        current_file=request.current_file,
        selection=request.selection,
        nearby_text=request.nearby_text or request.current_file_content[-1200:],
        limit=12,
        max_context_chars=12000,
        include_debug=True,
    )


def build_expand_prompt(
    request: PlanningExpandRequest,
    retrieval_context: RetrieveContextResponse,
    evidence_pack: EvidencePack | None = None,
) -> list[dict[str, str]]:
    default_target = default_expand_target_path(request)
    if request.mode == "chapter_to_scene_list":
        task = "把当前 chapter_goal 拆成 scene_list Markdown。"
        target_rule = f"默认目标路径：{default_target}。优先 create_file；如果检索上下文显示该文件已存在且有全文证据，才返回 modify_file。"
    else:
        task = "把当前 scene_list 拆成多个 scene_beat Markdown 文件。"
        target_rule = f"默认目标路径模式：{default_target}。每个 beat 返回一个 create_file action。"
    content = f"""任务：{task}

当前文件：{request.current_file}
当前文件内容：
--- current file
{request.current_file_content}
--- end current file

作者补充要求：
{request.user_prompt or "(无)"}

路径规则：
{target_rule}

RAG / planning context / EvidencePack：
{evidence_pack.to_prompt_text() if evidence_pack else retrieval_context.packed_context or "(未检索到)"}

输出要求：
- 只返回 JSON。
- assistant_message 简短说明将生成哪些规划文件。
- action target_path 必须是相对 vault 路径。
- 需要引用依据时使用 EvidencePack ref_id；hard 是事实依据，soft 谨慎参考，hint 只作线索。
- 不要编造已经写入成功；只返回待授权 actions。"""
    return [
        {"role": "system", "content": PLANNING_SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


def build_reconcile_prompt(
    request: PlanningReconcileRequest,
    retrieval_context: RetrieveContextResponse,
    evidence_pack: EvidencePack | None = None,
) -> list[dict[str, str]]:
    content = f"""任务：对比当前正文与上游规划资产，生成规划 reconcile 结果。

当前正文文件：{request.current_file}
当前正文内容：
--- current draft
{request.current_file_content}
--- end current draft

当前选区：
{request.selection or "(无)"}

光标附近正文：
{request.nearby_text or "(未提供)"}

作者补充要求：
{request.user_prompt or "(无)"}

RAG / planning context / EvidencePack：
{evidence_pack.to_prompt_text() if evidence_pack else retrieval_context.packed_context or "(未检索到)"}

输出策略：
- 如果正文只是补充了可以安全纳入章节目标、场景列表或 beat 的内容，返回 modify_file action。
- modify_file.old_text 必须逐字来自检索上下文或当前请求提供的规划文件内容。
- proposal_suggestions 和偏离判断必须尽量引用 EvidencePack ref_id。
- 如果偏离较大、缺少唯一 old_text、或需要作者判断，返回 planning_deviation proposal_suggestions，不返回不可靠 modify_file。
- 不要直接修改正文文件。"""
    return [
        {"role": "system", "content": PLANNING_SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


def parse_planning_response(
    raw_text: str,
    *,
    token_usage: dict,
    trace_id: str,
    retrieval_context: RetrieveContextResponse,
    current_file: str,
    current_file_hash: str,
) -> PlanningWorkflowResponse:
    payload = load_json_object(raw_text)
    if payload is None:
        return PlanningWorkflowResponse(
            status="partial_success",
            assistant_message=raw_text.strip() or "模型没有返回可解析规划结果。",
            actions=[],
            proposal_suggestions=[],
            warnings=["Planning workflow response was not valid JSON; no file actions were produced."],
            trace_id=trace_id,
            token_usage=token_usage_from_dict(token_usage),
            retrieval_context=retrieval_context,
        )

    warnings: list[str] = []
    actions = parse_planning_actions(payload.get("actions"), warnings, current_file, current_file_hash)
    proposal_suggestions = parse_proposal_suggestions(payload.get("proposal_suggestions"), warnings, retrieval_context)
    warnings.extend(str(warning) for warning in payload.get("warnings") or [] if warning)
    return PlanningWorkflowResponse(
        status="success",
        assistant_message=str(payload.get("assistant_message") or "我整理好了规划操作，请查看并决定是否授权。"),
        actions=actions,
        proposal_suggestions=proposal_suggestions,
        warnings=dedupe_preserve_order(warnings),
        trace_id=trace_id,
        token_usage=token_usage_from_dict(token_usage),
        retrieval_context=retrieval_context,
    )


def parse_planning_actions(
    raw_actions: Any,
    warnings: list[str],
    current_file: str,
    current_file_hash: str,
) -> list[AgentFileAction]:
    if not isinstance(raw_actions, list):
        return []
    actions: list[AgentFileAction] = []
    for raw_action in raw_actions:
        if not isinstance(raw_action, dict):
            warnings.append("Skipped a non-object planning action.")
            continue
        action_type = raw_action.get("type")
        if action_type not in {"create_file", "modify_file"}:
            warnings.append(f"Skipped unsupported planning action type: {action_type}")
            continue
        normalized = {
            **raw_action,
            "action_id": str(raw_action.get("action_id") or uuid4()),
            "summary": str(raw_action.get("summary") or "规划文件操作"),
            "risk": raw_action.get("risk") if raw_action.get("risk") in {"low", "medium", "high"} else "medium",
        }
        if normalized.get("type") == "modify_file" and not normalized.get("base_content_hash"):
            if normalized.get("target_path") == current_file:
                normalized["base_content_hash"] = current_file_hash
        try:
            actions.append(AgentFileAction.model_validate(normalized))
        except ValidationError as exc:
            warnings.append(f"Skipped invalid planning action: {exc.errors()[0]['msg']}")
    return actions


def parse_proposal_suggestions(
    raw_items: Any,
    warnings: list[str],
    retrieval_context: RetrieveContextResponse,
) -> list[ProposalSuggestion]:
    if not isinstance(raw_items, list):
        return []
    refs = evidence_refs(retrieval_context)
    suggestions: list[ProposalSuggestion] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            warnings.append("Skipped a non-object proposal suggestion.")
            continue
        if raw_item.get("proposal_type") not in {"planning_deviation", "planning_asset_update"}:
            warnings.append(f"Skipped unsupported proposal type: {raw_item.get('proposal_type')}")
            continue
        risk_level = raw_item.get("risk_level")
        normalized = {
            "proposal_type": raw_item.get("proposal_type"),
            "target_path": raw_item.get("target_path") or (refs[0] if refs else None),
            "summary": str(raw_item.get("summary") or "建议检查正文与规划偏离。"),
            "rationale": str(raw_item.get("rationale") or ""),
            "risk_level": risk_level if risk_level in {"low", "medium", "high"} else "medium",
            "confidence": raw_item.get("confidence"),
            "evidence_refs": [str(item) for item in raw_item.get("evidence_refs") or refs],
            "payload": raw_item.get("payload") if isinstance(raw_item.get("payload"), dict) else {},
        }
        try:
            suggestions.append(ProposalSuggestion.model_validate(normalized))
        except ValidationError as exc:
            warnings.append(f"Skipped invalid proposal suggestion: {exc.errors()[0]['msg']}")
    return suggestions


def default_expand_target_path(request: PlanningExpandRequest) -> str:
    path = PurePosixPath(request.current_file)
    stem = path.stem
    parent = path.parent
    if request.mode == "chapter_to_scene_list":
        return str(parent / f"{stem}_场景.md")
    return str(parent / f"{scene_list_prefix(stem)}_场景NN_beatMM.md")


def scene_list_prefix(stem: str) -> str:
    for suffix in ("_场景", "_场景列表", "-场景", "-场景列表"):
        if stem.endswith(suffix):
            return stem[: -len(suffix)]
    return stem


def load_json_object(raw_text: str) -> dict | None:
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


def token_usage_from_dict(token_usage: dict) -> TokenUsage:
    return TokenUsage(
        prompt_tokens=token_usage.get("prompt_tokens"),
        completion_tokens=token_usage.get("completion_tokens"),
        total_tokens=token_usage.get("total_tokens"),
        raw=token_usage,
    )


def provider_result_payload(result: ProviderResult) -> dict[str, Any]:
    return {
        "model": result.model,
        "text": result.text,
        "token_usage": result.token_usage,
        "raw": result.raw,
    }


def evidence_refs(retrieval_context: RetrieveContextResponse) -> list[str]:
    refs = [asset.file_path for asset in retrieval_context.planning_assets]
    refs.extend(hit.file_path for hit in retrieval_context.hits)
    return dedupe_preserve_order(refs)


def dedupe_preserve_order(items: list[str]) -> list[str]:
    seen = set()
    output = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            output.append(item)
    return output
