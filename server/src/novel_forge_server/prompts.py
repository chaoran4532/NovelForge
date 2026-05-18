from typing import Any

from .schemas import GenerationRequest, RetrieveContextResponse
from .workflows.evidence_pack import EvidencePack


SYSTEM_PROMPT = """你是 NovelForge 的本地写作助手，服务中文网文作者。
你必须尊重作者已有正文，不要编造已发生事实。
你会收到 RAG / planning context、当前文件、光标附近正文和作者要求；正文必须优先服从明确规划证据。
只输出可直接放入正文的内容，不要解释你的思路，不要输出 Markdown 代码块。"""


def build_continue_prompt(
    request: GenerationRequest,
    retrieval_context: RetrieveContextResponse | None = None,
    evidence_pack: EvidencePack | None = None,
    request_plan: dict | None = None,
    planning_constraints: list[dict[str, Any]] | None = None,
    chapter_intent: dict[str, Any] | None = None,
    context_package: dict[str, Any] | None = None,
    rule_stack: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    user_prompt = request.user_prompt.strip() or "请基于当前上下文自然续写一小段。"
    rag_context = evidence_pack.to_prompt_text() if evidence_pack else (
        retrieval_context.packed_context if retrieval_context and retrieval_context.packed_context else "(未检索到)"
    )
    planning_assets = []
    top_hits = []
    if retrieval_context:
        for asset in retrieval_context.planning_assets[:10]:
            planning_assets.append(
                f"- [{asset.asset_type}] {asset.title} ({asset.file_path})"
                + (f": {asset.summary}" if asset.summary else "")
            )
        for hit in retrieval_context.hits[:8]:
            sources = ", ".join(hit.sources) if hit.sources else "unknown"
            top_hits.append(f"- {hit.file_path} score={hit.score:.3f} sources={sources}: {hit.snippet}")
    request_plan_text = ""
    if request_plan:
        request_plan_text = "\n".join(f"- {key}: {value}" for key, value in request_plan.items() if value)
    planning_constraint_text = format_planning_constraints(planning_constraints or [])
    chapter_contract_text = format_chapter_contract(
        chapter_intent=chapter_intent,
        context_package=context_package,
        rule_stack=rule_stack,
    )
    content = f"""任务：续写当前章节。

当前文件：{request.current_file}
光标位置：第 {request.cursor_position.line + 1} 行，第 {request.cursor_position.ch + 1} 列

Request Planner：
{request_plan_text or "(未提供)"}

RAG / planning context / EvidencePack：
{rag_context}

当前写作约束：
{planning_constraint_text}

章节运行时契约：
{chapter_contract_text}

Planning Assets：
{chr(10).join(planning_assets) if planning_assets else "(未检索到章节目标、场景或 beat 规划)"}

Top Hits：
{chr(10).join(top_hits) if top_hits else "(无)"}

光标附近正文：
{request.nearby_text or "(未提供)"}

作者要求：
{user_prompt}

写作要求：
- 延续当前语气、节奏和人物状态。
- 优先服从当前 scene beat、场景列表和章节目标；再参考卷纲、世界观、人物弧光和情节线。
- 如果作者要求与规划冲突，优先满足作者要求，但不要静默改写规划事实或把偏离包装成既定设定。
- 使用 planning assets 和检索证据维持目标、人物动机、世界观约束和连续性。
- 涉及事实、冲突或审校依据时优先使用 EvidencePack ref_id；hard 是事实依据，soft 谨慎参考，hint 只作线索。
- 避免 AI 腔：少用抽象总结和报告式判断，少用“似乎/仿佛/某种意义上”等模糊套话，避免段落同长和连续同构句。
- 不要总结，不要解释。
- 不要主动添加过密的 [[双链]] 标注。
- 输出正文文本。"""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


def build_rewrite_prompt(request: GenerationRequest) -> list[dict[str, str]]:
    user_prompt = request.user_prompt.strip() or "请在保持事实不变的前提下润色这段文字。"
    content = f"""任务：改写选中文本。

当前文件：{request.current_file}

光标附近正文：
{request.nearby_text or "(未提供)"}

需要改写的选中文本：
{request.selection or "(未提供)"}

作者要求：
{user_prompt}

改写要求：
- 保持事实、人物关系、视角和信息量不变，除非作者要求改变。
- 强化中文网文阅读节奏。
- 不要解释，不要输出多个版本。
- 只输出改写后的正文文本。"""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]


def build_messages(request: GenerationRequest) -> list[dict[str, str]]:
    if request.mode == "rewrite":
        return build_rewrite_prompt(request)
    return build_continue_prompt(request)


def format_planning_constraints(planning_constraints: list[dict[str, Any]]) -> str:
    if not planning_constraints:
        return "(未提取到结构化章节目标、场景或 beat 约束)"
    lines: list[str] = []
    for item in planning_constraints[:12]:
        asset_type = item.get("asset_type") or "unknown"
        title = item.get("title") or item.get("file_path") or "(未命名)"
        file_path = item.get("file_path") or "(无路径)"
        location_parts = []
        for key, label in (
            ("volume_no", "卷"),
            ("chapter_no", "章"),
            ("scene_no", "场景"),
            ("beat_no", "beat"),
        ):
            value = item.get(key)
            if value is not None:
                location_parts.append(f"{label}{value}")
        location = f" [{', '.join(location_parts)}]" if location_parts else ""
        summary = str(item.get("summary") or "").strip()
        line = f"- [{asset_type}]{location} {title} ({file_path})"
        if summary:
            line = f"{line}: {summary}"
        lines.append(line)
    return "\n".join(lines)


def format_chapter_contract(
    *,
    chapter_intent: dict[str, Any] | None,
    context_package: dict[str, Any] | None,
    rule_stack: dict[str, Any] | None,
) -> str:
    parts: list[str] = []
    if chapter_intent:
        goal = chapter_intent.get("goal") or "(未提取)"
        parts.append(f"- 本章目标：{goal}")
        for key, label in (
            ("must_keep", "必须保留"),
            ("must_avoid", "必须避免"),
            ("style_focus", "风格注意"),
        ):
            values = chapter_intent.get(key)
            if isinstance(values, list) and values:
                parts.append(f"- {label}：" + "；".join(str(item) for item in values[:5]))
    if context_package:
        entries = context_package.get("selected_context")
        if isinstance(entries, list) and entries:
            parts.append("- 选入上下文：" + "；".join(_format_context_entry(item) for item in entries[:6]))
    if rule_stack:
        for key, label in (
            ("hard_rules", "硬规则"),
            ("planning_rules", "规划规则"),
            ("style_rules", "文风规则"),
        ):
            values = rule_stack.get(key)
            if isinstance(values, list) and values:
                parts.append(f"- {label}：" + "；".join(str(item) for item in values[:5]))
    return "\n".join(parts) if parts else "(未生成章节运行时契约)"


def _format_context_entry(entry: Any) -> str:
    if not isinstance(entry, dict):
        return str(entry)
    source = entry.get("source") or "unknown"
    reason = entry.get("reason") or ""
    excerpt = str(entry.get("excerpt") or "").strip()
    if len(excerpt) > 80:
        excerpt = excerpt[:77] + "..."
    return f"{source} {reason} {excerpt}".strip()
