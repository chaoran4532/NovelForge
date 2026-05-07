from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .providers.base import EmbeddingProvider
from .schemas import SyncFilePayload, VectorSearchRequest, VectorSearchResponse, VectorSearchResult


@dataclass
class VectorSyncResult:
    chunks_indexed: int = 0
    chunks_deleted: int = 0
    chunks_skipped: int = 0
    warnings: list[str] | None = None

    @property
    def warning_list(self) -> list[str]:
        return self.warnings or []


@dataclass
class ChunkVectorRecord:
    chunk_id: int
    file_id: int
    file_path: str
    heading: str | None
    start_line: int | None
    end_line: int | None
    source_type: str | None
    text: str
    text_hash: str
    planning_asset_id: int | None
    asset_type: str | None
    project_name: str | None
    volume_no: int | None
    chapter_no: int | None
    scene_no: int | None
    beat_no: int | None
    entity_ids: list[int]
    entity_names: list[str]

    @property
    def chroma_id(self) -> str:
        return f"chunk:{self.chunk_id}"

    def metadata(self) -> dict[str, int | float | str | bool]:
        metadata: dict[str, int | float | str | bool] = {
            "chunk_id": self.chunk_id,
            "file_id": self.file_id,
            "file_path": self.file_path,
            "source_type": self.source_type or "",
            "text_hash": self.text_hash,
            "entity_ids": json.dumps(self.entity_ids, ensure_ascii=False),
            "entity_names": json.dumps(self.entity_names, ensure_ascii=False),
        }
        optional_values: dict[str, int | str | None] = {
            "heading": self.heading,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "planning_asset_id": self.planning_asset_id,
            "asset_type": self.asset_type,
            "project_name": self.project_name,
            "volume_no": self.volume_no,
            "chapter_no": self.chapter_no,
            "scene_no": self.scene_no,
            "beat_no": self.beat_no,
        }
        for key, value in optional_values.items():
            if value is not None:
                metadata[key] = value
        return metadata


