from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from typing import Any

from novel_forge_server.ai_tells import ai_tell_messages, analyze_ai_tells
from novel_forge_server.schemas import AgentChatRequest, ProposalSuggestion

from .agent_protocol import (
    AgentRun,
    AgentSpec,
    CoordinatorDecision,
    ReviewerFinding,
    ReviewerReport,
    RevisionBrief,
)
from .agent_tools import (
    dedupe_preserve_order,
    last_message_text,
    parse_proposal_suggestions,
    parse_write_chapter_result,
    string_list,
)
from .evidence_pack import EvidencePack
from .runtime import load_json_object, provider_result_payload
from .typing import WorkflowRuntime


REVIEWER_TIMEOUT_SECONDS = 45


WRITER_SPEC = AgentSpec(
    name="WriterAgent",
    role="生成章节草稿",
    system_prompt="你是 NovelForge 的受控章节写作 Agent，只输出有效 JSON。",
    temperature=0.3,
    max_output_tokens=6000,
    required_evidence_sections=["planning", "continuity", "style", "current_draft"],
)

CONTINUITY_SPEC = AgentSpec(
    name="ContinuityReviewerAgent",
    role="检查事实、时间线、角色状态和知情边界",
    system_prompt="你是 NovelForge 的连续性审校 Agent，只输出有效 JSON。",
    temperature=0.1,
    max_output_tokens=1600,
    required_evidence_sections=["continuity", "current_draft"],
)

PLANNING_SPEC = AgentSpec(
    name="PlanningAlignmentAgent",
    role="检查章节目标、场景列表和 scene beat 对齐",
    system_prompt="你是 NovelForge 的规划对齐审校 Agent，只输出有效 JSON。",
    temperature=0.1,
    max_output_tokens=1600,
    required_evidence_sections=["planning", "current_draft"],
)

STYLE_SPEC = AgentSpec(
    name="StyleReviewerAgent",
    role="检查 AI 腔、节奏、视角和网文可读性",
    system_prompt="你是 NovelForge 的文风审校 Agent，只输出有效 JSON。",
    temperature=0.1,
    max_output_tokens=1600,
    required_evidence_sections=["style", "current_draft"],
)


async def run_writer_agent(
    *,
    runtime: WorkflowRuntime,
    request: AgentChatRequest,
    chapter: dict[str, Any],
    evidence_pack: EvidencePack,
    previous_summary: str,
    revision_brief: RevisionBrief | None = None,
) -> tuple[dict[str, Any], AgentRun]:
    prompt = build_writer_messages(request, chapter, evidence_pack, previous_summary, revision_brief)
    result = await runtime.provider.generate(
        prompt,
        model=runtime.model,
        max_output_tokens=runtime.max_output_tokens,
        temperature=WRITER_SPEC.temperature,
    )
    draft = parse_write_chapter_result(result.text, chapter)
    run = AgentRun(
        agent_name=WRITER_SPEC.name,
        status="partial_success" if draft.get("warnings") else "success",
        input_summary=f"{chapter.get('chapter_label')} writer pass" + (" retry" if revision_brief else ""),
        output={key: draft.get(key) for key in ("chapter_title", "chapter_summary", "warnings")},
        warnings=string_list(draft.get("warnings")),
        token_usage=result.token_usage,
        provider_result=provider_result_payload(result, include_text=True),
    )
    return draft, run


