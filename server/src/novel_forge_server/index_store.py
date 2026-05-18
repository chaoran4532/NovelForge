from __future__ import annotations

import sqlite3
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from .markdown_index import IndexedMarkdown, parse_markdown
from .schemas import (
    FTSSearchRequest,
    FTSSearchResponse,
    FTSSearchResult,
    PlanningContextAsset,
    PlanningContextEdge,
    PlanningContextRequest,
    PlanningContextResponse,
    SyncApplyResponse,
    SyncFilePayload,
    SyncPlanResponse,
    SyncRequest,
)


SCHEMA_VERSION = "5"


@dataclass
class ExistingFile:
    id: int
    content_hash: str | None
    is_deleted: int


@dataclass
class PlanningAssetRow:
    id: int
    file_id: int
    file_path: str
    asset_type: str
    title: str
    status: str
    project_name: str | None
    volume_no: int | None
    chapter_no: int | None
    scene_no: int | None
    beat_no: int | None
    summary: str | None
    metadata_json: str | None


@dataclass
class ChapterSummaryRow:
    id: int
    file_id: int
    file_path: str
    title: str
    project_name: str | None
    volume_no: int | None
    chapter_no: int | None
    summary: str
    metadata_json: str | None


class SQLiteIndexStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path

    def plan(self, request: SyncRequest) -> SyncPlanResponse:
        warnings: list[str] = []
        files_to_upsert = 0
        files_to_delete = 0
        skipped_unchanged = 0
        estimated_chunks = 0
        estimated_entities = 0
        estimated_mentions = 0
        estimated_planning_assets = 0

        for file_payload in request.files:
            existing = self._get_existing_file(file_payload.path)
            if file_payload.event == "delete":
                if existing and not existing.is_deleted:
                    files_to_delete += 1
                else:
                    skipped_unchanged += 1
                continue

            if existing and not existing.is_deleted and existing.content_hash == file_payload.content_hash:
                skipped_unchanged += 1
                continue

            if file_payload.content is None:
                warnings.append(f"Missing content for upsert file: {file_payload.path}")
                continue

            indexed = parse_markdown(file_payload.path, file_payload.content, file_payload.content_hash)
            files_to_upsert += 1
            estimated_chunks += len(indexed.chunks)
            estimated_entities += len(indexed.entities)
            estimated_mentions += len(indexed.mentions)
            estimated_planning_assets += 1 if indexed.planning_asset else 0

        return SyncPlanResponse(
            status="success" if not warnings else "partial_success",
            files_to_upsert=files_to_upsert,
            files_to_delete=files_to_delete,
            skipped_unchanged=skipped_unchanged,
            estimated_chunks=estimated_chunks,
            estimated_entities=estimated_entities,
            estimated_mentions=estimated_mentions,
            estimated_planning_assets=estimated_planning_assets,
            warnings=warnings,
            trace_id=request.request_id,
        )

    def apply(self, request: SyncRequest) -> SyncApplyResponse:
        self.ensure_schema()
        warnings: list[str] = []
        files_upserted = 0
        files_deleted = 0
        chunks_indexed = 0
        fts_chunks_indexed = 0
        entities_upserted = 0
        mentions_indexed = 0
        planning_assets_indexed = 0
        planning_edges_indexed = 0
        skipped_unchanged = 0

        with self._connect() as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            for file_payload in request.files:
                existing = self._get_existing_file_with_conn(conn, file_payload.path)
                if file_payload.event == "delete":
                    if existing and not existing.is_deleted:
                        self._mark_file_deleted(conn, existing.id)
                        files_deleted += 1
                    else:
                        skipped_unchanged += 1
                    continue

                if existing and not existing.is_deleted and existing.content_hash == file_payload.content_hash:
                    skipped_unchanged += 1
                    continue

                if file_payload.content is None:
                    warnings.append(f"Missing content for upsert file: {file_payload.path}")
                    continue

                indexed = parse_markdown(file_payload.path, file_payload.content, file_payload.content_hash)
                file_id = self._upsert_file(conn, file_payload)
                self._clear_file_index(conn, file_id)
                chunk_ids = self._insert_chunks(conn, file_id, indexed)
                entity_ids = self._upsert_entities(conn, indexed, file_id)
                self._insert_mentions(conn, indexed, chunk_ids, entity_ids)
                self._insert_planning_asset(conn, file_id, indexed)
                self._insert_chapter_summary(conn, file_id, indexed)
                fts_chunks_indexed += self._insert_chunks_fts(conn, file_id, indexed, chunk_ids)

                files_upserted += 1
                chunks_indexed += len(indexed.chunks)
                entities_upserted += len(indexed.entities)
                mentions_indexed += len(indexed.mentions)
                planning_assets_indexed += 1 if indexed.planning_asset else 0

            if files_upserted > 0 or files_deleted > 0 or self._needs_planning_edge_rebuild(conn):
                planning_edges_indexed = self._rebuild_planning_edges(conn)

        return SyncApplyResponse(
            status="success" if not warnings else "partial_success",
            files_upserted=files_upserted,
            files_deleted=files_deleted,
            chunks_indexed=chunks_indexed,
            fts_chunks_indexed=fts_chunks_indexed,
            entities_upserted=entities_upserted,
            mentions_indexed=mentions_indexed,
            planning_assets_indexed=planning_assets_indexed,
            planning_edges_indexed=planning_edges_indexed,
            skipped_unchanged=skipped_unchanged,
            warnings=warnings,
            trace_id=request.request_id,
        )

    def retrieve_planning_context(self, request: PlanningContextRequest) -> PlanningContextResponse:
        self.ensure_schema()
        warnings: list[str] = []
        with self._connect() as conn:
            seed_rows = self._find_seed_assets(conn, request)
            if not seed_rows:
                warnings.append("No planning assets matched the request.")
                return PlanningContextResponse(
                    status="partial_success",
                    seed_assets=[],
                    assets=[],
                    edges=[],
                    warnings=warnings,
                    trace_id=request.request_id,
                )

            collected: dict[int, tuple[PlanningAssetRow, int, str]] = {
                row.id: (row, 0, "seed") for row in seed_rows
            }
            frontier = [(row.id, 0) for row in seed_rows]
            edge_ids: set[int] = set()

            while frontier and len(collected) < request.max_assets:
                asset_id, depth = frontier.pop(0)
                if depth >= request.max_depth:
                    continue
                rows = conn.execute(
                    """
                    SELECT id, source_asset_id, target_asset_id
                    FROM planning_edges
                    WHERE source_asset_id = ? AND target_asset_id IS NOT NULL
                    ORDER BY weight DESC, confidence DESC, id
                    """,
                    (asset_id,),
                ).fetchall()
                for edge_row in rows:
                    edge_ids.add(int(edge_row["id"]))
                    target_id = edge_row["target_asset_id"]
                    if target_id is None or target_id in collected:
                        continue
                    target = self._get_asset_by_id(conn, int(target_id))
                    if target is None:
                        continue
                    collected[target.id] = (target, depth + 1, "ancestor")
                    frontier.append((target.id, depth + 1))
                    if len(collected) >= request.max_assets:
                        break

            if request.include_descendants and len(collected) < request.max_assets:
                frontier = [(row.id, 0) for row in seed_rows]
                while frontier and len(collected) < request.max_assets:
                    asset_id, depth = frontier.pop(0)
                    if depth >= request.max_depth:
                        continue
                    rows = conn.execute(
                        """
                        SELECT id, source_asset_id, target_asset_id
                        FROM planning_edges
                        WHERE target_asset_id = ? AND source_asset_id IS NOT NULL
                        ORDER BY weight DESC, confidence DESC, id
                        """,
                        (asset_id,),
                    ).fetchall()
                    for edge_row in rows:
                        edge_ids.add(int(edge_row["id"]))
                        source_id = edge_row["source_asset_id"]
                        if source_id is None or source_id in collected:
                            continue
                        source = self._get_asset_by_id(conn, int(source_id))
                        if source is None:
                            continue
                        collected[source.id] = (source, depth + 1, "descendant")
                        frontier.append((source.id, depth + 1))
                        if len(collected) >= request.max_assets:
                            break

            asset_ids = set(collected.keys())
            for edge_row in self._edges_between_assets(conn, asset_ids):
                edge_ids.add(int(edge_row["id"]))

            asset_items = [
                self._planning_asset_response(row, depth, direction)
                for row, depth, direction in sorted(
                    collected.values(),
                    key=lambda item: (item[1], asset_sort_rank(item[0].asset_type), item[0].file_path),
                )
            ]
            seed_items = [self._planning_asset_response(row, 0, "seed") for row in seed_rows]
            edge_items = [self._planning_edge_response(row) for row in self._get_edges_by_ids(conn, edge_ids)]
            return PlanningContextResponse(
                status="success",
                seed_assets=seed_items,
                assets=asset_items,
                edges=edge_items,
                warnings=warnings,
                trace_id=request.request_id,
            )

    def retrieve_chapter_summaries(
        self,
        *,
        query: str = "",
        current_file: str | None = None,
        project_name: str | None = None,
        volume_no: int | None = None,
        chapter_no: int | None = None,
        limit: int = 12,
    ) -> list[ChapterSummaryRow]:
        self.ensure_schema()
        clauses = ["f.is_deleted = 0"]
        params: list[object] = []
        if project_name:
            clauses.append("(cs.project_name = ? OR cs.project_name IS NULL)")
            params.append(project_name)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    cs.id,
                    cs.file_id,
                    f.path AS file_path,
                    cs.title,
                    cs.project_name,
                    cs.volume_no,
                    cs.chapter_no,
                    cs.summary,
                    cs.metadata_json
                FROM chapter_summaries cs
                JOIN files f ON f.id = cs.file_id
                WHERE {' AND '.join(clauses)}
                ORDER BY cs.id DESC
                LIMIT 200
                """,
                params,
            ).fetchall()
        terms = important_summary_terms(query)
        current_path = (current_file or "").replace("\\", "/")
        scored: list[tuple[float, ChapterSummaryRow]] = []
        for row in rows:
            item = ChapterSummaryRow(
                id=int(row["id"]),
                file_id=int(row["file_id"]),
                file_path=row["file_path"],
                title=row["title"],
                project_name=row["project_name"],
                volume_no=row["volume_no"],
                chapter_no=row["chapter_no"],
                summary=row["summary"],
                metadata_json=row["metadata_json"],
            )
            score = 0.0
            haystack = f"{item.title} {item.summary} {item.file_path}"
            score += sum(1.0 for term in terms if term and term in haystack)
            if current_path and item.file_path == current_path:
                score += 2.0
            if volume_no is not None and item.volume_no == volume_no:
                score += 1.0
            if chapter_no is not None and item.chapter_no is not None:
                distance = abs(item.chapter_no - chapter_no)
                score += max(0.0, 2.0 - min(distance, 4) * 0.4)
            scored.append((score, item))
        scored.sort(key=lambda pair: (-pair[0], pair[1].file_path, pair[1].id))
        return [item for _, item in scored[:limit]]

    def retrieve_kg_signals(
        self,
        *,
        query: str = "",
        current_file: str | None = None,
        limit: int = 12,
    ) -> list[dict[str, object]]:
        self.ensure_schema()
        text = f"{query} {current_file or ''}"
        signals: list[dict[str, object]] = []
        with self._connect() as conn:
            if text.strip():
                rows = conn.execute(
                    """
                    SELECT e.id, e.canonical_name, e.entity_type, COUNT(m.id) AS mention_count
                    FROM entities e
                    LEFT JOIN mentions m ON m.entity_id = e.id
                    GROUP BY e.id
                    ORDER BY LENGTH(e.canonical_name) DESC, e.canonical_name
                    """
                ).fetchall()
                for row in rows:
                    name = str(row["canonical_name"])
                    if len(name) < 2 or name not in text:
                        continue
                    signals.append(
                        {
                            "kind": "entity",
                            "entity_id": int(row["id"]),
                            "name": name,
                            "entity_type": row["entity_type"] or "unknown",
                            "mention_count": int(row["mention_count"] or 0),
                            "reason": "query_entity_match",
                        }
                    )
                    if len(signals) >= limit:
                        return signals
            edge_rows = conn.execute(
                """
                SELECT pe.id, pe.relation_type, pe.source_type, pe.weight, pe.confidence,
                       source.title AS source_title, target.title AS target_title
                FROM planning_edges pe
                LEFT JOIN planning_assets source ON source.id = pe.source_asset_id
                LEFT JOIN planning_assets target ON target.id = pe.target_asset_id
                ORDER BY pe.weight DESC, pe.confidence DESC, pe.id
                LIMIT ?
                """,
                (max(0, limit - len(signals)),),
            ).fetchall()
        signals.extend(
            {
                "kind": "planning_edge",
                "edge_id": int(row["id"]),
                "relation_type": row["relation_type"],
                "source_type": row["source_type"],
                "source_title": row["source_title"],
                "target_title": row["target_title"],
                "weight": row["weight"],
                "confidence": row["confidence"],
                "reason": "planning_graph_edge",
            }
            for row in edge_rows
        )
        return signals[:limit]

    def search_fts(self, request: FTSSearchRequest) -> FTSSearchResponse:
        self.ensure_schema()
        warnings: list[str] = []
        match_query = build_fts_match_query(request.query)
        if match_query is None:
            warnings.append("Query has no searchable terms. Chinese one-character queries are not indexed by FTS.")
            return FTSSearchResponse(
                status="partial_success",
                results=[],
                warnings=warnings,
                trace_id=request.request_id,
            )

        clauses = ["chunks_fts MATCH ?", "f.is_deleted = 0"]
        params: list[object] = [match_query]
        if request.file_path_prefix:
            clauses.append("f.path LIKE ?")
            params.append(f"{normalize_ref(request.file_path_prefix)}%")
        if request.source_types:
            placeholders = ",".join("?" for _ in request.source_types)
            clauses.append(f"c.source_type IN ({placeholders})")
            params.extend(request.source_types)

        params.append(request.limit)
        query = f"""
            SELECT
                c.id AS chunk_id,
                c.file_id AS file_id,
                f.path AS file_path,
                c.heading AS heading,
                c.start_line AS start_line,
                c.end_line AS end_line,
                c.source_type AS source_type,
                c.text AS text,
                bm25(chunks_fts) AS rank
            FROM chunks_fts
            JOIN chunks c ON c.id = chunks_fts.rowid
            JOIN files f ON f.id = c.file_id
            WHERE {' AND '.join(clauses)}
            ORDER BY rank ASC, c.id ASC
            LIMIT ?
        """

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            results = [
                FTSSearchResult(
                    chunk_id=int(row["chunk_id"]),
                    file_id=int(row["file_id"]),
                    file_path=row["file_path"],
                    heading=row["heading"],
                    start_line=row["start_line"],
                    end_line=row["end_line"],
                    source_type=row["source_type"],
                    text=row["text"],
                    snippet=build_snippet(row["text"], request.query),
                    score=-float(row["rank"]),
                    matched_entities=self._entities_for_chunk(conn, int(row["chunk_id"])),
                )
                for row in rows
            ]

        if not results:
            warnings.append("No FTS results matched the query.")
        return FTSSearchResponse(
            status="success" if results else "partial_success",
            results=results,
            warnings=warnings,
            trace_id=request.request_id,
        )

    def ensure_schema(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS files (
                    id INTEGER PRIMARY KEY,
                    path TEXT UNIQUE NOT NULL,
                    title TEXT,
                    file_type TEXT,
                    mtime REAL,
                    content_hash TEXT,
                    is_deleted INTEGER DEFAULT 0,
                    created_at TEXT,
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY,
                    file_id INTEGER NOT NULL,
                    heading TEXT,
                    block_id TEXT,
                    start_line INTEGER,
                    end_line INTEGER,
                    text TEXT NOT NULL,
                    text_hash TEXT NOT NULL,
                    volume_no INTEGER,
                    chapter_no INTEGER,
                    scene_no INTEGER,
                    story_time TEXT,
                    source_type TEXT DEFAULT 'author_text',
                    created_at TEXT,
                    updated_at TEXT,
                    FOREIGN KEY(file_id) REFERENCES files(id)
                );

                CREATE TABLE IF NOT EXISTS entities (
                    id INTEGER PRIMARY KEY,
                    canonical_name TEXT UNIQUE NOT NULL,
                    entity_type TEXT,
                    source_file_id INTEGER,
                    importance_score REAL DEFAULT 0,
                    lifecycle_status TEXT DEFAULT 'active',
                    created_by TEXT,
                    created_at TEXT,
                    updated_at TEXT,
                    FOREIGN KEY(source_file_id) REFERENCES files(id)
                );

                CREATE TABLE IF NOT EXISTS mentions (
                    id INTEGER PRIMARY KEY,
                    entity_id INTEGER,
                    chunk_id INTEGER NOT NULL,
                    surface_text TEXT NOT NULL,
                    start_offset INTEGER,
                    end_offset INTEGER,
                    mention_type TEXT,
                    confidence REAL,
                    resolution_status TEXT DEFAULT 'resolved',
                    created_at TEXT,
                    FOREIGN KEY(entity_id) REFERENCES entities(id),
                    FOREIGN KEY(chunk_id) REFERENCES chunks(id)
                );

                CREATE TABLE IF NOT EXISTS planning_assets (
                    id INTEGER PRIMARY KEY,
                    file_id INTEGER NOT NULL,
                    asset_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT DEFAULT 'draft',
                    project_name TEXT,
                    volume_no INTEGER,
                    chapter_no INTEGER,
                    scene_no INTEGER,
                    beat_no INTEGER,
                    summary TEXT,
                    content_hash TEXT NOT NULL,
                    metadata_json TEXT,
                    created_at TEXT,
                    updated_at TEXT,
                    FOREIGN KEY(file_id) REFERENCES files(id)
                );

                CREATE TABLE IF NOT EXISTS chapter_summaries (
                    id INTEGER PRIMARY KEY,
                    file_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    project_name TEXT,
                    volume_no INTEGER,
                    chapter_no INTEGER,
                    summary TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    metadata_json TEXT,
                    created_at TEXT,
                    updated_at TEXT,
                    FOREIGN KEY(file_id) REFERENCES files(id)
                );

                CREATE TABLE IF NOT EXISTS planning_edges (
                    id INTEGER PRIMARY KEY,
                    source_asset_id INTEGER,
                    target_asset_id INTEGER,
                    source_entity_id INTEGER,
                    target_entity_id INTEGER,
                    relation_type TEXT NOT NULL,
                    evidence_chunk_id INTEGER,
                    weight REAL DEFAULT 1.0,
                    confidence REAL DEFAULT 1.0,
                    source_type TEXT,
                    created_at TEXT,
                    updated_at TEXT,
                    FOREIGN KEY(source_asset_id) REFERENCES planning_assets(id),
                    FOREIGN KEY(target_asset_id) REFERENCES planning_assets(id),
                    FOREIGN KEY(source_entity_id) REFERENCES entities(id),
                    FOREIGN KEY(target_entity_id) REFERENCES entities(id),
                    FOREIGN KEY(evidence_chunk_id) REFERENCES chunks(id)
                );

                CREATE TABLE IF NOT EXISTS proposals (
                    id INTEGER PRIMARY KEY,
                    proposal_type TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    target_path TEXT,
                    summary TEXT NOT NULL,
                    rationale TEXT,
                    risk_level TEXT NOT NULL DEFAULT 'medium',
                    confidence REAL,
                    payload_json TEXT NOT NULL,
                    evidence_refs_json TEXT NOT NULL,
                    accept_actions_json TEXT NOT NULL,
                    source_request_id TEXT,
                    source_trace_id TEXT,
                    source_endpoint TEXT,
                    warnings_json TEXT NOT NULL,
                    created_at TEXT,
                    updated_at TEXT,
                    decided_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_files_path ON files(path);
                CREATE INDEX IF NOT EXISTS idx_chunks_file_id ON chunks(file_id);
                CREATE INDEX IF NOT EXISTS idx_entities_canonical_name ON entities(canonical_name);
                CREATE INDEX IF NOT EXISTS idx_mentions_chunk_id ON mentions(chunk_id);
                CREATE INDEX IF NOT EXISTS idx_mentions_entity_id ON mentions(entity_id);
                CREATE INDEX IF NOT EXISTS idx_planning_assets_file_id ON planning_assets(file_id);
                CREATE INDEX IF NOT EXISTS idx_planning_assets_type ON planning_assets(asset_type);
                CREATE INDEX IF NOT EXISTS idx_chapter_summaries_file_id ON chapter_summaries(file_id);
                CREATE INDEX IF NOT EXISTS idx_chapter_summaries_chapter ON chapter_summaries(project_name, volume_no, chapter_no);
                CREATE INDEX IF NOT EXISTS idx_planning_edges_source_asset_id ON planning_edges(source_asset_id);
                CREATE INDEX IF NOT EXISTS idx_planning_edges_target_asset_id ON planning_edges(target_asset_id);
                CREATE INDEX IF NOT EXISTS idx_planning_edges_target_entity_id ON planning_edges(target_entity_id);
                CREATE INDEX IF NOT EXISTS idx_planning_edges_relation_type ON planning_edges(relation_type);
                CREATE INDEX IF NOT EXISTS idx_proposals_status ON proposals(status);
                CREATE INDEX IF NOT EXISTS idx_proposals_type ON proposals(proposal_type);
                CREATE INDEX IF NOT EXISTS idx_proposals_source_request_id ON proposals(source_request_id);
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    text UNINDEXED,
                    file_path UNINDEXED,
                    heading,
                    entity_names,
                    planning_title,
                    search_text,
                    tokenize = 'unicode61'
                )
                """
            )
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('schema_version', ?)",
                (SCHEMA_VERSION,),
            )
            self._ensure_fts_populated(conn)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _get_existing_file(self, path: str) -> ExistingFile | None:
        if not self.db_path.exists():
            return None
        with self._connect() as conn:
            return self._get_existing_file_with_conn(conn, path)

    def _get_existing_file_with_conn(self, conn: sqlite3.Connection, path: str) -> ExistingFile | None:
        row = conn.execute(
            "SELECT id, content_hash, is_deleted FROM files WHERE path = ?",
            (path,),
        ).fetchone()
        if row is None:
            return None
        return ExistingFile(id=row["id"], content_hash=row["content_hash"], is_deleted=row["is_deleted"])

    def _mark_file_deleted(self, conn: sqlite3.Connection, file_id: int) -> None:
        now = utc_now()
        self._clear_file_index(conn, file_id)
        conn.execute(
            "UPDATE files SET is_deleted = 1, updated_at = ? WHERE id = ?",
            (now, file_id),
        )

    def _upsert_file(self, conn: sqlite3.Connection, file_payload: SyncFilePayload) -> int:
        now = utc_now()
        title = file_payload.path.rsplit("/", 1)[-1].removesuffix(".md")
        row = conn.execute("SELECT id FROM files WHERE path = ?", (file_payload.path,)).fetchone()
        if row:
            conn.execute(
                """
                UPDATE files
                SET title = ?, file_type = ?, mtime = ?, content_hash = ?, is_deleted = 0, updated_at = ?
                WHERE id = ?
                """,
                (title, "unknown", file_payload.mtime, file_payload.content_hash, now, row["id"]),
            )
            return int(row["id"])
        cursor = conn.execute(
            """
            INSERT INTO files(path, title, file_type, mtime, content_hash, is_deleted, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (file_payload.path, title, "unknown", file_payload.mtime, file_payload.content_hash, now, now),
        )
        return int(cursor.lastrowid)

    def _clear_file_index(self, conn: sqlite3.Connection, file_id: int) -> None:
        chunk_rows = conn.execute("SELECT id FROM chunks WHERE file_id = ?", (file_id,)).fetchall()
        chunk_ids = [row["id"] for row in chunk_rows]
        if chunk_ids:
            placeholders = ",".join("?" for _ in chunk_ids)
            conn.execute(f"DELETE FROM mentions WHERE chunk_id IN ({placeholders})", chunk_ids)
            conn.execute(f"DELETE FROM planning_edges WHERE evidence_chunk_id IN ({placeholders})", chunk_ids)
            conn.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({placeholders})", chunk_ids)
        asset_rows = conn.execute("SELECT id FROM planning_assets WHERE file_id = ?", (file_id,)).fetchall()
        asset_ids = [row["id"] for row in asset_rows]
        if asset_ids:
            placeholders = ",".join("?" for _ in asset_ids)
            conn.execute(
                f"DELETE FROM planning_edges WHERE source_asset_id IN ({placeholders}) OR target_asset_id IN ({placeholders})",
                [*asset_ids, *asset_ids],
            )
        conn.execute("DELETE FROM planning_assets WHERE file_id = ?", (file_id,))
        conn.execute("DELETE FROM chapter_summaries WHERE file_id = ?", (file_id,))
        conn.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))

    def _insert_chunks(self, conn: sqlite3.Connection, file_id: int, indexed: IndexedMarkdown) -> list[int]:
        now = utc_now()
        chunk_ids: list[int] = []
        for chunk in indexed.chunks:
            cursor = conn.execute(
                """
                INSERT INTO chunks(file_id, heading, start_line, end_line, text, text_hash, source_type, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    chunk.heading,
                    chunk.start_line,
                    chunk.end_line,
                    chunk.text,
                    chunk.text_hash,
                    chunk.source_type,
                    now,
                    now,
                ),
            )
            chunk_ids.append(int(cursor.lastrowid))
        return chunk_ids

    def _upsert_entities(
        self, conn: sqlite3.Connection, indexed: IndexedMarkdown, file_id: int
    ) -> dict[str, int]:
        now = utc_now()
        entity_ids: dict[str, int] = {}
        for entity in indexed.entities:
            row = conn.execute(
                "SELECT id, entity_type FROM entities WHERE canonical_name = ?",
                (entity.canonical_name,),
            ).fetchone()
            if row:
                entity_type = row["entity_type"]
                next_type = entity.entity_type if entity_type in {None, "", "unknown"} else entity_type
                conn.execute(
                    """
                    UPDATE entities
                    SET entity_type = ?, source_file_id = COALESCE(source_file_id, ?), updated_at = ?
                    WHERE id = ?
                    """,
                    (next_type, file_id, now, row["id"]),
                )
                entity_ids[entity.canonical_name] = int(row["id"])
                continue
            cursor = conn.execute(
                """
                INSERT INTO entities(
                    canonical_name, entity_type, source_file_id, importance_score,
                    lifecycle_status, created_by, created_at, updated_at
                )
                VALUES(?, ?, ?, 0, 'active', 'system', ?, ?)
                """,
                (entity.canonical_name, entity.entity_type, file_id, now, now),
            )
            entity_ids[entity.canonical_name] = int(cursor.lastrowid)
        return entity_ids

    def _insert_mentions(
        self,
        conn: sqlite3.Connection,
        indexed: IndexedMarkdown,
        chunk_ids: list[int],
        entity_ids: dict[str, int],
    ) -> None:
        now = utc_now()
        for mention in indexed.mentions:
            if mention.chunk_index >= len(chunk_ids):
                continue
            conn.execute(
                """
                INSERT INTO mentions(
                    entity_id, chunk_id, surface_text, start_offset, end_offset,
                    mention_type, confidence, resolution_status, created_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entity_ids.get(mention.canonical_name),
                    chunk_ids[mention.chunk_index],
                    mention.surface_text,
                    mention.start_offset,
                    mention.end_offset,
                    mention.mention_type,
                    mention.confidence,
                    mention.resolution_status,
                    now,
                ),
            )

    def _insert_planning_asset(self, conn: sqlite3.Connection, file_id: int, indexed: IndexedMarkdown) -> None:
        asset = indexed.planning_asset
        if asset is None:
            return
        now = utc_now()
        conn.execute(
            """
            INSERT INTO planning_assets(
                file_id, asset_type, title, status, project_name, volume_no,
                chapter_no, scene_no, beat_no, summary, content_hash,
                metadata_json, created_at, updated_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                file_id,
                asset.asset_type,
                asset.title,
                asset.status,
                asset.project_name,
                asset.volume_no,
                asset.chapter_no,
                asset.scene_no,
                asset.beat_no,
                asset.summary,
                asset.content_hash,
                asset.metadata_json,
                now,
                now,
            ),
        )

    def _insert_chapter_summary(self, conn: sqlite3.Connection, file_id: int, indexed: IndexedMarkdown) -> None:
        summary = indexed.chapter_summary
        if summary is None:
            return
        now = utc_now()
        conn.execute(
            """
            INSERT INTO chapter_summaries(
                file_id, title, project_name, volume_no, chapter_no, summary,
                content_hash, metadata_json, created_at, updated_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                file_id,
                summary.title,
                summary.project_name,
                summary.volume_no,
                summary.chapter_no,
                summary.summary,
                summary.content_hash,
                summary.metadata_json,
                now,
                now,
            ),
        )

    def _insert_chunks_fts(
        self,
        conn: sqlite3.Connection,
        file_id: int,
        indexed: IndexedMarkdown,
        chunk_ids: list[int],
    ) -> int:
        planning_title = indexed.planning_asset.title if indexed.planning_asset else ""
        count = 0
        for chunk_index, chunk_id in enumerate(chunk_ids):
            chunk = indexed.chunks[chunk_index]
            entity_names = entity_names_for_chunk(indexed, chunk_index)
            self._insert_chunk_fts_row(
                conn,
                chunk_id=chunk_id,
                text=chunk.text,
                file_path=indexed.path,
                heading=chunk.heading or "",
                entity_names=entity_names,
                planning_title=planning_title,
            )
            count += 1
        return count

    def _insert_chunk_fts_row(
        self,
        conn: sqlite3.Connection,
        *,
        chunk_id: int,
        text: str,
        file_path: str,
        heading: str,
        entity_names: str,
        planning_title: str,
    ) -> None:
        searchable = "\n".join(
            [
                text,
                file_path,
                heading,
                entity_names,
                planning_title,
                cjk_ngram_text(" ".join([text, file_path, heading, entity_names, planning_title])),
            ]
        )
        conn.execute(
            """
            INSERT INTO chunks_fts(rowid, text, file_path, heading, entity_names, planning_title, search_text)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (chunk_id, text, file_path, heading, entity_names, planning_title, searchable),
        )

    def _ensure_fts_populated(self, conn: sqlite3.Connection) -> None:
        chunk_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM chunks c
            JOIN files f ON f.id = c.file_id
            WHERE f.is_deleted = 0
            """
        ).fetchone()[0]
        fts_count = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        if chunk_count == fts_count:
            return
        self._rebuild_chunks_fts(conn)

    def _rebuild_chunks_fts(self, conn: sqlite3.Connection) -> int:
        conn.execute("DELETE FROM chunks_fts")
        rows = conn.execute(
            """
            SELECT
                c.id AS chunk_id,
                c.file_id AS file_id,
                c.heading AS heading,
                c.text AS text,
                f.path AS file_path,
                pa.title AS planning_title
            FROM chunks c
            JOIN files f ON f.id = c.file_id
            LEFT JOIN planning_assets pa ON pa.file_id = c.file_id
            WHERE f.is_deleted = 0
            ORDER BY c.id
            """
        ).fetchall()
        for row in rows:
            self._insert_chunk_fts_row(
                conn,
                chunk_id=int(row["chunk_id"]),
                text=row["text"],
                file_path=row["file_path"],
                heading=row["heading"] or "",
                entity_names="\n".join(self._entities_for_chunk(conn, int(row["chunk_id"]))),
                planning_title=row["planning_title"] or "",
            )
        return len(rows)

    def _rebuild_planning_edges(self, conn: sqlite3.Connection) -> int:
        conn.execute("DELETE FROM planning_edges")
        assets = self._all_planning_assets(conn)
        if not assets:
            return 0

        inserted: set[tuple[int | None, int | None, int | None, int | None, str]] = set()
        for asset in assets:
            metadata = metadata_dict(asset.metadata_json)
            for parent_ref in metadata_list(metadata.get("parents")):
                parent = find_asset_by_ref(assets, parent_ref)
                if parent:
                    self._insert_planning_edge(
                        conn,
                        inserted,
                        source_asset_id=asset.id,
                        target_asset_id=parent.id,
                        relation_type="derives_from",
                        source_type="frontmatter_parent",
                        weight=1.0,
                        confidence=1.0,
                    )

            for entity_id in self._entity_ids_mentioned_by_asset(conn, asset):
                self._insert_planning_edge(
                    conn,
                    inserted,
                    source_asset_id=asset.id,
                    target_entity_id=entity_id,
                    relation_type="involves_entity",
                    source_type="wikilink_mention",
                    weight=0.95,
                    confidence=0.95,
                )

            for plotline_ref in metadata_list(metadata.get("related_plotlines")):
                plotline = find_asset_by_ref(
                    [candidate for candidate in assets if candidate.asset_type == "plotline"],
                    plotline_ref,
                )
                if plotline:
                    self._insert_planning_edge(
                        conn,
                        inserted,
                        source_asset_id=asset.id,
                        target_asset_id=plotline.id,
                        relation_type="advances_plotline",
                        source_type="frontmatter_related_plotlines",
                        weight=0.85,
                        confidence=0.85,
                    )

        for asset in assets:
            parent = self._infer_parent_asset(asset, assets)
            if not parent:
                continue
            relation_type = "fulfills" if asset.asset_type == "draft_chunk" else "derives_from"
            self._insert_planning_edge(
                conn,
                inserted,
                source_asset_id=asset.id,
                target_asset_id=parent.id,
                relation_type=relation_type,
                source_type="system_hierarchy",
                weight=0.75,
                confidence=0.75,
            )
        return len(inserted)

    def _needs_planning_edge_rebuild(self, conn: sqlite3.Connection) -> bool:
        asset_count = conn.execute("SELECT COUNT(*) FROM planning_assets").fetchone()[0]
        if asset_count == 0:
            return False
        edge_count = conn.execute("SELECT COUNT(*) FROM planning_edges").fetchone()[0]
        return edge_count == 0

    def _infer_parent_asset(self, asset: PlanningAssetRow, assets: list[PlanningAssetRow]) -> PlanningAssetRow | None:
        if asset.asset_type == "volume_outline":
            return best_matching_asset(asset, assets, {"series_outline"})
        if asset.asset_type == "chapter_goal":
            if asset.volume_no is None:
                return None
            return best_matching_asset(asset, assets, {"volume_outline"}, require_volume=True)
        if asset.asset_type == "scene_list":
            if asset.volume_no is None or asset.chapter_no is None:
                return None
            return best_matching_asset(asset, assets, {"chapter_goal"}, require_volume=True, require_chapter=True)
        if asset.asset_type == "scene_beat":
            if asset.volume_no is None or asset.chapter_no is None or asset.scene_no is None:
                return None
            return best_matching_asset(
                asset,
                assets,
                {"scene_list"},
                require_volume=True,
                require_chapter=True,
            )
        if asset.asset_type == "draft_chunk":
            if asset.volume_no is None or asset.chapter_no is None:
                return None
            return (
                best_matching_asset(
                    asset,
                    assets,
                    {"scene_beat"},
                    require_volume=True,
                    require_chapter=True,
                    require_scene=True,
                    require_beat=True,
                )
                or best_matching_asset(
                    asset,
                    assets,
                    {"scene_beat"},
                    require_volume=True,
                    require_chapter=True,
                    require_scene=True,
                )
                or best_matching_asset(
                    asset,
                    assets,
                    {"scene_list"},
                    require_volume=True,
                    require_chapter=True,
                )
                or best_matching_asset(asset, assets, {"chapter_goal"}, require_volume=True, require_chapter=True)
            )
        return None

    def _entity_ids_mentioned_by_asset(self, conn: sqlite3.Connection, asset: PlanningAssetRow) -> list[int]:
        rows = conn.execute(
            """
            SELECT DISTINCT m.entity_id
            FROM chunks c
            JOIN mentions m ON m.chunk_id = c.id
            WHERE c.file_id = ? AND m.entity_id IS NOT NULL
            ORDER BY m.entity_id
            """,
            (asset.file_id,),
        ).fetchall()
        return [int(row["entity_id"]) for row in rows]

    def _entities_for_chunk(self, conn: sqlite3.Connection, chunk_id: int) -> list[str]:
        rows = conn.execute(
            """
            SELECT DISTINCT e.canonical_name, m.surface_text
            FROM mentions m
            LEFT JOIN entities e ON e.id = m.entity_id
            WHERE m.chunk_id = ?
            ORDER BY e.canonical_name, m.surface_text
            """,
            (chunk_id,),
        ).fetchall()
        names: list[str] = []
        seen: set[str] = set()
        for row in rows:
            for value in (row["canonical_name"], row["surface_text"]):
                if value and value not in seen:
                    seen.add(value)
                    names.append(value)
        return names

    def _insert_planning_edge(
        self,
        conn: sqlite3.Connection,
        inserted: set[tuple[int | None, int | None, int | None, int | None, str]],
        *,
        relation_type: str,
        source_asset_id: int | None = None,
        target_asset_id: int | None = None,
        source_entity_id: int | None = None,
        target_entity_id: int | None = None,
        weight: float = 1.0,
        confidence: float = 1.0,
        source_type: str | None = None,
    ) -> None:
        key = (source_asset_id, target_asset_id, source_entity_id, target_entity_id, relation_type)
        if key in inserted:
            return
        inserted.add(key)
        now = utc_now()
        conn.execute(
            """
            INSERT INTO planning_edges(
                source_asset_id, target_asset_id, source_entity_id, target_entity_id,
                relation_type, weight, confidence, source_type, created_at, updated_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source_asset_id,
                target_asset_id,
                source_entity_id,
                target_entity_id,
                relation_type,
                weight,
                confidence,
                source_type,
                now,
                now,
            ),
        )

    def _upsert_named_entity(self, conn: sqlite3.Connection, entity_name: str) -> int:
        now = utc_now()
        row = conn.execute("SELECT id FROM entities WHERE canonical_name = ?", (entity_name,)).fetchone()
        if row:
            return int(row["id"])
        cursor = conn.execute(
            """
            INSERT INTO entities(
                canonical_name, entity_type, importance_score, lifecycle_status,
                created_by, created_at, updated_at
            )
            VALUES(?, 'unknown', 0, 'active', 'system', ?, ?)
            """,
            (entity_name, now, now),
        )
        return int(cursor.lastrowid)

    def _all_planning_assets(self, conn: sqlite3.Connection) -> list[PlanningAssetRow]:
        rows = conn.execute(
            """
            SELECT pa.*, f.path AS file_path
            FROM planning_assets pa
            JOIN files f ON f.id = pa.file_id
            WHERE f.is_deleted = 0
            ORDER BY pa.id
            """
        ).fetchall()
        return [planning_asset_row(row) for row in rows]

    def _find_seed_assets(self, conn: sqlite3.Connection, request: PlanningContextRequest) -> list[PlanningAssetRow]:
        if request.asset_id is not None:
            asset = self._get_asset_by_id(conn, request.asset_id)
            return [asset] if asset else []
        if request.current_file:
            rows = conn.execute(
                """
                SELECT pa.*, f.path AS file_path
                FROM planning_assets pa
                JOIN files f ON f.id = pa.file_id
                WHERE f.path = ? AND f.is_deleted = 0
                ORDER BY pa.id
                """,
                (request.current_file,),
            ).fetchall()
            if rows:
                return [planning_asset_row(row) for row in rows]

        clauses = ["f.is_deleted = 0"]
        params: list[object] = []
        if request.project_name:
            clauses.append("(pa.project_name = ? OR pa.project_name IS NULL)")
            params.append(request.project_name)
        if request.volume_no is not None:
            clauses.append("pa.volume_no = ?")
            params.append(request.volume_no)
        if request.chapter_no is not None:
            clauses.append("pa.chapter_no = ?")
            params.append(request.chapter_no)
        if request.scene_no is not None:
            clauses.append("pa.scene_no = ?")
            params.append(request.scene_no)
        if request.beat_no is not None:
            clauses.append("pa.beat_no = ?")
            params.append(request.beat_no)

        query = f"""
            SELECT pa.*, f.path AS file_path
            FROM planning_assets pa
            JOIN files f ON f.id = pa.file_id
            WHERE {' AND '.join(clauses)}
            ORDER BY
                CASE pa.asset_type
                    WHEN 'scene_beat' THEN 1
                    WHEN 'scene_list' THEN 2
                    WHEN 'chapter_goal' THEN 3
                    WHEN 'volume_outline' THEN 4
                    WHEN 'series_outline' THEN 5
                    ELSE 6
                END,
                pa.id
            LIMIT ?
        """
        params.append(request.max_assets)
        rows = conn.execute(query, params).fetchall()
        return [planning_asset_row(row) for row in rows]

    def _get_asset_by_id(self, conn: sqlite3.Connection, asset_id: int) -> PlanningAssetRow | None:
        row = conn.execute(
            """
            SELECT pa.*, f.path AS file_path
            FROM planning_assets pa
            JOIN files f ON f.id = pa.file_id
            WHERE pa.id = ? AND f.is_deleted = 0
            """,
            (asset_id,),
        ).fetchone()
        return planning_asset_row(row) if row else None

    def _edges_between_assets(self, conn: sqlite3.Connection, asset_ids: set[int]) -> list[sqlite3.Row]:
        if not asset_ids:
            return []
        placeholders = ",".join("?" for _ in asset_ids)
        return conn.execute(
            f"""
            SELECT *
            FROM planning_edges
            WHERE source_asset_id IN ({placeholders}) AND target_asset_id IN ({placeholders})
            ORDER BY id
            """,
            [*asset_ids, *asset_ids],
        ).fetchall()

    def _get_edges_by_ids(self, conn: sqlite3.Connection, edge_ids: set[int]) -> list[sqlite3.Row]:
        if not edge_ids:
            return []
        placeholders = ",".join("?" for _ in edge_ids)
        return conn.execute(
            f"SELECT * FROM planning_edges WHERE id IN ({placeholders}) ORDER BY id",
            list(edge_ids),
        ).fetchall()

    def _planning_asset_response(
        self, row: PlanningAssetRow, depth: int, direction: str
    ) -> PlanningContextAsset:
        return PlanningContextAsset(
            id=row.id,
            file_id=row.file_id,
            file_path=row.file_path,
            asset_type=row.asset_type,
            title=row.title,
            status=row.status,
            project_name=row.project_name,
            volume_no=row.volume_no,
            chapter_no=row.chapter_no,
            scene_no=row.scene_no,
            beat_no=row.beat_no,
            summary=row.summary,
            metadata=metadata_dict(row.metadata_json),
            depth=depth,
            direction=direction,  # type: ignore[arg-type]
        )

    def _planning_edge_response(self, row: sqlite3.Row) -> PlanningContextEdge:
        return PlanningContextEdge(
            id=int(row["id"]),
            source_asset_id=row["source_asset_id"],
            target_asset_id=row["target_asset_id"],
            source_entity_id=row["source_entity_id"],
            target_entity_id=row["target_entity_id"],
            relation_type=row["relation_type"],
            weight=row["weight"],
            confidence=row["confidence"],
            source_type=row["source_type"],
        )


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


