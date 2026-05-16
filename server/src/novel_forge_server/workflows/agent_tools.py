import json
import re
from pathlib import PurePosixPath
from typing import Any
from uuid import uuid4

from novel_forge_server.schemas import AgentChatRequest, AgentFileAction, ProposalSuggestion

from .runtime import load_json_object


LOOP_BUDGET_DEFAULTS = {
    "max_steps": 18,
    "max_tool_calls": 16,
    "max_model_calls": 18,
    "max_chapters": 3,
    "max_retrieval_calls": 5,
    "max_retry_per_chapter": 1,
    "max_model_calls_per_chapter": 6,
}

MULTI_CHAPTER_TOOL_NAMES = {
    "retrieve_context",
    "build_evidence_pack",
    "write_chapter",
    "review_and_coordinate",
    "patch_safety",
    "build_file_action",
    "finish",
}

CONTROLLED_TOOL_NAMES = {
    "agent_chat",
    "continue_current_file",
    "planning_expand",
    "planning_reconcile",
    "clarify_or_unsupported",
    *MULTI_CHAPTER_TOOL_NAMES,
}


def build_budget_state(task_plan: dict[str, Any]) -> dict[str, int]:
    budget = task_plan.get("budget")
    values = dict(LOOP_BUDGET_DEFAULTS)
    if isinstance(budget, dict):
        for key in values:
            value = budget.get(key)
            if isinstance(value, int) and value > 0:
                values[key] = value
    return {
        **values,
        "steps_used": 0,
        "tool_calls_used": 0,
        "model_calls_used": 0,
        "retrieval_calls_used": 0,
        "chapters_built": 0,
    }


def budget_exceeded(budget: dict[str, int], tool_name: str) -> str | None:
    if budget.get("steps_used", 0) >= budget.get("max_steps", LOOP_BUDGET_DEFAULTS["max_steps"]):
        return "Agent loop budget exceeded: max_steps."
    if budget.get("tool_calls_used", 0) >= budget.get("max_tool_calls", LOOP_BUDGET_DEFAULTS["max_tool_calls"]):
        return "Agent loop budget exceeded: max_tool_calls."
    if tool_name in {"write_chapter", "review_and_coordinate", "agent_chat", "continue_current_file", "planning_expand", "planning_reconcile"}:
        if budget.get("model_calls_used", 0) >= budget.get("max_model_calls", LOOP_BUDGET_DEFAULTS["max_model_calls"]):
            return "Agent loop budget exceeded: max_model_calls."
    if tool_name == "retrieve_context":
        if budget.get("retrieval_calls_used", 0) >= budget.get("max_retrieval_calls", LOOP_BUDGET_DEFAULTS["max_retrieval_calls"]):
            return "Agent loop budget exceeded: max_retrieval_calls."
    return None


def increment_budget(budget: dict[str, int], tool_name: str) -> dict[str, int]:
    updated = dict(budget)
    updated["steps_used"] = updated.get("steps_used", 0) + 1
    updated["tool_calls_used"] = updated.get("tool_calls_used", 0) + 1
    if tool_name in {"write_chapter", "review_and_coordinate", "agent_chat", "continue_current_file", "planning_expand", "planning_reconcile"}:
        updated["model_calls_used"] = updated.get("model_calls_used", 0) + 1
    if tool_name == "retrieve_context":
        updated["retrieval_calls_used"] = updated.get("retrieval_calls_used", 0) + 1
    if tool_name == "build_file_action":
        updated["chapters_built"] = updated.get("chapters_built", 0) + 1
    return updated


def infer_chapter_count(text: str, max_chapters: int = 3) -> int:
    if any(word in text for word in ("两三章", "两三章节", "2-3章", "2~3章")):
        return min(3, max_chapters)
    match = re.search(r"(\d+)\s*[章回]", text)
    if match:
        return max(1, min(int(match.group(1)), max_chapters))
    chinese_numbers = {
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
    }
    for key, value in chinese_numbers.items():
        if f"{key}章" in text or f"{key}个章节" in text:
            return max(1, min(value, max_chapters))
    return min(2, max_chapters)


def infer_requested_chapter_no(text: str) -> int | None:
    match = re.search(r"第\s*(\d+|[零〇一二两三四五六七八九十百]+)\s*[章回]", text)
    if not match:
        return None
    raw = match.group(1)
    if raw.isdigit():
        return int(raw)
    return parse_chinese_number(raw)


