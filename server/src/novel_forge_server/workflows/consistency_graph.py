import json
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from novel_forge_server.schemas import (
    ConsistencyCheckRequest,
    ConsistencyCheckResponse,
    ConsistencyConflict,
    ProposalSuggestion,
    RetrieveContextRequest,
    RetrieveContextResponse,
    TokenUsage,
)

from .context_policy import ContextPolicyResult, run_context_policy
from .evidence_pack import EvidencePack
from .runtime import error_payload, load_json_object, route_on_error, workflow_trace_base
from .typing import WorkflowRuntime


CONSISTENCY_SYSTEM_PROMPT = """你是 NovelForge 的事实一致性检查器。
你的任务是检查给定文本中的事实主张是否与检索上下文（规划资产、已有正文、设定文档）存在冲突。

只返回 JSON 对象，不要输出 Markdown 代码块。

JSON schema:
{
  "conflicts": [
    {
      "severity": "critical | warning | info",
      "claim": "文本中的具体主张",
      "conflict_type": "fact_contradiction | timeline_issue | entity_inconsistency | planning_deviation | other",
      "description": "具体冲突描述以及为什么相互矛盾",
      "evidence_refs": ["证据文件路径"]
    }
  ],
  "proposal_suggestions": [
    {
      "proposal_type": "new_fact | new_relation | planning_deviation | planning_asset_update",
      "target_path": "相关文件路径",
      "summary": "建议摘要",
      "rationale": "为什么需要处理这个冲突",
      "risk_level": "low | medium | high",
      "evidence_refs": ["..."],
      "payload": {}
    }
  ],
  "warnings": []
}

检查规则：
- 如果文本补充了新信息但没有与现有设定冲突 → 不标记为冲突，可在 proposal_suggestions 中建议 new_fact。
- 如果文本直接否定了检索上下文中的已确认事实 → 标记 fact_contradiction（severity=critical）。
- 如果时间线/时间顺序不合理 → 标记 timeline_issue。
- 如果人物关系、状态与已有设定不符 → 标记 entity_inconsistency。
- 如果正文偏离规划但可能值得保留 → 标记 planning_deviation 并提 proposal。
- 不要编造冲突；只有在找到明确证据时才标记。
"""


class ConsistencyCheckState(TypedDict, total=False):
    request: ConsistencyCheckRequest
    runtime: WorkflowRuntime
    retrieval_request: RetrieveContextRequest
    retrieval_context: RetrieveContextResponse
    context_policy_result: ContextPolicyResult
    evidence_pack: EvidencePack
    prompt: list[dict[str, str]]
    provider_result: Any
    response: ConsistencyCheckResponse
    error: Exception


async def run_consistency_check_graph(
    request: ConsistencyCheckRequest,
    *,
    runtime: WorkflowRuntime,
) -> ConsistencyCheckResponse:
    graph = build_consistency_check_graph()
    final_state = await graph.ainvoke({"request": request, "runtime": runtime})
    return final_state["response"]


def build_consistency_check_graph():
    builder = StateGraph(ConsistencyCheckState)
    builder.add_node("retrieve_context", consistency_retrieve_context_node)
    builder.add_node("prompt_builder", consistency_prompt_builder_node)
    builder.add_node("provider", consistency_provider_node)
    builder.add_node("response_parser", consistency_response_parser_node)
    builder.add_node("save_trace", consistency_save_trace_node)
    builder.add_node("error_response", consistency_error_response_node)

    builder.add_edge(START, "retrieve_context")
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
    return builder.compile(name="ConsistencyCheckGraph")


async def consistency_retrieve_context_node(state: ConsistencyCheckState) -> dict[str, Any]:
    request = state["request"]
    retrieval_request = RetrieveContextRequest(
        request_id=f"{request.request_id}-consistency-retrieval",
        query=request.text[:1600],
        current_file=request.current_file,
        nearby_text=request.text[-1200:],
        limit=16,
        max_context_chars=12000,
        include_debug=True,
    )
    try:
        context_result = await run_context_policy(
            request=request,
            retriever=state["runtime"].retriever,
            task_type="consistency_check",
            query=retrieval_request.query,
            request_id_suffix="consistency-retrieval",
            max_context_chars=retrieval_request.max_context_chars,
            limit=retrieval_request.limit,
        )
        retrieval_context = context_result.retrieval_context
    except Exception as exc:
        return {"retrieval_request": retrieval_request, "error": exc}
    return {
        "retrieval_request": context_result.retrieval_request,
        "retrieval_context": retrieval_context,
        "context_policy_result": context_result,
        "evidence_pack": context_result.evidence_pack,
    }


