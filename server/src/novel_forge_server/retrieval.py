from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Protocol

from .index_store import SQLiteIndexStore, build_snippet
from .schemas import (
    FTSSearchRequest,
    PlanningContextAsset,
    PlanningContextRequest,
    RetrieveContextHit,
    RetrieveContextRequest,
    RetrieveContextResponse,
    RetrieveContextSection,
    VectorSearchRequest,
)


class VectorSearcher(Protocol):
    async def search(self, request: VectorSearchRequest): ...


@dataclass
class LinkedEntity:
    entity_id: int
    canonical_name: str
    matched_surface: str


@dataclass
class Candidate:
    chunk_id: int
    file_id: int
    file_path: str
    heading: str | None
    start_line: int | None
    end_line: int | None
    source_type: str | None
    text: str
    sources: set[str] = field(default_factory=set)
    reasons: list[str] = field(default_factory=list)
    matched_entities: set[str] = field(default_factory=set)
    metadata: dict = field(default_factory=dict)
    fts_score: float = 0.0
    vector_score: float = 0.0
    score: float = 0.0

    @property
    def citation(self) -> str:
        if self.start_line is None:
            return self.file_path
        return f"{self.file_path}:{self.start_line + 1}"


SOURCE_WEIGHTS = {
    "planning": 0.28,
    "graph": 0.22,
    "fts": 0.18,
    "vector": 0.18,
}

ASSET_WEIGHTS = {
    "scene_beat": 0.18,
    "scene_list": 0.16,
    "chapter_goal": 0.14,
    "volume_outline": 0.10,
    "series_outline": 0.08,
    "world": 0.12,
    "character_arc": 0.12,
    "plotline": 0.12,
    "project": 0.06,
    "draft_chunk": 0.08,
}


