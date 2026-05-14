import re
from typing import Any


HEDGE_WORDS = (
    "似乎",
    "仿佛",
    "好像",
    "可能",
    "或许",
    "大概",
    "某种程度上",
    "在某种意义上",
    "隐隐",
)

TRANSITION_WORDS = (
    "然而",
    "不过",
    "与此同时",
    "另一方面",
    "尽管如此",
    "话虽如此",
    "但值得注意的是",
)

REPORT_STYLE_PHRASES = (
    "这一切都说明",
    "这意味着",
    "从某种意义上说",
    "不得不承认",
    "显而易见",
    "可以看出",
    "总而言之",
    "换句话说",
)

FATIGUE_WORDS = (
    "命运的齿轮",
    "空气仿佛凝固",
    "眼神复杂",
    "心中一紧",
    "微微一愣",
    "深吸一口气",
    "不由自主",
    "难以置信",
)


def analyze_ai_tells(text: str) -> list[dict[str, Any]]:
    """Return rule-based AI-tell findings in NovelForge deterministic-review shape."""
    content = text.strip()
    if not content:
        return []

    findings: list[dict[str, Any]] = []
    findings.extend(_paragraph_uniformity_findings(content))
    findings.extend(_phrase_density_findings(content, HEDGE_WORDS, "ai_tell_hedge_density", "模糊套话"))
    findings.extend(_repeated_transition_findings(content))
    findings.extend(_same_prefix_sentence_findings(content))
    findings.extend(_phrase_density_findings(content, REPORT_STYLE_PHRASES, "ai_tell_report_voice", "报告式总结"))
    findings.extend(_fatigue_word_findings(content))
    return findings


def ai_tell_messages(findings: list[dict[str, Any]]) -> list[str]:
    return [str(item["message"]) for item in findings if item.get("message")]


def _paragraph_uniformity_findings(content: str) -> list[dict[str, Any]]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
    if len(paragraphs) < 4:
        return []
    lengths = [len(p) for p in paragraphs]
    mean = sum(lengths) / len(lengths)
    if mean < 30:
        return []
    variance = sum((length - mean) ** 2 for length in lengths) / len(lengths)
    coefficient = variance**0.5 / mean
    if coefficient >= 0.16:
        return []
    return [
        _finding(
            "warning",
            "ai_tell_paragraph_uniformity",
            f"AI 腔检测：段落长度过于均匀（变异系数 {coefficient:.3f}），建议混合短促动作段和较长沉浸段。",
        )
    ]


def _phrase_density_findings(
    content: str,
    phrases: tuple[str, ...],
    code: str,
    label: str,
) -> list[dict[str, Any]]:
    matches: list[str] = []
    for phrase in phrases:
        count = content.count(phrase)
        matches.extend([phrase] * count)
    if not matches:
        return []
    density = len(matches) / max(len(content) / 1000, 1)
    if density < 3 and len(matches) < 3:
        return []
    samples = _summarize_counts(matches)
    return [
        _finding(
            "warning",
            code,
            f"AI 腔检测：{label}出现偏多（{samples}），建议改成具体动作、感官细节或人物反应。",
        )
    ]


def _repeated_transition_findings(content: str) -> list[dict[str, Any]]:
    repeated = []
    for phrase in TRANSITION_WORDS:
        count = content.count(phrase)
        if count >= 3:
            repeated.append(f"{phrase}×{count}")
    if not repeated:
        return []
    return [
        _finding(
            "warning",
            "ai_tell_formulaic_transitions",
            f"AI 腔检测：公式化转折词重复（{'、'.join(repeated)}），建议用动作、视角或时间推进替代转折词。",
        )
    ]


def _same_prefix_sentence_findings(content: str) -> list[dict[str, Any]]:
    sentences = [s.strip() for s in re.split(r"[。！？\n]", content) if len(s.strip()) > 4]
    if len(sentences) < 4:
        return []
    max_run = 1
    current_run = 1
    previous = _sentence_prefix(sentences[0])
    for sentence in sentences[1:]:
        prefix = _sentence_prefix(sentence)
        if prefix and prefix == previous:
            current_run += 1
            max_run = max(max_run, current_run)
        else:
            current_run = 1
            previous = prefix
    if max_run < 3:
        return []
    return [
        _finding(
            "info",
            "ai_tell_same_prefix_sentences",
            f"AI 腔检测：连续 {max_run} 句开头结构相近，建议变换主语、动作入口或句子长短。",
        )
    ]


def _fatigue_word_findings(content: str) -> list[dict[str, Any]]:
    repeated = []
    for phrase in FATIGUE_WORDS:
        count = content.count(phrase)
        if count >= 2:
            repeated.append(f"{phrase}×{count}")
    if not repeated:
        return []
    return [
        _finding(
            "warning",
            "ai_tell_fatigue_words",
            f"AI 腔检测：高疲劳表达重复（{'、'.join(repeated)}），建议替换成更贴合当前场景的具体描写。",
        )
    ]


def _sentence_prefix(sentence: str) -> str:
    cleaned = re.sub(r"^[“\"'（(【\[]+", "", sentence.strip())
    return cleaned[:2]


def _summarize_counts(values: list[str]) -> str:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return "、".join(f"{key}×{value}" for key, value in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:5])


def _finding(severity: str, code: str, message: str) -> dict[str, Any]:
    return {
        "severity": severity,
        "code": code,
        "message": message,
    }
