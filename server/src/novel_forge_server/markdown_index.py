from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any


ENTITY_NF_TYPES = {
    "character": "character",
    "place": "place",
    "location": "place",
    "item": "item",
    "organization": "organization",
    "skill": "skill",
    "event": "event",
    "concept": "concept",
}

PLANNING_ASSET_TYPES = {
    "project": "project",
    "project_note": "project",
    "world": "world",
    "series_outline": "series_outline",
    "volume_outline": "volume_outline",
    "character_arc": "character_arc",
    "plotline": "plotline",
    "chapter_goal": "chapter_goal",
    "chapter_goal_index": "chapter_goal",
    "scene_list": "scene_list",
    "scene_beat": "scene_beat",
    "draft_chunk": "draft_chunk",
}

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|([^\]]+))?\]\]")
MAX_CHUNK_CHARS = 2400


@dataclass
class IndexedChunk:
    heading: str | None
    start_line: int
    end_line: int
    text: str
    text_hash: str
    source_type: str


@dataclass
class IndexedMention:
    canonical_name: str
    entity_type: str
    surface_text: str
    chunk_index: int
    start_offset: int
    end_offset: int
    mention_type: str = "wikilink"
    confidence: float = 1.0
    resolution_status: str = "resolved"


@dataclass
class IndexedEntity:
    canonical_name: str
    entity_type: str = "unknown"
    source_type: str = "system_generated"


@dataclass
class IndexedPlanningAsset:
    asset_type: str
    title: str
    status: str
    project_name: str | None
    volume_no: int | None
    chapter_no: int | None
    scene_no: int | None
    beat_no: int | None
    summary: str
    content_hash: str
    metadata_json: str


@dataclass
class IndexedChapterSummary:
    title: str
    project_name: str | None
    volume_no: int | None
    chapter_no: int | None
    summary: str
    content_hash: str
    metadata_json: str


@dataclass
class IndexedMarkdown:
    path: str
    frontmatter: dict[str, Any]
    chunks: list[IndexedChunk]
    entities: list[IndexedEntity] = field(default_factory=list)
    mentions: list[IndexedMention] = field(default_factory=list)
    planning_asset: IndexedPlanningAsset | None = None
    chapter_summary: IndexedChapterSummary | None = None


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_markdown(path: str, content: str, content_hash: str | None = None) -> IndexedMarkdown:
    frontmatter, body, body_start_line = split_frontmatter(content)
    chunks = chunk_markdown(body, body_start_line, source_type_for(frontmatter))
    entities: dict[str, IndexedEntity] = {}
    mentions: list[IndexedMention] = []

    nf_type = str(frontmatter.get("nf_type", "")).strip()
    entity_type = ENTITY_NF_TYPES.get(nf_type)
    if entity_type:
        title = first_heading(body) or basename_without_extension(path)
        entities[title] = IndexedEntity(title, entity_type, source_type="frontmatter")

    for chunk_index, chunk in enumerate(chunks):
        for match in WIKILINK_RE.finditer(chunk.text):
            target = match.group(1).strip()
            alias = match.group(2).strip() if match.group(2) else None
            canonical = basename_without_extension(target)
            if not canonical:
                continue
            surface = alias or canonical
            entities.setdefault(canonical, IndexedEntity(canonical))
            mentions.append(
                IndexedMention(
                    canonical_name=canonical,
                    entity_type=entities[canonical].entity_type,
                    surface_text=surface,
                    chunk_index=chunk_index,
                    start_offset=match.start(),
                    end_offset=match.end(),
                )
            )

    resolved_hash = content_hash or sha256_text(content)
    planning_asset = build_planning_asset(path, body, frontmatter, resolved_hash)
    chapter_summary = build_chapter_summary(path, body, frontmatter, resolved_hash)
    return IndexedMarkdown(
        path=path,
        frontmatter=frontmatter,
        chunks=chunks,
        entities=list(entities.values()),
        mentions=mentions,
        planning_asset=planning_asset,
        chapter_summary=chapter_summary,
    )