async def run_parallel_reviewers(
    *,
    runtime: WorkflowRuntime,
    request: AgentChatRequest,
    chapter: dict[str, Any],
    draft: dict[str, Any],
    evidence_pack: EvidencePack,
) -> dict[str, ReviewerReport]:
    ai_tell_findings = analyze_ai_tells(str(draft.get("content") or ""))
    tasks = [
        _run_reviewer(CONTINUITY_SPEC, runtime, request, chapter, draft, evidence_pack, ai_tell_findings),
        _run_reviewer(PLANNING_SPEC, runtime, request, chapter, draft, evidence_pack, ai_tell_findings),
        _run_reviewer(STYLE_SPEC, runtime, request, chapter, draft, evidence_pack, ai_tell_findings),
    ]
    continuity, planning, style = await asyncio.gather(*tasks)
    if ai_tell_findings:
        style.warnings = dedupe_preserve_order([*style.warnings, *ai_tell_messages(ai_tell_findings)])
        style.findings.extend(
            ReviewerFinding(
                severity="medium" if item.get("severity") == "warning" else "low",
                category="style",
                message=str(item.get("message") or item.get("code") or "AI 腔检测命中。"),
                evidence_refs=["draft:content"],
                suggested_fix="减少抽象总结、模糊套话和连续同构句。",
            )
            for item in ai_tell_findings
        )
        if style.status == "pass":
            style.status = "warning"
        if style.raw is None:
            style.raw = {}
        if isinstance(style.raw, dict):
            style.raw = {**style.raw, "ai_tell_findings": ai_tell_findings}
    return {
        "continuity": continuity,
        "planning_alignment": planning,
        "style": style,
    }


def coordinate_reviews(
    reports: dict[str, ReviewerReport],
    *,
    retry_count: int,
) -> CoordinatorDecision:
    warnings: list[str] = []
    proposals: list[ProposalSuggestion] = []
    blocking: list[ReviewerFinding] = []

    for report in reports.values():
        warnings.extend(report.warnings)
        proposals.extend(report.proposal_suggestions)

    continuity = reports["continuity"]
    planning = reports["planning_alignment"]
    style = reports["style"]

    if continuity.status == "fail":
        blocking.extend(continuity.findings or [_finding_from_report(continuity, "continuity")])
        if retry_count < 1:
            return CoordinatorDecision(
                decision="retry_once",
                internal_status="partial_success",
                action_allowed=False,
                summary=continuity.summary or "连续性审校要求返工。",
                revision_brief=_revision_brief("continuity_conflict", [continuity]),
                warnings=dedupe_preserve_order(warnings),
                proposal_suggestions=proposals,
                blocking_findings=blocking,
            )
        return CoordinatorDecision(
            decision="block",
            internal_status="blocked",
            action_allowed=False,
            summary=continuity.summary or "连续性审校未通过，已阻止写入。",
            warnings=dedupe_preserve_order([*warnings, "ContinuityReviewerAgent failed after retry; blocked chapter action."]),
            proposal_suggestions=proposals,
            blocking_findings=blocking,
        )

    if planning.status == "fail" and retry_count < 1:
        blocking.extend(planning.findings or [_finding_from_report(planning, "planning")])
        return CoordinatorDecision(
            decision="retry_once",
            internal_status="partial_success",
            action_allowed=False,
            summary=planning.summary or "规划对齐审校要求返工。",
            revision_brief=_revision_brief("planning_deviation", [planning]),
            warnings=dedupe_preserve_order(warnings),
            proposal_suggestions=proposals,
            blocking_findings=blocking,
        )

    warning_reports = [report for report in (continuity, planning, style) if report.status in {"warning", "fail"}]
    if warning_reports:
        summaries = [report.summary for report in warning_reports if report.summary]
        return CoordinatorDecision(
            decision="pass_with_warnings",
            internal_status="partial_success",
            action_allowed=True,
            summary="；".join(summaries) or "章节草稿可写入，但审校存在 warning。",
            warnings=dedupe_preserve_order(warnings),
            proposal_suggestions=proposals,
        )

    return CoordinatorDecision(
        decision="pass",
        internal_status="success",
        action_allowed=True,
        summary="多 Agent 审校通过。",
        warnings=dedupe_preserve_order(warnings),
        proposal_suggestions=proposals,
    )