def consistency_prompt_builder_node(state: ConsistencyCheckState) -> dict[str, Any]:
    request = state["request"]
    retrieval_context = state["retrieval_context"]
    try:
        prompt = build_consistency_prompt(request, retrieval_context, state.get("evidence_pack"))
    except Exception as exc:
        return {"error": exc}
    return {"prompt": prompt}


async def consistency_provider_node(state: ConsistencyCheckState) -> dict[str, Any]:
    runtime = state["runtime"]
    request = state["request"]
    try:
        provider_result = await runtime.provider.generate(
            state["prompt"],
            model=runtime.model,
            max_output_tokens=max(request.max_output_tokens or runtime.max_output_tokens, 2000),
            temperature=0.1,
        )
    except Exception as exc:
        return {"error": exc}
    return {"provider_result": provider_result}


def consistency_response_parser_node(state: ConsistencyCheckState) -> dict[str, Any]:
    try:
        response = parse_consistency_response(
            state["provider_result"].text,
            token_usage=state["provider_result"].token_usage,
            trace_id=state["request"].request_id,
            retrieval_context=state["retrieval_context"],
        )
    except Exception as exc:
        return {"error": exc}
    return {"response": response}


def consistency_save_trace_node(state: ConsistencyCheckState) -> dict[str, Any]:
    runtime = state["runtime"]
    runtime.trace_store.save(
        {
            **workflow_trace_base(
                graph="ConsistencyCheckGraph",
                stages=["Retrieve Context", "Prompt Builder", "Provider", "Response Parser", "Trace Payload"],
                request_payload=state["request"].model_dump(),
                model=runtime.model,
                workflow="consistency_check",
            ),
            "retrieval_context": state["retrieval_context"].model_dump(),
            "context_policy": state["context_policy_result"].to_trace() if state.get("context_policy_result") else None,
            "evidence_pack": state["evidence_pack"].to_trace() if state.get("evidence_pack") else None,
            "prompt": state.get("prompt", []),
            "response": state["response"].model_dump(),
        },
        trace_id=state["request"].request_id,
    )
    return {"response": state["response"]}


def consistency_error_response_node(state: ConsistencyCheckState) -> dict[str, Any]:
    request = state["request"]
    error = state.get("error") or RuntimeError("ConsistencyCheckGraph failed.")
    retrieval_context = state.get("retrieval_context")
    response = ConsistencyCheckResponse(
        status="error",
        conflicts=[],
        proposal_suggestions=[],
        warnings=[str(error), *(retrieval_context.warnings if retrieval_context else [])],
        trace_id=request.request_id,
        retrieval_context=retrieval_context,
    )
    state["runtime"].trace_store.save(
        {
            **workflow_trace_base(
                graph="ConsistencyCheckGraph",
                stages=[],
                request_payload=request.model_dump(),
                model=state["runtime"].model,
                workflow="consistency_check",
            ),
            "error": error_payload(error),
            "response": response.model_dump(),
        },
        trace_id=request.request_id,
    )
    return {"response": response}