def split_frontmatter(content: str) -> tuple[dict[str, Any], str, int]:
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, content, 0

    end_index = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end_index = index
            break
    if end_index is None:
        return {}, content, 0

    frontmatter = parse_frontmatter_lines(lines[1:end_index])
    body = "\n".join(lines[end_index + 1 :])
    if content.endswith("\n") and body:
        body += "\n"
    return frontmatter, body, end_index + 1


def parse_frontmatter_lines(lines: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            index += 1
            continue
        key, raw_value = line.split(":", 1)
        key = key.strip()
        raw_value = raw_value.strip()
        if raw_value == "":
            values: list[Any] = []
            index += 1
            while index < len(lines):
                item_line = lines[index]
                stripped = item_line.strip()
                if not stripped:
                    index += 1
                    continue
                if not stripped.startswith("- "):
                    break
                values.append(parse_frontmatter_scalar(stripped[2:].strip()))
                index += 1
            result[key] = values
            continue
        result[key] = parse_frontmatter_scalar(raw_value)
        index += 1
    return result


def parse_frontmatter_scalar(value: str) -> Any:
    if value == "[]":
        return []
    if value.startswith("[") and value.endswith("]"):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            return value
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value[1:-1]
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    try:
        return int(value)
    except ValueError:
        return value


def chunk_markdown(body: str, body_start_line: int, source_type: str) -> list[IndexedChunk]:
    numbered_lines = list(enumerate(body.splitlines(), start=body_start_line))
    heading_indexes = [index for index, (_, line) in enumerate(numbered_lines) if HEADING_RE.match(line)]
    chunks: list[IndexedChunk] = []

    if heading_indexes:
        for offset, start_index in enumerate(heading_indexes):
            end_index = heading_indexes[offset + 1] if offset + 1 < len(heading_indexes) else len(numbered_lines)
            part = numbered_lines[start_index:end_index]
            chunks.extend(build_chunks_from_lines(part, heading_from_line(part[0][1]), source_type))
    else:
        current: list[tuple[int, str]] = []
        for line_no, line in numbered_lines:
            if line.strip():
                current.append((line_no, line))
            elif current:
                chunks.extend(build_chunks_from_lines(current, None, source_type))
                current = []
        if current:
            chunks.extend(build_chunks_from_lines(current, None, source_type))

    if not chunks and body.strip():
        chunks.extend(build_chunks_from_lines(numbered_lines, None, source_type))
    return chunks


def build_chunks_from_lines(
    lines: list[tuple[int, str]], heading: str | None, source_type: str
) -> list[IndexedChunk]:
    while lines and not lines[0][1].strip():
        lines = lines[1:]
    while lines and not lines[-1][1].strip():
        lines = lines[:-1]
    if not lines:
        return []
    text = "\n".join(line for _, line in lines).strip()
    if not text:
        return []
    if len(text) <= MAX_CHUNK_CHARS:
        return [
            IndexedChunk(
                heading=heading,
                start_line=lines[0][0],
                end_line=lines[-1][0],
                text=text,
                text_hash=sha256_text(text),
                source_type=source_type,
            )
        ]

    chunks: list[IndexedChunk] = []
    current: list[tuple[int, str]] = []
    current_len = 0
    for line_no, line in lines:
        projected = current_len + len(line) + 1
        if current and projected > MAX_CHUNK_CHARS:
            chunks.extend(build_chunks_from_lines(current, heading, source_type))
            current = []
            current_len = 0
        current.append((line_no, line))
        current_len += len(line) + 1
    if current:
        chunks.extend(build_chunks_from_lines(current, heading, source_type))
    return chunks


def build_planning_asset(
    path: str, body: str, frontmatter: dict[str, Any], content_hash: str
) -> IndexedPlanningAsset | None:
    nf_type = str(frontmatter.get("nf_type", "")).strip()
    asset_type = PLANNING_ASSET_TYPES.get(nf_type)
    if not asset_type:
        return None

    title = first_heading(body) or basename_without_extension(path)
    inferred_numbers = infer_numbers_from_path_and_title(path, title)
    metadata_json = json.dumps(frontmatter, ensure_ascii=False, sort_keys=True)
    return IndexedPlanningAsset(
        asset_type=asset_type,
        title=title,
        status=str(frontmatter.get("status") or "draft"),
        project_name=str(frontmatter.get("project")) if frontmatter.get("project") is not None else None,
        volume_no=number_from_metadata(frontmatter, "volume_no", "volume") or inferred_numbers.get("volume_no"),
        chapter_no=number_from_metadata(frontmatter, "chapter_no", "chapter") or inferred_numbers.get("chapter_no"),
        scene_no=number_from_metadata(frontmatter, "scene_no", "scene") or inferred_numbers.get("scene_no"),
        beat_no=number_from_metadata(frontmatter, "beat_no", "beat") or inferred_numbers.get("beat_no"),
        summary=planning_asset_summary(body, frontmatter),
        content_hash=content_hash,
        metadata_json=metadata_json,
    )


def planning_asset_summary(body: str, frontmatter: dict[str, Any]) -> str:
    summary = frontmatter.get("summary")
    if summary is not None:
        text = str(summary).strip()
        if text:
            return text
    return summarize_body(body)


def build_chapter_summary(
    path: str, body: str, frontmatter: dict[str, Any], content_hash: str
) -> IndexedChapterSummary | None:
    summary = str(frontmatter.get("summary") or "").strip()
    if not summary:
        return None
    nf_type = str(frontmatter.get("nf_type", "")).strip()
    if nf_type in PLANNING_ASSET_TYPES and nf_type != "draft_chunk":
        return None
    title = first_heading(body) or basename_without_extension(path)
    inferred_numbers = infer_numbers_from_path_and_title(path, title)
    metadata_json = json.dumps(frontmatter, ensure_ascii=False, sort_keys=True)
    return IndexedChapterSummary(
        title=title,
        project_name=str(frontmatter.get("project")) if frontmatter.get("project") is not None else None,
        volume_no=number_from_metadata(frontmatter, "volume_no", "volume") or inferred_numbers.get("volume_no"),
        chapter_no=number_from_metadata(frontmatter, "chapter_no", "chapter") or inferred_numbers.get("chapter_no"),
        summary=summary,
        content_hash=content_hash,
        metadata_json=metadata_json,
    )


def source_type_for(frontmatter: dict[str, Any]) -> str:
    nf_type = str(frontmatter.get("nf_type", ""))
    if nf_type in PLANNING_ASSET_TYPES:
        return "outline"
    if nf_type in {"world", "character", "place", "location", "item", "organization"}:
        return "lore_note"
    return "author_text"


def first_heading(body: str) -> str | None:
    for line in body.splitlines():
        heading = heading_from_line(line)
        if heading:
            return heading
    return None


def heading_from_line(line: str) -> str | None:
    match = HEADING_RE.match(line)
    if not match:
        return None
    return match.group(2).strip().rstrip("#").strip()


def basename_without_extension(path: str) -> str:
    name = PurePosixPath(path.replace("\\", "/")).name
    if name.endswith(".md"):
        return name[:-3]
    return name


def number_from_metadata(frontmatter: dict[str, Any], *keys: str) -> int | None:
    for key in keys:
        value = frontmatter.get(key)
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            match = re.search(r"\d+", value)
            if match:
                return int(match.group(0))
    return None


def infer_numbers_from_path_and_title(path: str, title: str) -> dict[str, int]:
    normalized_path = path.replace("\\", "/")
    text = f"{normalized_path} {title}"
    return {
        "volume_no": first_number_for_patterns(text, [r"第\s*(\d+)\s*卷"]),
        "chapter_no": first_number_for_patterns(text, [r"第\s*(\d+)\s*章"]),
        "scene_no": first_number_for_patterns(text, [r"场景\s*(\d+)", r"scene\s*(\d+)"]),
        "beat_no": first_number_for_patterns(text, [r"beat\s*(\d+)", r"节拍\s*(\d+)"]),
    }


def first_number_for_patterns(text: str, patterns: list[str]) -> int | None:
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return int(match.group(1))
    return None


def summarize_body(body: str) -> str:
    cleaned = re.sub(r"^#{1,6}\s*", "", body, flags=re.MULTILINE)
    cleaned = re.sub(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|([^\]]+))?\]\]", lambda m: m.group(2) or basename_without_extension(m.group(1)), cleaned)
    cleaned = re.sub(r"[*_`>#-]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:300]