def build_review_payload(
    *,
    final_decision: CoordinatorDecision,
    reports: dict[str, ReviewerReport],
    draft: dict[str, Any],
) -> dict[str, Any]:
    status = "pass"
    if not final_decision.action_allowed:
        status = "fail"
    elif any(report.status in {"warning", "fail"} for report in reports.values()) or final_decision.warnings:
        status = "warning"
    proposals = [
        *draft.get("proposal_suggestions", []),
        *final_decision.proposal_suggestions,
    ]
    return {
        "status": status,
        "summary": final_decision.summary,
        "warnings": dedupe_preserve_order(final_decision.warnings),
        "proposal_suggestions": proposals,
        "coordinator_decision": final_decision.to_trace(),
        "reviewers": {name: report.to_trace() for name, report in reports.items()},
    }


def build_patch_safety_report(
    *,
    request: AgentChatRequest,
    chapter: dict[str, Any],
    coordinator_decision: dict[str, Any] | CoordinatorDecision | None,
) -> dict[str, Any]:
    if isinstance(coordinator_decision, CoordinatorDecision):
        action_allowed = coordinator_decision.action_allowed
        summary = coordinator_decision.summary
    elif isinstance(coordinator_decision, dict):
        action_allowed = bool(coordinator_decision.get("action_allowed"))
        summary = str(coordinator_decision.get("summary") or "")
    else:
        action_allowed = False
        summary = "Missing coordinator decision."

    target_path = str(chapter.get("target_path") or "")
    warnings: list[str] = []
    status = "pass"
    if not action_allowed:
        status = "fail"
        warnings.append(f"PatchSafety blocked action: {summary or 'coordinator did not allow action.'}")
    if not target_path:
        status = "fail"
        warnings.append("PatchSafety blocked action: missing target_path.")

    file_exists = target_path in set(request.vault_files)
    known_content = _known_file_content(request, target_path)
    if file_exists and known_content is None:
        status = "fail"
        warnings.append(f"Skipped {target_path}: target file exists but full content was not provided.")

    return {
        "agent_name": "PatchSafety",
        "status": status,
        "action_allowed": status == "pass",
        "target_path": target_path,
        "warnings": dedupe_preserve_order(warnings),
        "summary": "Patch safety passed." if status == "pass" else "Patch safety blocked chapter action.",
    }


def build_writer_messages(
    request: AgentChatRequest,
    chapter: dict[str, Any],
    evidence_pack: EvidencePack,
    previous_summary: str,
    revision_brief: RevisionBrief | None,
) -> list[dict[str, str]]:
    revision_text = ""
    if revision_brief:
        revision_text = f"""

返工要求：
{json.dumps(revision_brief.to_trace(), ensure_ascii=False, indent=2)}
"""
    content = f"""请为中文网文作者生成一个完整章节草稿。

只返回 JSON 对象，不要输出 Markdown 代码块。JSON schema:
{{
  "chapter_title": "第NNN章 标题",
  "chapter_summary": "80-160字章节摘要",
  "content": "不含 frontmatter 的正文 Markdown，必须以 # 第NNN章 开头",
  "proposal_suggestions": [],
  "warnings": []
}}

目标章节：{chapter.get("chapter_label")}
目标文件：{chapter.get("target_path")}
作者要求：{chapter.get("user_prompt") or last_message_text(request)}

上一章/前序摘要：
{previous_summary or "(未提供)"}

EvidencePack：
{evidence_pack.to_prompt_text()}
{revision_text}

写作要求：
- 延续当前作品语气、人物状态、信息递进和章节节奏。
- 优先服从 EvidencePack 中的 chapter_goal、scene_list、scene_beat、卷纲、世界观和人物弧光。
- 不要引入与 EvidencePack 冲突的硬事实、时间线或角色知情状态。
- 涉及事实依据、冲突或 proposal 时引用 EvidencePack ref_id；hard 可作为事实依据，soft 谨慎参考，hint 只作线索。
- 如果缺少目标章节规划，也要合理续写，但在 warnings 中说明规划缺口。
- 避免 AI 腔：少用抽象总结和报告式判断，少用“似乎/仿佛/某种意义上”等模糊套话。
- 不要声称已写入文件；这里只生成正文内容。"""
    return [
        {"role": "system", "content": WRITER_SPEC.system_prompt},
        {"role": "user", "content": content},
    ]