def parse_chinese_number(raw: str) -> int | None:
    digits = {
        "零": 0,
        "〇": 0,
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
    }
    if not raw:
        return None
    if raw in digits:
        return digits[raw]
    if "百" in raw:
        left, _, right = raw.partition("百")
        hundreds = digits.get(left, 1 if left == "" else None)
        if hundreds is None:
            return None
        tail = parse_chinese_number(right) if right else 0
        if tail is None:
            return None
        return hundreds * 100 + tail
    if "十" in raw:
        left, _, right = raw.partition("十")
        tens = digits.get(left, 1 if left == "" else None)
        ones = digits.get(right, 0 if right == "" else None)
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if all(char in digits for char in raw):
        value = 0
        for char in raw:
            value = value * 10 + digits[char]
        return value
    return None


def infer_next_chapter_plan(request: AgentChatRequest, task_plan: dict[str, Any], max_chapters: int = 3) -> list[dict[str, Any]]:
    current_file = request.current_file or ""
    current_no, width = infer_chapter_no(current_file, request.active_file_content or "")
    if current_no is None:
        current_no = 0
        width = 3
    target_chapter_no = task_plan.get("target_chapter_no")
    if isinstance(target_chapter_no, int) and target_chapter_no > 0:
        chapter_numbers = [target_chapter_no]
    else:
        chapter_count = infer_chapter_count(last_message_text(request), max_chapters=max_chapters)
        chapter_numbers = [current_no + offset for offset in range(1, chapter_count + 1)]
    parent = PurePosixPath(current_file.replace("\\", "/")).parent
    project = frontmatter_value(request.active_file_content or "", "project")
    volume = frontmatter_value(request.active_file_content or "", "volume") or infer_volume_label(current_file)
    chapters: list[dict[str, Any]] = []
    for chapter_no in chapter_numbers:
        label = f"第{chapter_no:0{width}d}章"
        target_path = str(parent / f"{label}.md") if str(parent) != "." else f"{label}.md"
        chapters.append(
            {
                "chapter_no": chapter_no,
                "chapter_label": label,
                "target_path": target_path,
                "project": project,
                "volume": volume,
                "user_prompt": task_plan.get("goal") or last_message_text(request),
            }
        )
    return chapters


def infer_chapter_no(path: str, content: str) -> tuple[int | None, int]:
    text = f"{path}\n{content[:1000]}"
    match = re.search(r"第\s*(\d+)\s*章", text)
    if not match:
        return None, 3
    raw = match.group(1)
    return int(raw), max(3, len(raw))


def infer_volume_label(path: str) -> str | None:
    match = re.search(r"第\s*(\d+)\s*卷", path)
    if not match:
        return None
    raw = match.group(1)
    return f"第{int(raw):0{max(2, len(raw))}d}卷"


def frontmatter_value(content: str, key: str) -> str | None:
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if not line.startswith(f"{key}:"):
            continue
        value = line.split(":", 1)[1].strip().strip("\"'")
        return value or None
    return None


def last_message_text(request: AgentChatRequest) -> str:
    for message in reversed(request.messages):
        if message.role == "user":
            return message.content
    return ""


def parse_write_chapter_result(raw_text: str, chapter: dict[str, Any]) -> dict[str, Any]:
    payload = load_json_object(raw_text)
    warnings: list[str] = []
    if payload is None:
        title = str(chapter.get("chapter_label") or "新章节")
        return {
            "chapter_title": title,
            "chapter_summary": summarize_generated_text(raw_text),
            "content": ensure_chapter_heading(raw_text.strip(), title),
            "proposal_suggestions": [],
            "warnings": ["write_chapter returned non-JSON text; used it as chapter content."],
            "raw": raw_text,
        }
    title = str(payload.get("chapter_title") or chapter.get("chapter_label") or "新章节")
    content = str(payload.get("content") or "").strip()
    if not content:
        warnings.append("write_chapter returned empty content.")
    warnings.extend(str(item) for item in payload.get("warnings") or [] if item)
    return {
        "chapter_title": title,
        "chapter_summary": str(payload.get("chapter_summary") or summarize_generated_text(content)),
        "content": ensure_chapter_heading(content, title),
        "proposal_suggestions": parse_proposal_suggestions(payload.get("proposal_suggestions"), warnings),
        "warnings": warnings,
        "raw": payload,
    }


def string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item is not None]


def dedupe_preserve_order(items: list[str]) -> list[str]:
    seen = set()
    output = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            output.append(item)
    return output


