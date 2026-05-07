from .schemas import GenerationRequest, RetrieveContextResponse


SYSTEM_PROMPT = """你是 NovelForge 的本地写作助手，服务中文网文作者。
你必须尊重作者已有正文，不要编造已发生事实。
你会收到 RAG / planning context、当前文件、光标附近正文和作者要求；正文必须优先服从明确规划证据。
只输出可直接放入正文的内容，不要解释你的思路，不要输出 Markdown 代码块。"""


def build_continue_prompt(
    request: GenerationRequest,
    retrieval_context: RetrieveContextResponse | None = None,
    request_plan: dict | None = None,
) -> list[dict[str, str]]:
    user_prompt = request.user_prompt.strip() or "请基于当前上下文自然续写一小段。"
    rag_context = retrieval_context.packed_context if retrieval_context and retrieval_context.packed_context else "(未检索到)"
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
    content = f"""任务：续写当前章节。

当前文件：{request.current_file}
光标位置：第 {request.cursor_position.line + 1} 行，第 {request.cursor_position.ch + 1} 列

Request Planner：
{request_plan_text or "(未提供)"}

RAG / planning context：
{rag_context}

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
- 使用 planning assets 和检索证据维持目标、人物动机、世界观约束和连续性。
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