CJK_SEQUENCE_RE = re.compile(r"[\u3400-\u9fff]+")
WORD_RE = re.compile(r"[A-Za-z0-9_]+")


def entity_names_for_chunk(indexed: IndexedMarkdown, chunk_index: int) -> str:
    names: list[str] = []
    seen: set[str] = set()
    for mention in indexed.mentions:
        if mention.chunk_index != chunk_index:
            continue
        for value in (mention.canonical_name, mention.surface_text):
            if value and value not in seen:
                seen.add(value)
                names.append(value)
    return "\n".join(names)


def important_summary_terms(query: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for match in CJK_SEQUENCE_RE.finditer(query):
        sequence = match.group(0)
        candidates = [sequence] if len(sequence) <= 4 else [
            sequence[index : index + 2] for index in range(0, len(sequence) - 1)
        ]
        for term in candidates:
            if len(term) >= 2 and term not in seen:
                seen.add(term)
                terms.append(term)
    for match in WORD_RE.finditer(query):
        term = match.group(0)
        if len(term) >= 2 and term not in seen:
            seen.add(term)
            terms.append(term)
    return terms[:24]


def cjk_ngram_text(text: str) -> str:
    tokens: list[str] = []
    for match in CJK_SEQUENCE_RE.finditer(text):
        sequence = match.group(0)
        if len(sequence) < 2:
            continue
        for size in (2, 3):
            if len(sequence) < size:
                continue
            tokens.extend(sequence[index : index + size] for index in range(0, len(sequence) - size + 1))
    return " ".join(tokens)


def build_fts_match_query(query: str) -> str | None:
    terms: list[str] = []
    seen: set[str] = set()
    compact_query = query.strip()
    if compact_query and not re.search(r"\s", compact_query) and len(compact_query) > 1:
        seen.add(compact_query)
        terms.append(compact_query)

    for match in CJK_SEQUENCE_RE.finditer(query):
        sequence = match.group(0)
        cjk_terms = [sequence] if 2 <= len(sequence) <= 3 else []
        if len(sequence) > 3:
            cjk_terms.extend(
                sequence[index : index + 3] for index in range(0, len(sequence) - 2)
            )
            cjk_terms.extend(
                sequence[index : index + 2] for index in range(0, len(sequence) - 1)
            )
        for term in cjk_terms:
            if term not in seen:
                seen.add(term)
                terms.append(term)

    should_add_word_terms = not (
        compact_query and not re.search(r"\s", compact_query) and CJK_SEQUENCE_RE.search(compact_query)
    )
    if should_add_word_terms:
        for match in WORD_RE.finditer(query):
            term = match.group(0)
            if term not in seen:
                seen.add(term)
                terms.append(term)

    if not terms:
        return None
    return " ".join(quote_fts_term(term) for term in terms)


def quote_fts_term(term: str) -> str:
    return f'"{term.replace(chr(34), chr(34) + chr(34))}"'


def build_snippet(text: str, query: str, radius: int = 48) -> str:
    terms = snippet_terms(query)
    lowered = text.lower()
    match_start: int | None = None
    match_end: int | None = None
    for term in terms:
        index = lowered.find(term.lower())
        if index >= 0 and (match_start is None or index < match_start):
            match_start = index
            match_end = index + len(term)

    if match_start is None or match_end is None:
        snippet = text[: radius * 2].strip()
        return f"{snippet}..." if len(text) > len(snippet) else snippet

    start = max(0, match_start - radius)
    end = min(len(text), match_end + radius)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text) else ""
    return f"{prefix}{text[start:match_start]}[{text[match_start:match_end]}]{text[match_end:end]}{suffix}".strip()