class HybridRetriever:
    def __init__(self, store: SQLiteIndexStore, vector_searcher: VectorSearcher | None = None):
        self.store = store
        self.vector_searcher = vector_searcher

    async def retrieve(self, request: RetrieveContextRequest) -> RetrieveContextResponse:
        self.store.ensure_schema()
        warnings: list[str] = []
        text_for_linking = " ".join(
            value
            for value in [request.query, request.selection, request.nearby_text, request.current_file or ""]
            if value
        )
        candidates: dict[int, Candidate] = {}

        with self.store._connect() as conn:
            linked_entities = self._link_entities(conn, text_for_linking)
            planning_assets = self._retrieve_planning_assets(request, warnings)
            self._add_planning_candidates(conn, candidates, planning_assets)
            self._add_relevant_asset_candidates(conn, candidates, request, linked_entities)
            self._add_graph_candidates(conn, candidates, linked_entities, request)

        self._add_fts_candidates(candidates, request, linked_entities, warnings)
        await self._add_vector_candidates(candidates, request, linked_entities, warnings)
        self._rerank(candidates, request, linked_entities)

        ranked = sorted(candidates.values(), key=lambda item: (-item.score, item.file_path, item.chunk_id))
        selected = ranked[: request.limit]
        sections, packed_context = self._pack_context(selected, planning_assets, request.max_context_chars)
        hits = [self._hit_from_candidate(candidate, request.query) for candidate in selected] if request.include_debug else []
        if not selected and not planning_assets:
            warnings.append("No retrieval context matched the request.")
        return RetrieveContextResponse(
            status="success" if selected or planning_assets else "partial_success",
            packed_context=packed_context,
            sections=sections,
            hits=hits,
            planning_assets=planning_assets,
            warnings=dedupe_preserve_order(warnings),
            trace_id=request.request_id,
        )

    def _link_entities(self, conn: sqlite3.Connection, text: str) -> list[LinkedEntity]:
        if not text.strip():
            return []
        rows = conn.execute(
            """
            SELECT e.id, e.canonical_name, COALESCE(m.surface_text, '') AS surface_text
            FROM entities e
            LEFT JOIN mentions m ON m.entity_id = e.id
            ORDER BY LENGTH(e.canonical_name) DESC, e.canonical_name
            """
        ).fetchall()
        linked: dict[int, LinkedEntity] = {}
        for row in rows:
            entity_id = int(row["id"])
            if entity_id in linked:
                continue
            canonical = str(row["canonical_name"])
            surfaces = [canonical, str(row["surface_text"] or "")]
            for surface in surfaces:
                surface = surface.strip()
                if len(surface) < 2:
                    continue
                if surface in text:
                    linked[entity_id] = LinkedEntity(entity_id, canonical, surface)
                    break
        return list(linked.values())[:12]

    def _retrieve_planning_assets(
        self, request: RetrieveContextRequest, warnings: list[str]
    ) -> list[PlanningContextAsset]:
        planning = self.store.retrieve_planning_context(
            PlanningContextRequest(
                request_id=request.request_id,
                current_file=request.current_file,
                project_name=request.project_name,
                volume_no=request.volume_no,
                chapter_no=request.chapter_no,
                scene_no=request.scene_no,
                beat_no=request.beat_no,
                include_descendants=False,
                max_depth=4,
                max_assets=20,
            )
        )
        warnings.extend(planning.warnings)
        return planning.assets

    def _add_planning_candidates(
        self,
        conn: sqlite3.Connection,
        candidates: dict[int, Candidate],
        planning_assets: list[PlanningContextAsset],
    ) -> None:
        for asset in planning_assets:
            for row in chunks_for_file_id(conn, asset.file_id):
                candidate = self._candidate_from_row(row)
                candidate.sources.add("planning")
                candidate.reasons.append(f"planning asset {asset.asset_type}: {asset.title}")
                candidate.metadata.update(
                    {
                        "planning_asset_id": asset.id,
                        "asset_type": asset.asset_type,
                        "project_name": asset.project_name,
                        "volume_no": asset.volume_no,
                        "chapter_no": asset.chapter_no,
                        "scene_no": asset.scene_no,
                        "beat_no": asset.beat_no,
                        "planning_depth": asset.depth,
                        "planning_direction": asset.direction,
                    }
                )
                merge_candidate(candidates, candidate)

    def _add_relevant_asset_candidates(
        self,
        conn: sqlite3.Connection,
        candidates: dict[int, Candidate],
        request: RetrieveContextRequest,
        linked_entities: list[LinkedEntity],
    ) -> None:
        terms = dedupe_preserve_order(
            [
                *important_terms(request.query),
                *[entity.canonical_name for entity in linked_entities],
            ]
        )
        if not terms:
            return
        rows = conn.execute(
            """
            SELECT pa.id, pa.file_id, pa.asset_type, pa.title, pa.summary
            FROM planning_assets pa
            JOIN files f ON f.id = pa.file_id
            WHERE f.is_deleted = 0
            ORDER BY
                CASE pa.asset_type
                    WHEN 'world' THEN 1
                    WHEN 'character_arc' THEN 2
                    WHEN 'plotline' THEN 3
                    WHEN 'chapter_goal' THEN 4
                    ELSE 5
                END,
                pa.id
            LIMIT 200
            """
        ).fetchall()
        for row in rows:
            haystack = f"{row['title']} {row['summary'] or ''}"
            matched = [term for term in terms if term in haystack]
            if not matched:
                continue
            for chunk_row in chunks_for_file_id(conn, int(row["file_id"])):
                candidate = self._candidate_from_row(chunk_row)
                candidate.sources.add("planning")
                candidate.reasons.append(
                    f"planning asset keyword match: {row['asset_type']} / {', '.join(matched[:3])}"
                )
                candidate.metadata.update(
                    {
                        "planning_asset_id": int(row["id"]),
                        "asset_type": row["asset_type"],
                    }
                )
                merge_candidate(candidates, candidate)

    def _add_graph_candidates(
        self,
        conn: sqlite3.Connection,
        candidates: dict[int, Candidate],
        linked_entities: list[LinkedEntity],
        request: RetrieveContextRequest,
    ) -> None:
        if not linked_entities:
            return
        entity_ids = [entity.entity_id for entity in linked_entities]
        placeholders = ",".join("?" for _ in entity_ids)
        rows = conn.execute(
            f"""
            SELECT DISTINCT
                c.id AS chunk_id,
                c.file_id,
                f.path AS file_path,
                c.heading,
                c.start_line,
                c.end_line,
                c.source_type,
                c.text,
                pa.id AS planning_asset_id,
                pa.asset_type,
                pa.project_name,
                pa.volume_no,
                pa.chapter_no,
                pa.scene_no,
                pa.beat_no
            FROM mentions m
            JOIN chunks c ON c.id = m.chunk_id
            JOIN files f ON f.id = c.file_id
            LEFT JOIN planning_assets pa ON pa.file_id = c.file_id
            WHERE m.entity_id IN ({placeholders}) AND f.is_deleted = 0
            ORDER BY c.id DESC
            LIMIT ?
            """,
            [*entity_ids, request.limit * 3],
        ).fetchall()
        entity_names = {entity.entity_id: entity.canonical_name for entity in linked_entities}
        for row in rows:
            candidate = self._candidate_from_row(row)
            candidate.sources.add("graph")
            candidate.reasons.append("entity mention graph match")
            candidate.matched_entities.update(entity_names.values())
            merge_candidate(candidates, candidate)

        asset_rows = conn.execute(
            f"""
            SELECT DISTINCT pa.file_id
            FROM planning_edges pe
            JOIN planning_assets pa ON pa.id = pe.source_asset_id
            JOIN files f ON f.id = pa.file_id
            WHERE pe.target_entity_id IN ({placeholders}) AND f.is_deleted = 0
            LIMIT ?
            """,
            [*entity_ids, request.limit],
        ).fetchall()
        for asset_row in asset_rows:
            for row in chunks_for_file_id(conn, int(asset_row["file_id"])):
                candidate = self._candidate_from_row(row)
                candidate.sources.add("graph")
                candidate.reasons.append("planning edge involves linked entity")
                candidate.matched_entities.update(entity_names.values())
                merge_candidate(candidates, candidate)

    def _add_fts_candidates(
        self,
        candidates: dict[int, Candidate],
        request: RetrieveContextRequest,
        linked_entities: list[LinkedEntity],
        warnings: list[str],
    ) -> None:
        queries = dedupe_preserve_order(
            [
                compact_query(request.query),
                *important_terms(request.query),
                *[entity.canonical_name for entity in linked_entities],
                *important_terms(request.selection),
                *important_terms(request.nearby_text)[:4],
            ]
        )
        for query in queries[:8]:
            if not query:
                continue
            response = self.store.search_fts(
                FTSSearchRequest(
                    request_id=request.request_id,
                    query=query,
                    limit=min(50, max(request.limit * 2, 10)),
                    file_path_prefix=request.file_path_prefix,
                    source_types=request.source_types,
                )
            )
            warnings.extend(response.warnings)
            for result in response.results:
                candidate = Candidate(
                    chunk_id=result.chunk_id,
                    file_id=result.file_id,
                    file_path=result.file_path,
                    heading=result.heading,
                    start_line=result.start_line,
                    end_line=result.end_line,
                    source_type=result.source_type,
                    text=result.text,
                    fts_score=max(result.score, 0.0),
                )
                candidate.sources.add("fts")
                candidate.reasons.append(f"FTS/BM25 query: {query}")
                candidate.matched_entities.update(result.matched_entities)
                merge_candidate(candidates, candidate)

    async def _add_vector_candidates(
        self,
        candidates: dict[int, Candidate],
        request: RetrieveContextRequest,
        linked_entities: list[LinkedEntity],
        warnings: list[str],
    ) -> None:
        if self.vector_searcher is None:
            warnings.append("Vector retrieval skipped: embedding provider is not configured.")
            return
        query = compact_query(" ".join([request.query, request.selection, request.nearby_text]))
        if not query:
            warnings.append("Vector retrieval skipped: query text is empty.")
            return
        try:
            response = await self.vector_searcher.search(
                VectorSearchRequest(
                    request_id=request.request_id,
                    query=query,
                    limit=min(50, max(request.limit * 2, 10)),
                    file_path_prefix=request.file_path_prefix,
                    source_types=request.source_types,
                    project_name=request.project_name,
                    volume_no=request.volume_no,
                    chapter_no=request.chapter_no,
                    scene_no=request.scene_no,
                    beat_no=request.beat_no,
                )
            )
        except Exception as exc:
            warnings.append(f"Vector retrieval failed: {exc}")
            return
        warnings.extend(response.warnings)
        for result in response.results:
            candidate = Candidate(
                chunk_id=result.chunk_id,
                file_id=result.file_id,
                file_path=result.file_path,
                heading=result.heading,
                start_line=result.start_line,
                end_line=result.end_line,
                source_type=result.source_type,
                text=result.text,
                vector_score=max(result.score, 0.0),
                metadata=dict(result.metadata),
            )
            candidate.sources.add("vector")
            candidate.reasons.append(f"vector similarity score {result.score:.3f}")
            candidate.matched_entities.update(result.matched_entities)
            merge_candidate(candidates, candidate)

    def _rerank(
        self,
        candidates: dict[int, Candidate],
        request: RetrieveContextRequest,
        linked_entities: list[LinkedEntity],
    ) -> None:
        linked_names = {entity.canonical_name for entity in linked_entities}
        for candidate in candidates.values():
            score = sum(SOURCE_WEIGHTS.get(source, 0.04) for source in candidate.sources)
            if candidate.fts_score:
                score += min(0.18, candidate.fts_score * 1000)
            if candidate.vector_score:
                score += min(0.20, candidate.vector_score)
            asset_type = str(candidate.metadata.get("asset_type") or "")
            if asset_type:
                score += ASSET_WEIGHTS.get(asset_type, 0.04)
            entity_hits = linked_names.intersection(candidate.matched_entities)
            for entity in linked_entities:
                if entity.canonical_name in candidate.text or entity.matched_surface in candidate.text:
                    entity_hits.add(entity.canonical_name)
            if entity_hits:
                score += min(0.18, 0.06 * len(entity_hits))
                candidate.reasons.append(f"entity match: {', '.join(sorted(entity_hits))}")
            chapter_no = number_or_none(candidate.metadata.get("chapter_no"))
            if request.chapter_no is not None and chapter_no is not None:
                distance = abs(request.chapter_no - chapter_no)
                score += max(0.0, 0.10 - min(distance, 10) * 0.01)
                candidate.reasons.append(f"chapter distance: {distance}")
                if chapter_no > request.chapter_no:
                    score -= 0.20
                    candidate.reasons.append("future chapter penalty")
            elif request.current_file and candidate.file_path == request.current_file:
                score += 0.08
                candidate.reasons.append("current file match")
            if candidate.source_type == "outline":
                score += 0.04
            candidate.score = round(max(score, 0.0), 6)

    def _pack_context(
        self,
        candidates: list[Candidate],
        planning_assets: list[PlanningContextAsset],
        max_chars: int,
    ) -> tuple[list[RetrieveContextSection], str]:
        sections: list[RetrieveContextSection] = []
        budget = max_chars

        planning_lines = []
        planning_citations = []
        for asset in planning_assets[:10]:
            line = f"- [{asset.asset_type}] {asset.title} ({asset.file_path})"
            if asset.summary:
                line = f"{line}: {asset.summary}"
            planning_lines.append(line)
            planning_citations.append(asset.file_path)
        if planning_lines:
            content = clamp_text("\n".join(planning_lines), budget)
            sections.append(RetrieveContextSection(title="Planning Assets", content=content, citations=planning_citations))
            budget -= len(content)

        grouped = [
            ("Entity Evidence", [c for c in candidates if "graph" in c.sources or c.matched_entities]),
            ("Author Text", [c for c in candidates if c.source_type != "outline" and "graph" not in c.sources]),
            ("Semantic / Keyword Hits", [c for c in candidates if c.source_type == "outline" or "vector" in c.sources or "fts" in c.sources]),
        ]
        used: set[int] = set()
        for title, group in grouped:
            lines: list[str] = []
            citations: list[str] = []
            for candidate in group:
                if candidate.chunk_id in used:
                    continue
                used.add(candidate.chunk_id)
                citations.append(candidate.citation)
                lines.append(
                    "\n".join(
                        [
                            f"--- {candidate.citation} | score={candidate.score:.3f} | sources={','.join(sorted(candidate.sources))}",
                            trim_chunk(candidate.text),
                        ]
                    )
                )
            if not lines or budget <= 0:
                continue
            content = clamp_text("\n\n".join(lines), budget)
            sections.append(RetrieveContextSection(title=title, content=content, citations=citations))
            budget -= len(content)

        packed = "\n\n".join(f"## {section.title}\n{section.content}" for section in sections)
        return sections, packed[:max_chars]

    def _hit_from_candidate(self, candidate: Candidate, query: str) -> RetrieveContextHit:
        return RetrieveContextHit(
            file_path=candidate.file_path,
            chunk_id=candidate.chunk_id,
            score=candidate.score,
            sources=sorted(candidate.sources),
            reasons=dedupe_preserve_order(candidate.reasons),
            matched_entities=sorted(candidate.matched_entities),
            snippet=build_snippet(candidate.text, query or " ".join(candidate.matched_entities)),
            metadata={
                **candidate.metadata,
                "heading": candidate.heading,
                "start_line": candidate.start_line,
                "end_line": candidate.end_line,
                "source_type": candidate.source_type,
            },
        )

    def _candidate_from_row(self, row: sqlite3.Row) -> Candidate:
        return Candidate(
            chunk_id=int(row["chunk_id"]),
            file_id=int(row["file_id"]),
            file_path=row["file_path"],
            heading=row["heading"],
            start_line=row["start_line"],
            end_line=row["end_line"],
            source_type=row["source_type"],
            text=row["text"],
            metadata={
                "planning_asset_id": row["planning_asset_id"],
                "asset_type": row["asset_type"],
                "project_name": row["project_name"],
                "volume_no": row["volume_no"],
                "chapter_no": row["chapter_no"],
                "scene_no": row["scene_no"],
                "beat_no": row["beat_no"],
            },
        )