def build_reviewer_messages(
    spec: AgentSpec,
    request: AgentChatRequest,
    chapter: dict[str, Any],
    draft: dict[str, Any],
    evidence_pack: EvidencePack,
    ai_tell_findings: list[dict[str, Any]],
) -> list[dict[str, str]]:
    content = f"""请审阅章节草稿。你是：{spec.role}。

只返回 JSON 对象，不要输出 Markdown 代码块。JSON schema:
{{
  "status": "pass | warning | fail",
  "summary": "一句话审阅结论",
  "findings": [
    {{
      "severity": "low | medium | high",
      "category": "timeline | fact | character_state | knowledge | planning | style | other",
      "message": "",
      "evidence_refs": [],
      "suggested_fix": ""
    }}
  ],
  "required_revisions": [],
  "proposal_suggestions": [],
  "warnings": [],
  "confidence": 0.0
}}

目标章节：{chapter.get("chapter_label")}
目标文件：{chapter.get("target_path")}
作者要求：{chapter.get("user_prompt") or last_message_text(request)}

章节摘要：
{draft.get("chapter_summary") or "(无)"}

章节草稿：
{draft.get("content") or "(空)"}

EvidencePack：
{evidence_pack.to_prompt_text()}

AI 腔确定性检测：
{json.dumps(ai_tell_findings or [], ensure_ascii=False)}

审阅规则：
- ContinuityReviewerAgent：硬事实冲突、时间线错误、角色状态/知情越界必须 fail。
- PlanningAlignmentAgent：严重偏离章节目标或 scene beat 可 fail；合理创作偏离应 warning 并给 planning_deviation proposal。
- StyleReviewerAgent：AI 腔、节奏拖、视角漂移通常 warning，除非严重到不可用。
- findings 和 proposal_suggestions 必须尽量引用 EvidencePack ref_id；不要把 hint 单独当作 confirmed 冲突依据。
- 普通文风建议不要生成 proposal；proposal 只用于长期事实或规划状态变更。"""
    return [
        {"role": "system", "content": spec.system_prompt},
        {"role": "user", "content": content},
    ]


async def _run_reviewer(
    spec: AgentSpec,
    runtime: WorkflowRuntime,
    request: AgentChatRequest,
    chapter: dict[str, Any],
    draft: dict[str, Any],
    evidence_pack: EvidencePack,
    ai_tell_findings: list[dict[str, Any]],
) -> ReviewerReport:
    prompt = build_reviewer_messages(spec, request, chapter, draft, evidence_pack, ai_tell_findings)
    try:
        result = await asyncio.wait_for(
            runtime.provider.generate(
                prompt,
                model=runtime.model,
                max_output_tokens=spec.max_output_tokens,
                temperature=spec.temperature,
            ),
            timeout=REVIEWER_TIMEOUT_SECONDS,
        )
        report = parse_reviewer_result(result.text, spec.name)
        report.agent_run = AgentRun(
            agent_name=spec.name,
            status="partial_success" if report.status == "warning" else "success" if report.status == "pass" else "partial_success",
            input_summary=f"{chapter.get('chapter_label')} {spec.name}",
            output={
                "status": report.status,
                "summary": report.summary,
                "findings": [asdict(item) for item in report.findings],
            },
            warnings=report.warnings,
            token_usage=result.token_usage,
            provider_result=provider_result_payload(result, include_text=True),
        )
        return report
    except Exception as exc:
        return reviewer_failure_report(spec.name, exc)