def snippet_terms(query: str) -> list[str]:
    terms: list[str] = []
    for match in CJK_SEQUENCE_RE.finditer(query):
        if len(match.group(0)) >= 2:
            terms.append(match.group(0))
    terms.extend(match.group(0) for match in WORD_RE.finditer(query))
    return sorted(set(terms), key=len, reverse=True)


def planning_asset_row(row: sqlite3.Row) -> PlanningAssetRow:
    return PlanningAssetRow(
        id=int(row["id"]),
        file_id=int(row["file_id"]),
        file_path=row["file_path"],
        asset_type=row["asset_type"],
        title=row["title"],
        status=row["status"],
        project_name=row["project_name"],
        volume_no=row["volume_no"],
        chapter_no=row["chapter_no"],
        scene_no=row["scene_no"],
        beat_no=row["beat_no"],
        summary=row["summary"],
        metadata_json=row["metadata_json"],
    )


def metadata_dict(metadata_json: str | None) -> dict:
    if not metadata_json:
        return {}
    try:
        parsed = json.loads(metadata_json)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def metadata_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def find_asset_by_ref(assets: list[PlanningAssetRow], ref: str) -> PlanningAssetRow | None:
    normalized = normalize_ref(ref)
    if not normalized:
        return None
    for asset in assets:
        asset_path = normalize_ref(asset.file_path)
        if asset_path == normalized or asset_path.endswith(f"/{normalized}"):
            return asset
    ref_name = PurePosixPath(normalized).name.removesuffix(".md")
    for asset in assets:
        asset_name = PurePosixPath(normalize_ref(asset.file_path)).name.removesuffix(".md")
        if asset.title == ref or asset.title == ref_name or asset_name == ref_name:
            return asset
    return None


