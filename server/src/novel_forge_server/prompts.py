from .schemas import GenerationRequest


SYSTEM_PROMPT = """你是 NovelForge 的本地写作助手，服务中文网文作者。
你必须尊重作者已有正文，不要编造已发生事实。
当前版本没有完整 RAG，只能依据用户提供的当前上下文、选区和指令写作。
只输出可直接放入正文的内容，不要解释你的思路，不要输出 Markdown 代码块。"""


def build_continue_prompt(request: GenerationRequest) -> list[dict[str, str]]:
    user_prompt = request.user_prompt.strip() or "请基于当前上下文自然续写一小段。"
    content = f"""任务：续写当前章节。

当前文件：{request.current_file}
光标位置：第 {request.cursor_position.line + 1} 行，第 {request.cursor_position.ch + 1} 列

光标附近正文：
{request.nearby_text or "(未提供)"}

作者要求：
{user_prompt}

写作要求：
- 延续当前语气、节奏和人物状态。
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
