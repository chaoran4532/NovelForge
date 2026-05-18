import json
import re
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from .ai_tells import analyze_ai_tells
from .patches import build_patch
from .prompts import build_continue_prompt, format_planning_constraints
from .providers.base import GenerationProvider, ProviderResult
from .retrieval import HybridRetriever
from .schemas import (
    GenerationRequest,
    GenerationResponse,
    Patch,
    PlanningReviewResult,
    ProposalSuggestion,
    RetrieveContextRequest,
    RetrieveContextResponse,
    TokenUsage,
)
from .trace_store import TraceStore
from .workflows.context_policy import ContextPolicyResult, run_context_policy
from .workflows.evidence_pack import EvidencePack
from .workflows.runtime import route_on_error


MAX_RETRY_COUNT = 1


class ContinueWritingState(TypedDict, total=False):
    request: GenerationRequest
    provider: GenerationProvider
    retriever: HybridRetriever
    model: str
    max_output_tokens: int
    trace_store: TraceStore
    request_plan: dict[str, Any]
    retrieval_request: RetrieveContextRequest
    retrieval_context: RetrieveContextResponse
    context_policy_result: ContextPolicyResult
    evidence_pack: EvidencePack
    linked_entities: list[dict[str, Any]]
    chapter_intent: dict[str, Any]
    context_package: dict[str, Any]
    planning_constraints: list[dict[str, Any]]
    rule_stack: dict[str, Any]
    writer_prompt: list[dict[str, str]]
    writer_result: ProviderResult
    retry_count: int
    patch: Patch
    deterministic_findings: list[dict[str, Any]]
    auto_linked_text: str
    patch_safety_findings: list[dict[str, Any]]
    reviewer_prompt: list[dict[str, str]]
    reviewer_result: ProviderResult
    planning_review: PlanningReviewResult
    response_patch: Patch
    token_usage: TokenUsage
    response: GenerationResponse
    error: Exception


EXPLANATORY_PREFIXES = (
    "以下是",
    "下面是",
    "我将",
    "我会",
    "这段续写",
    "续写如下",
    "当然",
)


async def run_continue_writing_graph(
    request: GenerationRequest,
    *,
    provider: GenerationProvider,
    retriever: HybridRetriever,
    model: str,
    max_output_tokens: int,
    trace_store: TraceStore,
) -> GenerationResponse:
    graph = build_continue_writing_state_graph()
    final_state = await graph.ainvoke(
        {
            "request": request,
            "provider": provider,
            "retriever": retriever,
            "model": model,
            "max_output_tokens": max_output_tokens,
            "trace_store": trace_store,
        }
    )
    return final_state["response"]