def build_chapter_file_action(
    request: AgentChatRequest,
    chapter: dict[str, Any],
    draft: dict[str, Any],
    review: dict[str, Any] | None,
) -> tuple[AgentFileAction | None, list[str]]:
    warnings: list[str] = []
    target_path = str(chapter.get("target_path") or "")
    if not target_path:
        return None, ["Cannot build chapter action without target_path."]
    if review and review.get("status") == "fail":
        return None, [f"Skipped {target_path}: chapter review failed ({review.get('summary')})."]

    existing_content = known_file_content(request, target_path)
    file_exists = target_path in set(request.vault_files)
    content = build_chapter_markdown(chapter, draft)
    risk = "medium"
    if review and review.get("status") == "warning":
        risk = "high"
        warnings.append(f"{target_path}: {review.get('summary')}")

    if file_exists and existing_content is None:
        return None, [f"Skipped {target_path}: target file exists but full content was not provided."]
    if existing_content is not None:
        return (
            AgentFileAction(
                action_id=str(uuid4()),
                type="modify_file",
                target_path=target_path,
                summary=f"更新{chapter.get('chapter_label') or target_path}正文和摘要",
                risk=risk,
                base_content_hash=known_file_hash(request, target_path),
                old_text=existing_content,
                new_text=content,
            ),
            warnings,
        )
    return (
        AgentFileAction(
            action_id=str(uuid4()),
            type="create_file",
            target_path=target_path,
            summary=f"创建{chapter.get('chapter_label') or target_path}正文和摘要",
            risk=risk,
            content=content,
        ),
        warnings,
    )


def known_file_content(request: AgentChatRequest, path: str) -> str | None:
    if path == request.current_file:
        return request.active_file_content
    for context_file in request.context_files:
        if context_file.path == path:
            return context_file.content
    return None


def known_file_hash(request: AgentChatRequest, path: str) -> str | None:
    if path == request.current_file:
        return request.active_file_hash
    for context_file in request.context_files:
        if context_file.path == path:
            return context_file.content_hash
    for context_file in request.known_context_files:
        if context_file.path == path:
            return context_file.content_hash
    return None


def build_chapter_markdown(chapter: dict[str, Any], draft: dict[str, Any]) -> str:
    label = str(chapter.get("chapter_label") or draft.get("chapter_title") or "新章节")
    frontmatter = [
        "---",
        'nf_type: "draft_chunk"',
    ]
    if chapter.get("project"):
        frontmatter.append(f'project: "{chapter["project"]}"')
    if chapter.get("volume"):
        frontmatter.append(f'volume: "{chapter["volume"]}"')
    frontmatter.append(f'chapter: "{label}"')
    summary = str(draft.get("chapter_summary") or "").replace('"', '\\"')
    if summary:
        frontmatter.append(f'summary: "{summary}"')
    frontmatter.append("---")
    content = ensure_chapter_heading(str(draft.get("content") or ""), str(draft.get("chapter_title") or label))
    return "\n".join(frontmatter) + "\n\n" + content.strip() + "\n"


def ensure_chapter_heading(content: str, title: str) -> str:
    stripped = content.strip()
    if stripped.startswith("# "):
        return stripped
    return f"# {title}\n\n{stripped}".strip()


def summarize_generated_text(text: str) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    return compact[:160] if compact else "本章延续前文推进剧情。"


def parse_proposal_suggestions(raw_items: Any, warnings: list[str]) -> list[ProposalSuggestion]:
    if not isinstance(raw_items, list):
        return []
    suggestions: list[ProposalSuggestion] = []
    allowed = {"planning_deviation", "planning_asset_update", "new_entity", "new_alias", "new_fact", "new_relation"}
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        proposal_type = raw.get("proposal_type")
        if proposal_type not in allowed:
            warnings.append(f"Skipped unsupported proposal type from agent loop: {proposal_type}")
            continue
        risk = raw.get("risk_level")
        normalized = {
            "proposal_type": proposal_type,
            "target_path": raw.get("target_path"),
            "summary": str(raw.get("summary") or "待确认变更"),
            "rationale": str(raw.get("rationale") or ""),
            "risk_level": risk if risk in {"low", "medium", "high"} else "medium",
            "confidence": raw.get("confidence") if isinstance(raw.get("confidence"), int | float) else None,
            "evidence_refs": [str(item) for item in (raw.get("evidence_refs") or [])],
            "payload": raw.get("payload") if isinstance(raw.get("payload"), dict) else {},
        }
        try:
            suggestions.append(ProposalSuggestion.model_validate(normalized))
        except Exception:
            warnings.append("Skipped invalid proposal suggestion from agent loop.")
    return suggestions


def observation_payload(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, list):
        return [observation_payload(item) for item in value]
    if isinstance(value, dict):
        return {key: observation_payload(item) for key, item in value.items()}
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)