def normalize_ref(ref: str) -> str:
    return ref.replace("\\", "/").strip().strip("/")


def best_matching_asset(
    child: PlanningAssetRow,
    assets: list[PlanningAssetRow],
    asset_types: set[str],
    *,
    require_volume: bool = False,
    require_chapter: bool = False,
    require_scene: bool = False,
    require_beat: bool = False,
) -> PlanningAssetRow | None:
    candidates: list[PlanningAssetRow] = []
    for asset in assets:
        if asset.id == child.id or asset.asset_type not in asset_types:
            continue
        if child.project_name and asset.project_name and child.project_name != asset.project_name:
            continue
        if require_volume and child.volume_no is not None and asset.volume_no != child.volume_no:
            continue
        if require_chapter and child.chapter_no is not None and asset.chapter_no != child.chapter_no:
            continue
        if require_scene and child.scene_no is not None and asset.scene_no != child.scene_no:
            continue
        if require_beat and child.beat_no is not None and asset.beat_no != child.beat_no:
            continue
        candidates.append(asset)
    return sorted(candidates, key=lambda asset: (asset_sort_rank(asset.asset_type), asset.file_path))[0] if candidates else None


def asset_sort_rank(asset_type: str) -> int:
    ranks = {
        "scene_beat": 0,
        "scene_list": 1,
        "chapter_goal": 2,
        "volume_outline": 3,
        "series_outline": 4,
        "plotline": 5,
        "character_arc": 6,
        "world": 7,
        "project": 8,
    }
    return ranks.get(asset_type, 99)