def parse_reviewer_result(raw_text: str, agent_name: str) -> ReviewerReport:
    payload = load_json_object(raw_text)
    warnings: list[str] = []
    critical = agent_name == "ContinuityReviewerAgent"
    if payload is None:
        status = "fail" if critical else "warning"
        return ReviewerReport(
            agent_name=agent_name,
            status=status,
            summary=f"{agent_name} 返回了非 JSON，按{'阻断' if critical else '降级'}处理。",
            warnings=[f"{agent_name} returned invalid JSON."],
            raw=raw_text,
        )
    status = payload.get("status")
    if status not in {"pass", "warning", "fail"}:
        status = "fail" if critical else "warning"
        warnings.append(f"{agent_name} returned unsupported status.")
    warnings.extend(string_list(payload.get("warnings")))
    proposal_warnings: list[str] = []
    proposals = parse_proposal_suggestions(payload.get("proposal_suggestions"), proposal_warnings)
    warnings.extend(proposal_warnings)
    confidence = payload.get("confidence")
    if not isinstance(confidence, int | float):
        confidence = None
    findings = parse_findings(payload.get("findings"))
    revisions = [str(item) for item in payload.get("required_revisions") or [] if item]
    return ReviewerReport(
        agent_name=agent_name,
        status=status,
        summary=str(payload.get("summary") or f"{agent_name} 审阅完成。"),
        findings=findings,
        required_revisions=revisions,
        proposal_suggestions=proposals,
        warnings=dedupe_preserve_order(warnings),
        confidence=max(0.0, min(1.0, float(confidence))) if confidence is not None else None,
        raw=payload,
    )


def parse_findings(raw_items: Any) -> list[ReviewerFinding]:
    if not isinstance(raw_items, list):
        return []
    findings: list[ReviewerFinding] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        severity = item.get("severity")
        if severity not in {"low", "medium", "high"}:
            severity = "medium"
        findings.append(
            ReviewerFinding(
                severity=severity,
                category=str(item.get("category") or "other"),
                message=str(item.get("message") or ""),
                evidence_refs=[str(ref) for ref in item.get("evidence_refs") or []],
                suggested_fix=str(item.get("suggested_fix") or ""),
            )
        )
    return findings


def reviewer_failure_report(agent_name: str, exc: Exception) -> ReviewerReport:
    critical = agent_name == "ContinuityReviewerAgent"
    return ReviewerReport(
        agent_name=agent_name,
        status="fail" if critical else "warning",
        summary=f"{agent_name} 调用失败，按{'阻断' if critical else '降级'}处理。",
        findings=[
            ReviewerFinding(
                severity="high" if critical else "medium",
                category="reviewer_error",
                message=str(exc),
                evidence_refs=[],
                suggested_fix="稍后重试，或降低审校要求后再生成。",
            )
        ],
        warnings=[f"{agent_name} failed: {exc}"],
        raw={"error": str(exc)},
        agent_run=AgentRun(agent_name=agent_name, status="error", warnings=[str(exc)]),
    )


def _revision_brief(reason: str, reports: list[ReviewerReport]) -> RevisionBrief:
    must_fix: list[str] = []
    evidence_refs: list[str] = []
    for report in reports:
        must_fix.extend(report.required_revisions)
        for finding in report.findings:
            if finding.message:
                must_fix.append(finding.message)
            evidence_refs.extend(finding.evidence_refs)
    return RevisionBrief(
        retry_reason=reason,
        must_fix=dedupe_preserve_order(must_fix) or ["修复审校指出的阻断问题。"],
        must_preserve=["保留章节目标、主要人物动机和已生成的有效剧情推进。"],
        do_not_change=["不要引入新的硬事实冲突。"],
        evidence_refs=dedupe_preserve_order(evidence_refs),
    )


def _finding_from_report(report: ReviewerReport, category: str) -> ReviewerFinding:
    return ReviewerFinding(
        severity="high",
        category=category,
        message=report.summary,
        evidence_refs=[],
        suggested_fix="按审校结论重写相关段落。",
    )


def _known_file_content(request: AgentChatRequest, path: str) -> str | None:
    if path == request.current_file:
        return request.active_file_content
    for context_file in request.context_files:
        if context_file.path == path:
            return context_file.content
    return None