def build_continue_writing_state_graph():
    builder = StateGraph(ContinueWritingState)
    builder.add_node("request_planner", request_planner_node)
    builder.add_node("retrieve_context", retrieve_context_node)
    builder.add_node("entity_linking", entity_linking_node)
    builder.add_node("chapter_intent", chapter_intent_node)
    builder.add_node("context_composer", context_composer_node)
    builder.add_node("planning_constraints", planning_constraints_node)
    builder.add_node("rule_stack_builder", rule_stack_builder_node)
    builder.add_node("writer", writer_node)
    builder.add_node("patch_builder", patch_builder_node)
    builder.add_node("enhanced_reviewer", enhanced_reviewer_node)
    builder.add_node("auto_linker", auto_linker_node)
    builder.add_node("patch_safety", patch_safety_node)
    builder.add_node("response_builder", response_builder_node)
    builder.add_node("save_trace", save_trace_node)
    builder.add_node("error_response", error_response_node)

    builder.add_edge(START, "request_planner")
    builder.add_edge("request_planner", "retrieve_context")
    builder.add_conditional_edges(
        "retrieve_context",
        route_after_retrieve_context,
        {"error_response": "error_response", "entity_linking": "entity_linking"},
    )
    builder.add_edge("entity_linking", "chapter_intent")
    builder.add_conditional_edges(
        "chapter_intent",
        lambda state: route_on_error(state, "context_composer"),
        {"context_composer": "context_composer", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "context_composer",
        lambda state: route_on_error(state, "planning_constraints"),
        {"planning_constraints": "planning_constraints", "error_response": "error_response"},
    )
    builder.add_conditional_edges(
        "planning_constraints",
        route_after_planning_constraints,
        {"error_response": "error_response", "rule_stack_builder": "rule_stack_builder"},
    )
    builder.add_conditional_edges(
        "rule_stack_builder",
        route_after_rule_stack_builder,
        {"error_response": "error_response", "writer": "writer"},
    )
    builder.add_conditional_edges(
        "writer",
        route_after_writer,
        {"error_response": "error_response", "patch_builder": "patch_builder"},
    )
    builder.add_conditional_edges(
        "patch_builder",
        route_after_patch_builder,
        {"error_response": "error_response", "enhanced_reviewer": "enhanced_reviewer"},
    )
    builder.add_conditional_edges(
        "enhanced_reviewer",
        route_after_reviewer,
        {
            "error_response": "error_response",
            "writer": "writer",
            "auto_linker": "auto_linker",
        },
    )
    builder.add_edge("auto_linker", "patch_safety")
    builder.add_conditional_edges(
        "patch_safety",
        route_after_patch_safety,
        {"error_response": "error_response", "response_builder": "response_builder"},
    )
    builder.add_conditional_edges(
        "response_builder",
        route_after_response_builder,
        {"error_response": "error_response", "save_trace": "save_trace"},
    )
    builder.add_edge("save_trace", END)
    builder.add_edge("error_response", END)
    return builder.compile(name="ContinueWritingGraph")


def request_planner_node(state: ContinueWritingState) -> dict[str, Any]:
    request_plan = build_request_plan(state["request"])
    return {"request_plan": request_plan}


async def retrieve_context_node(state: ContinueWritingState) -> dict[str, Any]:
    retrieval_request = build_retrieval_request(state["request"], state["request_plan"])
    try:
        context_result = await run_context_policy(
            request=state["request"],
            retriever=state["retriever"],
            task_type="continue_current_file",
            query=retrieval_request.query,
            target_scope={
                "current_file": state["request"].current_file,
            },
            request_id_suffix="retrieval",
            max_context_chars=retrieval_request.max_context_chars,
            limit=retrieval_request.limit,
        )
        retrieval_context = context_result.retrieval_context
    except Exception as exc:
        return {
            "retrieval_request": retrieval_request,
            "error": exc,
        }
    return {
        "retrieval_request": context_result.retrieval_request,
        "retrieval_context": retrieval_context,
        "context_policy_result": context_result,
        "evidence_pack": context_result.evidence_pack,
    }


def chapter_intent_node(state: ContinueWritingState) -> dict[str, Any]:
    try:
        chapter_intent = build_chapter_intent(
            state["request"],
            state["request_plan"],
            state["retrieval_context"],
        )
    except Exception as exc:
        return {"error": exc}
    return {"chapter_intent": chapter_intent}


def context_composer_node(state: ContinueWritingState) -> dict[str, Any]:
    try:
        context_package = build_context_package(
            state["request"],
            state["retrieval_context"],
            state.get("linked_entities") or [],
            state["chapter_intent"],
        )
    except Exception as exc:
        return {"error": exc}
    return {"context_package": context_package}


def planning_constraints_node(state: ContinueWritingState) -> dict[str, Any]:
    try:
        planning_constraints = build_planning_constraints(state["retrieval_context"])
    except Exception as exc:
        return {"error": exc}
    return {
        "planning_constraints": planning_constraints,
    }


def rule_stack_builder_node(state: ContinueWritingState) -> dict[str, Any]:
    try:
        rule_stack = build_rule_stack(
            state["request"],
            state["planning_constraints"],
            state["chapter_intent"],
        )
        writer_prompt = build_continue_prompt(
            state["request"],
            state["retrieval_context"],
            state.get("evidence_pack"),
            state["request_plan"],
            state["planning_constraints"],
            state["chapter_intent"],
            state["context_package"],
            rule_stack,
        )
    except Exception as exc:
        return {"error": exc}
    return {
        "rule_stack": rule_stack,
        "writer_prompt": writer_prompt,
    }


async def writer_node(state: ContinueWritingState) -> dict[str, Any]:
    prompt = list(state["writer_prompt"])
    retry_count = state.get("retry_count", 0)
    if retry_count > 0:
        retry_note = _build_retry_note(state)
        prompt[-1]["content"] += retry_note
    try:
        writer_result = await state["provider"].generate(
            prompt,
            model=state["model"],
            max_output_tokens=state["max_output_tokens"],
        )
    except Exception as exc:
        return {"error": exc}
    return {"writer_result": writer_result, "retry_count": retry_count + 1}


def _build_retry_note(state: ContinueWritingState) -> str:
    planning_review = state.get("planning_review")
    deterministic = state.get("deterministic_findings") or []
    parts: list[str] = []
    if planning_review:
        parts.append(f"\n\n[修订请求] 上一版被 reviewer 标记为 {planning_review.status}。")
        if planning_review.summary:
            parts.append(f"Reviewer 摘要：{planning_review.summary}")
        if planning_review.warnings:
            parts.append("Reviewer warnings：")
            for w in planning_review.warnings[:5]:
                parts.append(f"  - {w}")
    if deterministic:
        fail_findings = [f for f in deterministic if f.get("severity") == "fail"]
        ai_tell_findings = [f for f in deterministic if str(f.get("code", "")).startswith("ai_tell_")]
        if fail_findings:
            parts.append("确定性检查问题：")
            for f in fail_findings:
                parts.append(f"  - {f.get('message', f.get('code', ''))}")
        if ai_tell_findings:
            parts.append("AI 腔检测建议：")
            for f in ai_tell_findings[:5]:
                parts.append(f"  - {f.get('message', f.get('code', ''))}")
    return "\n".join(parts) if parts else "\n\n[修订请求] 请根据 reviewer 反馈修正上一版内容。"


def patch_builder_node(state: ContinueWritingState) -> dict[str, Any]:
    generated_text = state["writer_result"].text
    try:
        patch = build_patch(state["request"], generated_text)
        deterministic_findings = deterministic_review(
            state["request"],
            generated_text,
            state["retrieval_context"],
            patch,
        )
        reviewer_prompt = build_enhanced_reviewer_prompt(
            state["request"],
            state["retrieval_context"],
            state.get("evidence_pack"),
            state["planning_constraints"],
            state["chapter_intent"],
            state["context_package"],
            state["rule_stack"],
            state["linked_entities"],
            generated_text,
            patch,
            deterministic_findings,
        )
    except Exception as exc:
        return {"error": exc}
    return {
        "patch": patch,
        "deterministic_findings": deterministic_findings,
        "reviewer_prompt": reviewer_prompt,
    }


async def enhanced_reviewer_node(state: ContinueWritingState) -> dict[str, Any]:
    try:
        reviewer_result = await state["provider"].generate(
            state["reviewer_prompt"],
            model=state["model"],
            max_output_tokens=1200,
        )
        planning_review = parse_planning_review(
            reviewer_result.text,
            state.get("deterministic_findings") or [],
            state["retrieval_context"],
        )
    except Exception as exc:
        return {"error": exc}
    return {"reviewer_result": reviewer_result, "planning_review": planning_review}


def auto_linker_node(state: ContinueWritingState) -> dict[str, Any]:
    generated_text = state["writer_result"].text
    linked_entities = state.get("linked_entities") or []
    try:
        auto_linked = _apply_auto_linking(generated_text, linked_entities)
    except Exception as exc:
        return {"error": exc}
    return {"auto_linked_text": auto_linked}


def _apply_auto_linking(text: str, linked_entities: list[dict[str, Any]]) -> str:
    if not linked_entities:
        return text
    MAX_LINKS = 3
    linked_count = 0
    result = text
    for entity in linked_entities:
        name = entity.get("name", "")
        if len(name) < 2 or f"[[{name}]]" in result:
            continue
        if linked_count >= MAX_LINKS:
            break
        if name in result:
            result = result.replace(name, f"[[{name}]]", 1)
            linked_count += 1
    return result


def patch_safety_node(state: ContinueWritingState) -> dict[str, Any]:
    request = state["request"]
    patch = state["patch"]
    auto_linked = state.get("auto_linked_text") or state["writer_result"].text
    findings: list[dict[str, Any]] = []

    if auto_linked != state["writer_result"].text:
        updated_patch = _rebuild_patch_with_text(patch, auto_linked)
        patch = updated_patch
    else:
        updated_patch = patch

    if not auto_linked.strip():
        findings.append({"severity": "fail", "code": "empty_text", "message": "Generated text is empty after processing."})

    for op in updated_patch.operations:
        if op.type == "insert_text" and (op.line is None or op.ch is None):
            findings.append({"severity": "fail", "code": "invalid_cursor", "message": "Insert operation missing valid cursor position."})
        if op.type == "replace_range" and (op.start is None or op.end is None):
            findings.append({"severity": "fail", "code": "invalid_range", "message": "Replace operation missing valid range."})

    if updated_patch.target_file != request.current_file:
        findings.append({"severity": "fail", "code": "target_mismatch", "message": "Patch target differs from request file."})

    return {
        "patch": updated_patch,
        "auto_linked_text": auto_linked,
        "patch_safety_findings": findings,
    }


def _rebuild_patch_with_text(patch: Patch, new_text: str) -> Patch:
    new_operations = []
    for op in patch.operations:
        new_operations.append(op.model_copy(update={"text": new_text, "new_text": new_text}))
    return patch.model_copy(update={"operations": new_operations})


def route_after_patch_safety(state: ContinueWritingState) -> str:
    if state.get("error"):
        return "error_response"
    findings = state.get("patch_safety_findings") or []
    if any(f.get("severity") == "fail" for f in findings):
        return "error_response"
    return "response_builder"


def response_builder_node(state: ContinueWritingState) -> dict[str, Any]:
    try:
        base_findings = state.get("deterministic_findings") or []
        patch_findings = state.get("patch_safety_findings") or []
        if patch_findings:
            planning_review = parse_planning_review(
                state["reviewer_result"].text,
                base_findings + patch_findings,
                state["retrieval_context"],
            )
        else:
            planning_review = state.get("planning_review") or parse_planning_review(
                state["reviewer_result"].text,
                base_findings,
                state["retrieval_context"],
            )
        linked_text = state.get("auto_linked_text") or state["writer_result"].text
        response_patch = patch_for_review(state["patch"], planning_review)
        if linked_text != state["writer_result"].text:
            response_patch = _rebuild_patch_with_text(response_patch, linked_text)
        token_usage = combine_token_usage(
            state["writer_result"].token_usage,
            state["reviewer_result"].token_usage,
        )
        response = build_success_response(
            state["request"],
            linked_text,
            response_patch,
            state["retrieval_context"],
            planning_review,
            token_usage,
        )
    except Exception as exc:
        return {"error": exc}
    return {
        "planning_review": planning_review,
        "response_patch": response_patch,
        "token_usage": token_usage,
        "response": response,
    }


def save_trace_node(state: ContinueWritingState) -> dict[str, Any]:
    response = state["response"]
    state["trace_store"].save(build_success_trace_payload(state), trace_id=state["request"].request_id)
    return {"response": response}


def error_response_node(state: ContinueWritingState) -> dict[str, Any]:
    request = state["request"]
    error = state.get("error") or RuntimeError("ContinueWritingGraph failed.")
    retrieval_context = state.get("retrieval_context")
    response = GenerationResponse(
        status="error",
        edit_kind=None,
        summary="ContinueWritingGraph failed; no edits were applied.",
        generated_text="",
        patch=None,
        warnings=[str(error), *(retrieval_context.warnings if retrieval_context else [])],
        trace_id=request.request_id,
        retrieval_context=retrieval_context,
    )
    state["trace_store"].save(
        {
            **build_trace_payload(state),
            "error": {
                "type": error.__class__.__name__,
                "message": str(error),
            },
            "final_response": response.model_dump(),
        },
        trace_id=request.request_id,
    )
    return {"response": response}


def route_after_retrieve_context(state: ContinueWritingState) -> str:
    if state.get("error"):
        return "error_response"
    return "entity_linking"


def entity_linking_node(state: ContinueWritingState) -> dict[str, Any]:
    retrieval_context = state["retrieval_context"]
    linked = _extract_linked_entities(retrieval_context)
    return {"linked_entities": linked, "retry_count": state.get("retry_count", 0)}


def _extract_linked_entities(retrieval_context: RetrieveContextResponse) -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    seen: set[str] = set()
    for hit in retrieval_context.hits:
        for name in hit.matched_entities:
            if name not in seen:
                seen.add(name)
                entities.append({
                    "name": name,
                    "file_path": hit.file_path,
                    "score": hit.score,
                })
    entities.sort(key=lambda e: e["score"], reverse=True)
    return entities[:20]


def route_after_planning_constraints(state: ContinueWritingState) -> str:
    if state.get("error"):
        return "error_response"
    return "rule_stack_builder"


def route_after_rule_stack_builder(state: ContinueWritingState) -> str:
    if state.get("error"):
        return "error_response"
    return "writer"


def route_after_writer(state: ContinueWritingState) -> str:
    if state.get("error"):
        return "error_response"
    return "patch_builder"


def route_after_patch_builder(state: ContinueWritingState) -> str:
    if state.get("error"):
        return "error_response"
    return "enhanced_reviewer"


def route_after_reviewer(state: ContinueWritingState) -> str:
    if state.get("error"):
        return "error_response"
    planning_review = state.get("planning_review")
    retry_count = state.get("retry_count", 0)
    if planning_review and planning_review.status == "fail" and retry_count <= MAX_RETRY_COUNT:
        return "writer"
    return "auto_linker"


def route_after_response_builder(state: ContinueWritingState) -> str:
    if state.get("error"):
        return "error_response"
    return "save_trace"


def build_trace_payload(state: ContinueWritingState) -> dict[str, Any]:
    retrieval_request = state.get("retrieval_request")
    retrieval_context = state.get("retrieval_context")
    context_policy_result = state.get("context_policy_result")
    evidence_pack = state.get("evidence_pack")
    return {
        "request": state["request"].model_dump(),
        "runner": {
            "engine": "langgraph",
            "graph": "ContinueWritingGraph",
        },
        "stages": [
            "Request Planner",
            "Retrieve Context",
            "Entity Linking",
            "Chapter Intent",
            "Context Composer",
            "Planning Constraints",
            "Rule Stack Builder",
            "Writer",
            "Patch Builder",
            "Enhanced Reviewer",
            "Auto Linker",
            "Patch Safety",
            "Trace Payload",
        ],
        "request_planner": state.get("request_plan"),
        "retrieval": {
            "request": retrieval_request.model_dump() if retrieval_request else None,
            "response": retrieval_context.model_dump() if retrieval_context else None,
        },
        "context_policy": context_policy_result.to_trace() if context_policy_result else None,
        "evidence_pack": evidence_pack.to_trace() if evidence_pack else None,
        "chapter_runtime": {
            "chapter_intent": state.get("chapter_intent"),
            "context_package": state.get("context_package"),
            "rule_stack": state.get("rule_stack"),
        },
        "planning_constraints": state.get("planning_constraints", []),
        "writer": {
            "prompt": state.get("writer_prompt", []),
            "model": state["model"],
        },
    }


def build_success_trace_payload(state: ContinueWritingState) -> dict[str, Any]:
    trace_payload = build_trace_payload(state)
    return {
        **trace_payload,
        "writer": {
            **trace_payload["writer"],
            "result": provider_result_payload(state["writer_result"], include_text=True),
        },
        "patch_builder": {
            "patch": state["patch"].model_dump(),
        },
        "planning_reviewer": {
            "deterministic_findings": state["deterministic_findings"],
            "prompt": state["reviewer_prompt"],
            "result": provider_result_payload(state["reviewer_result"], include_text=True),
            "planning_review": state["planning_review"].model_dump(),
        },
        "token_usage": {
            "writer": state["writer_result"].token_usage,
            "reviewer": state["reviewer_result"].token_usage,
            "combined": state["token_usage"].model_dump(),
        },
        "final_response": state["response"].model_dump(),
    }


def build_request_plan(request: GenerationRequest) -> dict[str, Any]:
    user_prompt = request.user_prompt.strip()
    nearby = clamp_whitespace(request.nearby_text)[-1200:]
    query_parts = [part for part in [user_prompt, nearby, request.current_file] if part]
    return {
        "intent": "continue_writing",
        "query": clamp_whitespace(" ".join(query_parts))[:1600],
        "current_file": request.current_file,
        "cursor": {
            "line": request.cursor_position.line,
            "ch": request.cursor_position.ch,
        },
        "needs": [
            "chapter_goal",
            "scene_or_beat",
            "linked_entities",
            "recent_draft_context",
        ],
    }


def build_retrieval_request(request: GenerationRequest, request_plan: dict[str, Any]) -> RetrieveContextRequest:
    query = request_plan.get("query") or request.user_prompt or request.nearby_text or request.current_file
    return RetrieveContextRequest(
        request_id=f"{request.request_id}-retrieval",
        query=query,
        current_file=request.current_file,
        selection=request.selection,
        nearby_text=request.nearby_text,
        limit=12,
        max_context_chars=10000,
        include_debug=True,
    )


def build_chapter_intent(
    request: GenerationRequest,
    request_plan: dict[str, Any],
    retrieval_context: RetrieveContextResponse,
) -> dict[str, Any]:
    user_goal = request.user_prompt.strip()
    planning_goal = first_non_empty(
        [
            asset.summary or asset.title
            for asset in retrieval_context.planning_assets
            if asset.asset_type in {"chapter_goal", "chapter_outline", "scene_list", "scene_beat", "beat"}
        ]
    )
    goal = user_goal or planning_goal or "基于当前正文和检索上下文自然续写当前章节。"
    must_keep = [
        item
        for item in [
            request.current_file,
            *[
                f"{asset.title} ({asset.file_path})"
                for asset in retrieval_context.planning_assets[:4]
                if asset.title or asset.file_path
            ],
        ]
        if item
    ][:5]
    return {
        "goal": clamp_whitespace(goal)[:240],
        "query": request_plan.get("query"),
        "must_keep": must_keep,
        "must_avoid": [
            "不要把未确认的新设定写成既定事实。",
            "不要静默覆盖已检索到的人物状态、时间线或规划目标。",
            "不要用解释性前缀或总结性旁白替代正文推进。",
        ],
        "style_focus": [
            "中文网文正文节奏，优先动作、对话、感官细节。",
            "避免段落长度过度均匀、模糊套话、公式化转折和连续同构句。",
        ],
    }


def build_context_package(
    request: GenerationRequest,
    retrieval_context: RetrieveContextResponse,
    linked_entities: list[dict[str, Any]],
    chapter_intent: dict[str, Any],
) -> dict[str, Any]:
    selected_context: list[dict[str, str]] = []
    for asset in retrieval_context.planning_assets[:6]:
        selected_context.append(
            {
                "source": asset.file_path,
                "reason": f"planning_asset:{asset.asset_type}",
                "excerpt": clamp_whitespace(asset.summary or asset.title or "")[:240],
            }
        )
    for hit in retrieval_context.hits[:6]:
        selected_context.append(
            {
                "source": hit.file_path,
                "reason": ",".join(hit.sources) if hit.sources else "retrieval_hit",
                "excerpt": clamp_whitespace(hit.snippet)[:240],
            }
        )
    if request.nearby_text:
        selected_context.append(
            {
                "source": request.current_file,
                "reason": "cursor_nearby_text",
                "excerpt": clamp_whitespace(request.nearby_text)[-240:],
            }
        )
    entity_names = [str(entity.get("name")) for entity in linked_entities[:8] if entity.get("name")]
    return {
        "goal": chapter_intent.get("goal"),
        "selected_context": selected_context[:12],
        "linked_entities": entity_names,
        "warnings": retrieval_context.warnings,
    }


CONSTRAINT_PRIORITY = {
    "scene_beat": 0,
    "beat": 0,
    "scene": 1,
    "scene_outline": 1,
    "scene_list": 1,
    "chapter_goal": 2,
    "chapter_outline": 2,
    "volume_outline": 3,
    "world": 4,
    "character_arc": 4,
    "plotline": 4,
    "series_outline": 5,
}


def build_planning_constraints(retrieval_context: RetrieveContextResponse) -> list[dict[str, Any]]:
    constraints: list[dict[str, Any]] = []
    seen: set[str] = set()

    for asset in retrieval_context.planning_assets:
        key = f"asset:{asset.id}"
        if key in seen:
            continue
        seen.add(key)
        constraints.append(
            {
                "source": "planning_assets",
                "planning_asset_id": asset.id,
                "asset_type": asset.asset_type,
                "title": asset.title,
                "file_path": asset.file_path,
                "summary": asset.summary,
                "depth": asset.depth,
                "direction": asset.direction,
                "project_name": asset.project_name,
                "volume_no": asset.volume_no,
                "chapter_no": asset.chapter_no,
                "scene_no": asset.scene_no,
                "beat_no": asset.beat_no,
                "priority": CONSTRAINT_PRIORITY.get(asset.asset_type, 9),
            }
        )

    for hit in retrieval_context.hits:
        asset_type = str(hit.metadata.get("asset_type") or "")
        if not asset_type:
            continue
        planning_asset_id = hit.metadata.get("planning_asset_id")
        key = f"asset:{planning_asset_id}" if planning_asset_id else f"hit:{asset_type}:{hit.file_path}"
        if key in seen:
            continue
        seen.add(key)
        constraints.append(
            {
                "source": "retrieval_hits",
                "planning_asset_id": planning_asset_id,
                "asset_type": asset_type,
                "title": hit.metadata.get("heading") or hit.file_path,
                "file_path": hit.file_path,
                "summary": hit.snippet,
                "depth": hit.metadata.get("planning_depth"),
                "direction": hit.metadata.get("planning_direction"),
                "project_name": hit.metadata.get("project_name"),
                "volume_no": hit.metadata.get("volume_no"),
                "chapter_no": hit.metadata.get("chapter_no"),
                "scene_no": hit.metadata.get("scene_no"),
                "beat_no": hit.metadata.get("beat_no"),
                "priority": CONSTRAINT_PRIORITY.get(asset_type, 9),
            }
        )

    constraints.sort(
        key=lambda item: (
            int(item.get("priority") or 9),
            int(item.get("depth") or 0),
            str(item.get("file_path") or ""),
        )
    )
    return constraints[:20]


def build_rule_stack(
    request: GenerationRequest,
    planning_constraints: list[dict[str, Any]],
    chapter_intent: dict[str, Any],
) -> dict[str, Any]:
    planning_rules = []
    for item in planning_constraints[:6]:
        title = item.get("title") or item.get("file_path") or item.get("asset_type") or "planning"
        summary = clamp_whitespace(str(item.get("summary") or ""))
        planning_rules.append(f"{title}: {summary}" if summary else str(title))
    return {
        "hard_rules": [
            "只输出可直接进入正文的内容。",
            "尊重作者当前文件和光标位置，不更改目标文件。",
            "新事实、新关系和规划偏离必须通过 reviewer/proposal 暴露，不得静默固化。",
        ],
        "planning_rules": planning_rules,
        "user_rules": [request.user_prompt.strip()] if request.user_prompt.strip() else [],
        "style_rules": [
            "减少抽象总结和报告式判断。",
            "少用似乎、仿佛、某种意义上等模糊套话。",
            "避免段落同长、连续同开头句和公式化转折词。",
            *[str(item) for item in chapter_intent.get("style_focus", [])[:3]],
        ],
    }


def deterministic_review(
    request: GenerationRequest,
    generated_text: str,
    retrieval_context: RetrieveContextResponse,
    patch: Patch,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    stripped = generated_text.strip()
    if not stripped:
        findings.append(finding("fail", "empty_output", "Writer returned empty output."))
    if "```" in generated_text:
        findings.append(finding("fail", "code_fence_leak", "Writer output contains a Markdown code fence."))
    if starts_with_explanatory_prefix(stripped):
        findings.append(
            finding("warning", "explanatory_prefix", "Writer output appears to include explanatory framing.")
        )
    findings.extend(analyze_ai_tells(generated_text))
    link_count = generated_text.count("[[")
    cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", generated_text))
    if link_count >= 4 and (cjk_chars == 0 or link_count / max(cjk_chars, 1) > 0.025):
        findings.append(finding("warning", "high_wikilink_density", "[[双链]] density is higher than expected."))
    asset_types = {asset.asset_type for asset in retrieval_context.planning_assets}
    asset_types.update(
        str(hit.metadata.get("asset_type"))
        for hit in retrieval_context.hits
        if hit.metadata.get("asset_type")
    )
    if not any(asset_type in asset_types for asset_type in ("chapter_goal", "chapter_outline")):
        findings.append(
            finding("warning", "missing_chapter_goal", "No chapter goal planning asset was retrieved.")
        )
    if not any(asset_type in asset_types for asset_type in ("scene", "scene_outline", "scene_list", "scene_beat", "beat")):
        findings.append(finding("warning", "missing_scene_or_beat", "No scene or beat planning asset was retrieved."))
    if patch.target_file != request.current_file:
        findings.append(finding("fail", "patch_target_mismatch", "Patch target file differs from the request file."))
    if len(patch.operations) != 1 or patch.operations[0].type != "insert_text":
        findings.append(
            finding("fail", "patch_range_abnormal", "Continue patch must contain one cursor insert operation.")
        )
    else:
        operation = patch.operations[0]
        if operation.line != request.cursor_position.line or operation.ch != request.cursor_position.ch:
            findings.append(
                finding("fail", "patch_range_abnormal", "Continue patch insert position differs from the cursor.")
            )
    return findings


def build_enhanced_reviewer_prompt(
    request: GenerationRequest,
    retrieval_context: RetrieveContextResponse,
    evidence_pack: EvidencePack | None,
    planning_constraints: list[dict[str, Any]],
    chapter_intent: dict[str, Any],
    context_package: dict[str, Any],
    rule_stack: dict[str, Any],
    linked_entities: list[dict[str, Any]],
    generated_text: str,
    patch: Patch,
    deterministic_findings: list[dict[str, Any]],
) -> list[dict[str, str]]:
    entity_lines = []
    for e in linked_entities[:10]:
        entity_lines.append(f"- {e['name']} (see {e.get('file_path', '?')})")
    entity_list = "\n".join(entity_lines) if entity_lines else "(no linked entities found)"

    content = f"""You are the NovelForge Enhanced Reviewer. Perform three checks on the continuation text: planning alignment, factual grounding, consistency.

Return only JSON, no Markdown code blocks. JSON schema:
{{"status":"pass|warning|fail","summary":"one-line conclusion","warnings":["..."],"evidence_refs":["..."],"grounding_issues":["..."],"consistency_issues":["..."],"proposal_suggestions":[{{"proposal_type":"planning_deviation|new_fact|new_relation|planning_asset_update","target_path":"planning file path","summary":"suggestion","rationale":"why","risk_level":"low|medium|high","evidence_refs":["..."],"payload":{{}}}}]}}

Current file: {request.current_file}
Author request: {request.user_prompt.strip() or "(none)"}

Writing constraints (planning alignment):
{format_planning_constraints(planning_constraints)}

Chapter runtime contract:
{json.dumps({"chapter_intent": chapter_intent, "context_package": context_package, "rule_stack": rule_stack}, ensure_ascii=False)}

Linked entities:
{entity_list}

RAG / planning context / EvidencePack:
{evidence_pack.to_prompt_text() if evidence_pack else retrieval_context.packed_context or "(not retrieved)"}

Top hits:
{json.dumps([hit.model_dump() for hit in retrieval_context.hits[:8]], ensure_ascii=False)}

Writer output:
{generated_text}

Patch preview:
{json.dumps(patch.model_dump(), ensure_ascii=False)}

Deterministic reviewer findings:
{json.dumps(deterministic_findings, ensure_ascii=False)}

Three checks:
1. Planning alignment: does the text deviate from chapter_goal / scene_list / scene_beat.
2. Grounding: can the continuation be grounded in the retrieved context. Only flag as issue when clearly fabricating confirmed facts.
    3. Consistency: contradictions with existing lore, character relationships, timeline. List in consistency_issues.
    4. AI-tell / web-novel naturalness: review deterministic AI-tell findings and flag only concrete prose-quality residue, not personal taste.
5. Evidence refs: use EvidencePack ref_id values when citing conflicts, grounding issues, or proposal_suggestions. Treat hard as factual evidence, soft as cautious memory, and hint only as a retrieval lead.

Judgment:
- pass: all three checks pass, auto-apply.
- warning: minor issues, including AI-tell residue that can be polished after applying, auto-apply with warnings.
- fail: serious issues (fact conflicts, fabrication, unacceptable planning deviation), should not auto-apply.
- If deviation is potentially valuable, return planning_deviation proposal. If new facts are supplemented, return new_fact or new_relation proposal."""
    return [
        {
            "role": "system",
            "content": "You are the NovelForge Enhanced Reviewer. Perform planning alignment + factual grounding + consistency checks. Return only valid JSON.",
        },
        {"role": "user", "content": content},
    ]


def parse_planning_review(
    raw_text: str,
    deterministic_findings: list[dict[str, Any]],
    retrieval_context: RetrieveContextResponse,
) -> PlanningReviewResult:
    deterministic_status = deterministic_status_from_findings(deterministic_findings)
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError:
        return PlanningReviewResult(
            status="fail",
            summary="Planning reviewer returned invalid JSON.",
            warnings=[
                "Planning reviewer returned invalid JSON; patch preview is not auto-applied.",
                *finding_messages(deterministic_findings),
                *retrieval_context.warnings,
            ],
            evidence_refs=evidence_refs(retrieval_context),
            raw=raw_text,
        )
    status = payload.get("status")
    if status not in {"pass", "warning", "fail"}:
        status = "fail"
        payload.setdefault("warnings", [])
        payload["warnings"].append("Planning reviewer returned an unsupported status.")
    model_status = status
    final_status = strongest_status(deterministic_status, model_status)
    proposal_suggestions = proposal_suggestions_from_payload(
        payload,
        model_status=model_status,
        retrieval_context=retrieval_context,
    )
    warnings = [
        *finding_messages(deterministic_findings),
        *string_list(payload.get("warnings")),
        *retrieval_context.warnings,
    ]
    if final_status == "warning" and not warnings:
        warnings.append("Planning reviewer returned warning.")
    return PlanningReviewResult(
        status=final_status,
        summary=str(payload.get("summary") or default_review_summary(final_status)),
        warnings=dedupe_preserve_order(warnings),
        evidence_refs=dedupe_preserve_order(
            [*string_list(payload.get("evidence_refs")), *evidence_refs(retrieval_context)]
        ),
        proposal_suggestions=proposal_suggestions,
        raw=payload,
    )


def patch_for_review(patch: Patch, planning_review: PlanningReviewResult) -> Patch:
    warnings = dedupe_preserve_order([*patch.warnings, *planning_review.warnings])
    if planning_review.status == "fail":
        return patch.model_copy(update={"auto_apply": False, "warnings": warnings})
    return patch.model_copy(update={"auto_apply": True, "warnings": warnings})


def build_success_response(
    request: GenerationRequest,
    generated_text: str,
    patch: Patch,
    retrieval_context: RetrieveContextResponse,
    planning_review: PlanningReviewResult,
    token_usage: TokenUsage,
) -> GenerationResponse:
    status = "partial_success" if planning_review.status == "fail" else "success"
    summary = patch.summary
    if planning_review.status == "fail":
        summary = "Generated continuation needs review before applying."
    return GenerationResponse(
        status=status,
        edit_kind=patch.edit_kind,
        summary=summary,
        generated_text=generated_text,
        patch=patch,
        warnings=dedupe_preserve_order([*patch.warnings, *planning_review.warnings]),
        trace_id=request.request_id,
        token_usage=token_usage,
        retrieval_context=retrieval_context,
        planning_review=planning_review,
        proposal_suggestions=planning_review.proposal_suggestions,
    )


def proposal_suggestions_from_payload(
    payload: dict[str, Any],
    *,
    model_status: str,
    retrieval_context: RetrieveContextResponse,
) -> list[ProposalSuggestion]:
    if model_status not in {"warning", "fail"}:
        return []
    raw_items = payload.get("proposal_suggestions")
    if not isinstance(raw_items, list):
        return []
    suggestions: list[ProposalSuggestion] = []
    fallback_refs = evidence_refs(retrieval_context)
    fallback_target = fallback_refs[0] if fallback_refs else None
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            continue
        if raw_item.get("proposal_type") != "planning_deviation":
            continue
        evidence = string_list(raw_item.get("evidence_refs")) or fallback_refs
        risk_level = raw_item.get("risk_level")
        if risk_level not in {"low", "medium", "high"}:
            risk_level = "medium"
        payload_value = raw_item.get("payload")
        normalized = {
            "proposal_type": "planning_deviation",
            "target_path": raw_item.get("target_path") or fallback_target,
            "summary": str(raw_item.get("summary") or "建议检查正文与规划的偏离。"),
            "rationale": str(raw_item.get("rationale") or ""),
            "risk_level": risk_level,
            "evidence_refs": evidence,
            "payload": payload_value if isinstance(payload_value, dict) else {},
        }
        try:
            suggestions.append(ProposalSuggestion.model_validate(normalized))
        except Exception:
            continue
    return suggestions


def combine_token_usage(writer_usage: dict, reviewer_usage: dict) -> TokenUsage:
    def add_int(key: str) -> int | None:
        values = [usage.get(key) for usage in (writer_usage, reviewer_usage)]
        ints = [value for value in values if isinstance(value, int)]
        return sum(ints) if ints else None

    return TokenUsage(
        prompt_tokens=add_int("prompt_tokens"),
        completion_tokens=add_int("completion_tokens"),
        total_tokens=add_int("total_tokens"),
        raw={
            "writer": writer_usage,
            "reviewer": reviewer_usage,
        },
    )


def provider_result_payload(result: ProviderResult, *, include_text: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": result.model,
        "token_usage": result.token_usage,
        "raw": result.raw,
    }
    if include_text:
        payload["text"] = result.text
    return payload


def deterministic_status_from_findings(findings: list[dict[str, Any]]) -> str:
    severities = {item.get("severity") for item in findings}
    if "fail" in severities:
        return "fail"
    if "warning" in severities:
        return "warning"
    return "pass"


def strongest_status(left: str, right: str) -> str:
    order = {"pass": 0, "warning": 1, "fail": 2}
    return left if order[left] >= order[right] else right


def finding(severity: str, code: str, message: str) -> dict[str, Any]:
    return {
        "severity": severity,
        "code": code,
        "message": message,
    }


def finding_messages(findings: list[dict[str, Any]]) -> list[str]:
    return [str(item["message"]) for item in findings if item.get("message")]


def evidence_refs(retrieval_context: RetrieveContextResponse) -> list[str]:
    refs = [asset.file_path for asset in retrieval_context.planning_assets]
    refs.extend(hit.file_path for hit in retrieval_context.hits)
    return dedupe_preserve_order(refs)


def string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item is not None]


def first_non_empty(values: list[str | None]) -> str | None:
    for value in values:
        if value and str(value).strip():
            return str(value).strip()
    return None


def starts_with_explanatory_prefix(text: str) -> bool:
    normalized = text.lstrip(" \n\t：:")
    return any(normalized.startswith(prefix) for prefix in EXPLANATORY_PREFIXES)


def clamp_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def dedupe_preserve_order(items: list[str]) -> list[str]:
    seen = set()
    output = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            output.append(item)
    return output


def default_review_summary(status: str) -> str:
    if status == "pass":
        return "Planning review passed."
    if status == "warning":
        return "Planning review passed with warnings."
    return "Planning review failed."
