import json
import re
from typing import Any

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
    request_plan = build_request_plan(request)
    retrieval_request = build_retrieval_request(request, request_plan)
    retrieval_context = await retriever.retrieve(retrieval_request)
    planning_constraints = build_planning_constraints(retrieval_context)
    writer_prompt = build_continue_prompt(request, retrieval_context, request_plan, planning_constraints)
    trace_payload: dict[str, Any] = {
        "request": request.model_dump(),
        "stages": [
            "Request Planner",
            "Retrieve Context",
            "Planning Constraints",
            "Writer",
            "Planning Reviewer",
            "Patch Builder",
            "Trace Payload",
        ],
        "request_planner": request_plan,
        "retrieval": {
            "request": retrieval_request.model_dump(),
            "response": retrieval_context.model_dump(),
        },
        "planning_constraints": planning_constraints,
        "writer": {
            "prompt": writer_prompt,
            "model": model,
        },
    }

    try:
        writer_result = await provider.generate(
            writer_prompt,
            model=model,
            max_output_tokens=max_output_tokens,
        )
        patch = build_patch(request, writer_result.text)
        deterministic_findings = deterministic_review(request, writer_result.text, retrieval_context, patch)
        reviewer_prompt = build_planning_reviewer_prompt(
            request,
            retrieval_context,
            planning_constraints,
            writer_result.text,
            patch,
            deterministic_findings,
        )
        reviewer_result = await provider.generate(
            reviewer_prompt,
            model=model,
            max_output_tokens=800,
        )
        planning_review = parse_planning_review(reviewer_result.text, deterministic_findings, retrieval_context)
        response_patch = patch_for_review(patch, planning_review)
        token_usage = combine_token_usage(writer_result.token_usage, reviewer_result.token_usage)
        response = build_success_response(
            request,
            writer_result.text,
            response_patch,
            retrieval_context,
            planning_review,
            token_usage,
        )
        trace_store.save(
            {
                **trace_payload,
                "writer": {
                    **trace_payload["writer"],
                    "result": provider_result_payload(writer_result, include_text=True),
                },
                "patch_builder": {
                    "patch": patch.model_dump(),
                },
                "planning_reviewer": {
                    "deterministic_findings": deterministic_findings,
                    "prompt": reviewer_prompt,
                    "result": provider_result_payload(reviewer_result, include_text=True),
                    "planning_review": planning_review.model_dump(),
                },
                "token_usage": {
                    "writer": writer_result.token_usage,
                    "reviewer": reviewer_result.token_usage,
                    "combined": token_usage.model_dump(),
                },
                "final_response": response.model_dump(),
            },
            trace_id=request.request_id,
        )
        return response
    except Exception as exc:
        response = GenerationResponse(
            status="error",
            edit_kind=None,
            summary="ContinueWritingGraph failed; no edits were applied.",
            generated_text="",
            patch=None,
            warnings=[str(exc), *retrieval_context.warnings],
            trace_id=request.request_id,
            retrieval_context=retrieval_context,
        )
        trace_store.save(
            {
                **trace_payload,
                "error": {
                    "type": exc.__class__.__name__,
                    "message": str(exc),
                },
                "final_response": response.model_dump(),
            },
            trace_id=request.request_id,
        )
        return response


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


def build_planning_reviewer_prompt(
    request: GenerationRequest,
    retrieval_context: RetrieveContextResponse,
    planning_constraints: list[dict[str, Any]],
    generated_text: str,
    patch: Patch,
    deterministic_findings: list[dict[str, Any]],
) -> list[dict[str, str]]:
    content = f"""你是 NovelForge Planning Reviewer。检查续写是否尊重章节目标、场景、beat、检索上下文和补丁边界。

只返回 JSON，不要输出 Markdown 代码块。JSON schema:
{{"status":"pass|warning|fail","summary":"一句话结论","warnings":["..."],"evidence_refs":["..."],"proposal_suggestions":[{{"proposal_type":"planning_deviation","target_path":"可选规划文件路径","summary":"建议摘要","rationale":"为什么需要反向更新规划","risk_level":"low|medium|high","evidence_refs":["..."],"payload":{{}}}}]}}

当前文件：{request.current_file}
作者要求：{request.user_prompt.strip() or "(无)"}

当前写作约束：
{format_planning_constraints(planning_constraints)}

RAG / planning context：
{retrieval_context.packed_context or "(未检索到)"}

Top hits：
{json.dumps([hit.model_dump() for hit in retrieval_context.hits[:8]], ensure_ascii=False)}

Writer output：
{generated_text}

Patch preview：
{json.dumps(patch.model_dump(), ensure_ascii=False)}

Deterministic reviewer findings：
{json.dumps(deterministic_findings, ensure_ascii=False)}

判定标准：
- pass: 可以自动应用。
- warning: 可以自动应用，但 response 必须透出 warnings。
- fail: 不应自动应用；事实、规划、格式或补丁边界存在严重问题。
- 明确检查 Writer output 是否偏离当前 chapter_goal、scene_list / scene、scene_beat。
- 如果正文偏离规划但可能值得保留，在 warning 或 fail 中返回 planning_deviation proposal_suggestions；不要为“缺少规划资产”本身生成 proposal_suggestions。"""
    return [
        {
            "role": "system",
            "content": "你是轻量规划审阅器，只返回完整可解析 JSON。",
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