def build_consistency_prompt(
    request: ConsistencyCheckRequest,
    retrieval_context: RetrieveContextResponse,
    evidence_pack: EvidencePack | None = None,
) -> list[dict[str, str]]:
    scope_label = {"selection": "选区", "paragraph": "段落", "chapter": "章节"}.get(request.scope, "段落")
    content = f"""检查以下{scope_label}文本与已有设定是否存在事实冲突。

当前文件：{request.current_file or "(未指定)"}

待检查文本：
--- text to check
{request.text}
--- end text to check

RAG / planning context / EvidencePack：
{evidence_pack.to_prompt_text() if evidence_pack else retrieval_context.packed_context or "(未检索到上下文)"}

输出要求：
- 只返回 JSON。
- 逐一列出确认的冲突，每条必须引用 EvidencePack ref_id 作为 evidence_refs。
- hard 可作为事实依据；soft 需要谨慎核对；hint 只作为召回线索，不能单独构成 confirmed 冲突。
- 如果没有冲突，返回空 conflicts 列表。
- 对于文本补充的新信息（不与现有设定矛盾），可以返回 new_fact 或 new_relation proposal_suggestions，但不标记为冲突。"""
    return [
        {"role": "system", "content": CONSISTENCY_SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


def parse_consistency_response(
    raw_text: str,
    *,
    token_usage: dict,
    trace_id: str,
    retrieval_context: RetrieveContextResponse,
) -> ConsistencyCheckResponse:
    payload = load_json_object(raw_text)
    warnings: list[str] = []

    if payload is None:
        return ConsistencyCheckResponse(
            status="partial_success",
            conflicts=[],
            proposal_suggestions=[],
            warnings=["Consistency check returned invalid JSON; showing raw output.", *retrieval_context.warnings],
            trace_id=trace_id,
            token_usage=token_usage_from_dict(token_usage),
            retrieval_context=retrieval_context,
        )

    conflicts = parse_conflicts(payload.get("conflicts"), warnings)
    proposal_suggestions = parse_check_proposals(payload.get("proposal_suggestions"), warnings, retrieval_context)
    warnings.extend(str(w) for w in payload.get("warnings") or [] if w)
    warnings.extend(retrieval_context.warnings)

    return ConsistencyCheckResponse(
        status="success" if conflicts or not warnings else "partial_success",
        conflicts=conflicts,
        proposal_suggestions=proposal_suggestions,
        warnings=dedupe_preserve_order(warnings),
        trace_id=trace_id,
        token_usage=token_usage_from_dict(token_usage),
        retrieval_context=retrieval_context,
    )


def parse_conflicts(raw_conflicts: Any, warnings: list[str]) -> list[ConsistencyConflict]:
    if not isinstance(raw_conflicts, list):
        return []
    conflicts: list[ConsistencyConflict] = []
    for raw in raw_conflicts:
        if not isinstance(raw, dict):
            continue
        severity = raw.get("severity")
        if severity not in {"critical", "warning", "info"}:
            severity = "warning"
        conflict_type = raw.get("conflict_type")
        if conflict_type not in {"fact_contradiction", "timeline_issue", "entity_inconsistency", "planning_deviation", "other"}:
            conflict_type = "other"
        try:
            conflicts.append(
                ConsistencyConflict(
                    severity=severity,
                    claim=str(raw.get("claim") or ""),
                    conflict_type=conflict_type,
                    description=str(raw.get("description") or ""),
                    evidence_refs=[str(r) for r in (raw.get("evidence_refs") or [])],
                )
            )
        except Exception:
            warnings.append("Skipped an invalid consistency conflict entry.")
    return conflicts


def parse_check_proposals(
    raw_items: Any,
    warnings: list[str],
    retrieval_context: RetrieveContextResponse,
) -> list[ProposalSuggestion]:
    if not isinstance(raw_items, list):
        return []
    refs = [asset.file_path for asset in retrieval_context.planning_assets]
    refs.extend(hit.file_path for hit in retrieval_context.hits)
    suggestions: list[ProposalSuggestion] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            continue
        proposal_type = raw_item.get("proposal_type")
        if proposal_type not in {"new_fact", "new_relation", "planning_deviation", "planning_asset_update"}:
            continue
        risk = raw_item.get("risk_level")
        normalized = {
            "proposal_type": proposal_type,
            "target_path": raw_item.get("target_path") or (refs[0] if refs else None),
            "summary": str(raw_item.get("summary") or ""),
            "rationale": str(raw_item.get("rationale") or ""),
            "risk_level": risk if risk in {"low", "medium", "high"} else "medium",
            "evidence_refs": [str(r) for r in (raw_item.get("evidence_refs") or refs)],
            "payload": raw_item.get("payload") if isinstance(raw_item.get("payload"), dict) else {},
        }
        try:
            suggestions.append(ProposalSuggestion.model_validate(normalized))
        except Exception:
            warnings.append("Skipped an invalid proposal suggestion in consistency check.")
    return suggestions


def token_usage_from_dict(token_usage: dict) -> TokenUsage:
    return TokenUsage(
        prompt_tokens=token_usage.get("prompt_tokens"),
        completion_tokens=token_usage.get("completion_tokens"),
        total_tokens=token_usage.get("total_tokens"),
        raw=token_usage,
    )


def dedupe_preserve_order(items: list[str]) -> list[str]:
    seen = set()
    output = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            output.append(item)
    return output