def chunks_for_file_id(conn: sqlite3.Connection, file_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            c.id AS chunk_id,
            c.file_id,
            f.path AS file_path,
            c.heading,
            c.start_line,
            c.end_line,
            c.source_type,
            c.text,
            pa.id AS planning_asset_id,
            pa.asset_type,
            pa.project_name,
            pa.volume_no,
            pa.chapter_no,
            pa.scene_no,
            pa.beat_no
        FROM chunks c
        JOIN files f ON f.id = c.file_id
        LEFT JOIN planning_assets pa ON pa.file_id = c.file_id
        WHERE c.file_id = ? AND f.is_deleted = 0
        ORDER BY c.id
        """,
        (file_id,),
    ).fetchall()


def merge_candidate(candidates: dict[int, Candidate], candidate: Candidate) -> None:
    existing = candidates.get(candidate.chunk_id)
    if existing is None:
        candidates[candidate.chunk_id] = candidate
        return
    existing.sources.update(candidate.sources)
    existing.reasons.extend(candidate.reasons)
    existing.matched_entities.update(candidate.matched_entities)
    existing.metadata.update({key: value for key, value in candidate.metadata.items() if value is not None})
    existing.fts_score = max(existing.fts_score, candidate.fts_score)
    existing.vector_score = max(existing.vector_score, candidate.vector_score)


def compact_query(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def important_terms(text: str) -> list[str]:
    terms: list[str] = []
    for match in re.finditer(r"[\u3400-\u9fff]{2,}|[A-Za-z0-9_]{3,}", text):
        term = match.group(0)
        if len(term) > 8 and re.search(r"[\u3400-\u9fff]", term):
            terms.extend(term[index : index + 3] for index in range(0, len(term) - 2))
            terms.extend(term[index : index + 2] for index in range(0, len(term) - 1))
        else:
            terms.append(term)
    return terms


def dedupe_preserve_order(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = value.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def number_or_none(value: object) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def trim_chunk(text: str, limit: int = 1200) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return f"{cleaned[:limit].rstrip()}..."


def clamp_text(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    return f"{text[: max(0, limit - 3)].rstrip()}..."