class ChromaVectorIndex:
    def __init__(
        self,
        *,
        db_path: Path,
        chroma_path: Path,
        collection_name: str,
        embedding_provider: EmbeddingProvider | None,
        embedding_model: str,
        batch_size: int = 64,
    ):
        self.db_path = db_path
        self.chroma_path = chroma_path
        self.collection_name = collection_name
        self.embedding_provider = embedding_provider
        self.embedding_model = embedding_model
        self.batch_size = max(1, batch_size)

    async def sync_files(self, files: list[SyncFilePayload]) -> VectorSyncResult:
        if not files:
            return VectorSyncResult()
        warnings: list[str] = []
        deleted = 0
        indexed = 0
        skipped = 0
        collection = self._collection()

        for file_payload in files:
            deleted += self._delete_file_records(collection, file_payload.path)
            if file_payload.event == "delete":
                continue
            records = self._records_for_file(file_payload.path)
            if not records:
                skipped += 1
                continue
            try:
                if self.embedding_provider is None:
                    skipped += len(records)
                    warnings.append(f"Vector indexing skipped for {file_payload.path}: embedding provider is not configured.")
                    continue
                indexed += await self._upsert_records(collection, records)
            except Exception as exc:
                skipped += len(records)
                warnings.append(f"Vector indexing failed for {file_payload.path}: {exc}")
        return VectorSyncResult(
            chunks_indexed=indexed,
            chunks_deleted=deleted,
            chunks_skipped=skipped,
            warnings=warnings,
        )

    async def search(self, request: VectorSearchRequest) -> VectorSearchResponse:
        collection = self._collection()
        if self.embedding_provider is None:
            raise RuntimeError("embedding provider is not configured.")
        query_embedding = (await self.embedding_provider.embed_texts([request.query], model=self.embedding_model))[0]
        where = build_chroma_where(request)
        n_results = request.limit * 4 if request.entity_ids or request.file_path_prefix else request.limit
        raw = collection.query(
            query_embeddings=[query_embedding],
            n_results=max(request.limit, n_results),
            where=where,
            include=["documents", "metadatas", "distances"],
        )

        ids = raw.get("ids", [[]])[0] or []
        documents = raw.get("documents", [[]])[0] or []
        metadatas = raw.get("metadatas", [[]])[0] or []
        distances = raw.get("distances", [[]])[0] or []

        chunk_ids: list[int] = []
        candidates: list[tuple[str, str, dict[str, Any], float]] = []
        for chroma_id, document, metadata, distance in zip(ids, documents, metadatas, distances):
            normalized_metadata = normalize_metadata(metadata or {})
            if request.file_path_prefix and not str(normalized_metadata.get("file_path", "")).startswith(
                request.file_path_prefix
            ):
                continue
            if request.entity_ids and not set(request.entity_ids).issubset(set(normalized_metadata.get("entity_ids", []))):
                continue
            chunk_id = int(normalized_metadata.get("chunk_id") or chroma_id.removeprefix("chunk:"))
            chunk_ids.append(chunk_id)
            candidates.append((chroma_id, document, normalized_metadata, float(distance)))
            if len(candidates) >= request.limit:
                break

        hydrated = self._records_by_chunk_id(chunk_ids)
        results: list[VectorSearchResult] = []
        for chroma_id, document, metadata, distance in candidates:
            chunk_id = int(metadata.get("chunk_id") or chroma_id.removeprefix("chunk:"))
            record = hydrated.get(chunk_id)
            results.append(
                VectorSearchResult(
                    chunk_id=chunk_id,
                    file_id=int(metadata.get("file_id") or (record.file_id if record else 0)),
                    file_path=str(metadata.get("file_path") or (record.file_path if record else "")),
                    heading=(record.heading if record else metadata.get("heading")) or None,
                    start_line=record.start_line if record else metadata.get("start_line"),
                    end_line=record.end_line if record else metadata.get("end_line"),
                    source_type=(record.source_type if record else metadata.get("source_type")) or None,
                    text=record.text if record else document,
                    distance=distance,
                    score=1.0 / (1.0 + max(distance, 0.0)),
                    metadata=metadata,
                    matched_entities=record.entity_names if record else metadata.get("entity_names", []),
                )
            )
        warnings = [] if results else ["No vector results matched the query."]
        return VectorSearchResponse(
            status="success" if results else "partial_success",
            results=results,
            warnings=warnings,
            trace_id=request.request_id,
        )

    def _collection(self):
        try:
            import chromadb
        except ImportError as exc:
            raise RuntimeError("chromadb is not installed. Run `uv sync` in server/.") from exc

        self.chroma_path.mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(path=str(self.chroma_path))
        return client.get_or_create_collection(name=self.collection_name, metadata={"source": "novel_forge"})

    async def _upsert_records(self, collection, records: list[ChunkVectorRecord]) -> int:
        if self.embedding_provider is None:
            raise RuntimeError("embedding provider is not configured.")
        indexed = 0
        for start in range(0, len(records), self.batch_size):
            batch = records[start : start + self.batch_size]
            embeddings = await self.embedding_provider.embed_texts([record.text for record in batch], model=self.embedding_model)
            collection.upsert(
                ids=[record.chroma_id for record in batch],
                embeddings=embeddings,
                documents=[record.text for record in batch],
                metadatas=[record.metadata() for record in batch],
            )
            indexed += len(batch)
        return indexed

    def _delete_file_records(self, collection, file_path: str) -> int:
        existing = collection.get(where={"file_path": file_path})
        ids = existing.get("ids", []) or []
        if ids:
            collection.delete(ids=ids)
        return len(ids)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _records_for_file(self, file_path: str) -> list[ChunkVectorRecord]:
        with self._connect() as conn:
            rows = conn.execute(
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
                    c.text_hash,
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
                WHERE f.path = ? AND f.is_deleted = 0
                ORDER BY c.id
                """,
                (file_path,),
            ).fetchall()
            return [self._record_from_row(conn, row) for row in rows]

    def _records_by_chunk_id(self, chunk_ids: list[int]) -> dict[int, ChunkVectorRecord]:
        if not chunk_ids:
            return {}
        placeholders = ",".join("?" for _ in chunk_ids)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    c.id AS chunk_id,
                    c.file_id,
                    f.path AS file_path,
                    c.heading,
                    c.start_line,
                    c.end_line,
                    c.source_type,
                    c.text,
                    c.text_hash,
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
                WHERE c.id IN ({placeholders}) AND f.is_deleted = 0
                """,
                chunk_ids,
            ).fetchall()
            return {int(row["chunk_id"]): self._record_from_row(conn, row) for row in rows}

    def _record_from_row(self, conn: sqlite3.Connection, row: sqlite3.Row) -> ChunkVectorRecord:
        entity_rows = conn.execute(
            """
            SELECT DISTINCT e.id AS entity_id, e.canonical_name, m.surface_text
            FROM mentions m
            LEFT JOIN entities e ON e.id = m.entity_id
            WHERE m.chunk_id = ?
            ORDER BY e.id, e.canonical_name, m.surface_text
            """,
            (row["chunk_id"],),
        ).fetchall()
        entity_ids: list[int] = []
        entity_names: list[str] = []
        seen_names: set[str] = set()
        for entity_row in entity_rows:
            if entity_row["entity_id"] is not None:
                entity_ids.append(int(entity_row["entity_id"]))
            for value in (entity_row["canonical_name"], entity_row["surface_text"]):
                if value and value not in seen_names:
                    seen_names.add(value)
                    entity_names.append(value)

        return ChunkVectorRecord(
            chunk_id=int(row["chunk_id"]),
            file_id=int(row["file_id"]),
            file_path=row["file_path"],
            heading=row["heading"],
            start_line=row["start_line"],
            end_line=row["end_line"],
            source_type=row["source_type"],
            text=row["text"],
            text_hash=row["text_hash"],
            planning_asset_id=row["planning_asset_id"],
            asset_type=row["asset_type"],
            project_name=row["project_name"],
            volume_no=row["volume_no"],
            chapter_no=row["chapter_no"],
            scene_no=row["scene_no"],
            beat_no=row["beat_no"],
            entity_ids=sorted(set(entity_ids)),
            entity_names=entity_names,
        )


def build_chroma_where(request: VectorSearchRequest) -> dict | None:
    clauses: list[dict] = []
    scalar_filters: dict[str, object] = {
        "project_name": request.project_name,
        "volume_no": request.volume_no,
        "chapter_no": request.chapter_no,
        "scene_no": request.scene_no,
        "beat_no": request.beat_no,
        "planning_asset_id": request.planning_asset_id,
        "asset_type": request.asset_type,
    }
    for key, value in scalar_filters.items():
        if value is not None:
            clauses.append({key: value})
    if request.source_types:
        clauses.append({"source_type": {"$in": request.source_types}})
    if not clauses:
        return None
    if len(clauses) == 1:
        return clauses[0]
    return {"$and": clauses}


def normalize_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(metadata)
    for key in ("entity_ids", "entity_names"):
        value = normalized.get(key)
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                parsed = []
            normalized[key] = parsed if isinstance(parsed, list) else []
        elif value is None:
            normalized[key] = []
    return normalized
