import asyncio
import sqlite3

from novel_forge_server.index_store import SQLiteIndexStore
from novel_forge_server.schemas import SyncFilePayload, SyncRequest, VectorSearchRequest
from novel_forge_server.vector_index import ChromaVectorIndex


class FakeEmbeddingProvider:
    terms = ["火焰", "旧伤", "能照出", "钥匙", "新钥匙", "旧钥匙", "沈照", "钟楼"]

    async def embed_texts(self, texts: list[str], *, model: str) -> list[list[float]]:
        return [self.embed(text) for text in texts]

    def embed(self, text: str) -> list[float]:
        values = [float(text.count(term)) for term in self.terms]
        if not any(values):
            values[0] = 0.01
        return values


def make_store_and_vector(tmp_path):
    db_path = tmp_path / "index.sqlite"
    store = SQLiteIndexStore(db_path)
    vector = ChromaVectorIndex(
        db_path=db_path,
        chroma_path=tmp_path / "chroma",
        collection_name="novel_forge_test_chunks",
        embedding_provider=FakeEmbeddingProvider(),
        embedding_model="fake-embedding",
        batch_size=2,
    )
    return store, vector


def test_vector_sync_and_semantic_search(tmp_path):
    store, vector = make_store_and_vector(tmp_path)
    request = SyncRequest(
        request_id="vector-sync-1",
        files=[
            SyncFilePayload(
                path="01_世界观/秘火与玄铁令.md",
                content='---\nnf_type: "world"\nproject: "长夜"\n---\n\n# 秘火与玄铁令\n\n秘火是一种能照出旧伤的苍白火焰。\n\n玄铁令遇到秘火会低鸣。\n',
                content_hash="hash-world-vector",
            ),
            SyncFilePayload(
                path="05_正文/第01卷/第001章.md",
                content='---\nnf_type: "draft_chunk"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n\n[[沈照]] 在钟楼下握住玄铁令。\n',
                content_hash="hash-draft-vector",
            ),
        ],
    )
    store.apply(request)

    sync_result = asyncio.run(vector.sync_files(request.files))
    assert sync_result.chunks_indexed == 2
    assert vector._collection().count() == 2

    response = asyncio.run(
        vector.search(VectorSearchRequest(request_id="vector-search-1", query="能照出旧伤的火焰", limit=1))
    )

    assert response.status == "success"
    assert response.results[0].file_path == "01_世界观/秘火与玄铁令.md"
    assert response.results[0].score > 0


def test_vector_update_delete_and_metadata_filters(tmp_path):
    store, vector = make_store_and_vector(tmp_path)
    first = SyncRequest(
        request_id="vector-update-1",
        files=[
            SyncFilePayload(
                path="05_正文/第01卷/第001章.md",
                content='---\nnf_type: "draft_chunk"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n\n[[沈照]] 找到旧钥匙。\n',
                content_hash="hash-old-key",
            )
        ],
    )
    updated = SyncRequest(
        request_id="vector-update-2",
        files=[
            SyncFilePayload(
                path="05_正文/第01卷/第001章.md",
                content='---\nnf_type: "draft_chunk"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n\n[[沈照]] 找到新钥匙，秘火在钥匙齿间亮起。\n',
                content_hash="hash-new-key",
            )
        ],
    )
    store.apply(first)
    asyncio.run(vector.sync_files(first.files))
    store.apply(updated)
    update_result = asyncio.run(vector.sync_files(updated.files))

    assert update_result.chunks_deleted == 1
    assert update_result.chunks_indexed == 1
    assert vector._collection().count() == 1

    with sqlite3.connect(tmp_path / "index.sqlite") as conn:
        entity_id = conn.execute("SELECT id FROM entities WHERE canonical_name = '沈照'").fetchone()[0]

    filtered = asyncio.run(
        vector.search(
            VectorSearchRequest(
                request_id="vector-filtered",
                query="钥匙和火焰",
                limit=5,
                chapter_no=1,
                asset_type="draft_chunk",
                source_types=["outline"],
                entity_ids=[entity_id],
            )
        )
    )
    assert filtered.status == "success"
    assert len(filtered.results) == 1
    assert "新钥匙" in filtered.results[0].text
    assert "沈照" in filtered.results[0].matched_entities

    delete = SyncRequest(
        request_id="vector-delete",
        files=[
            SyncFilePayload(
                path="05_正文/第01卷/第001章.md",
                content_hash="hash-delete-vector",
                event="delete",
            )
        ],
    )
    store.apply(delete)
    delete_result = asyncio.run(vector.sync_files(delete.files))
    assert delete_result.chunks_deleted == 1
    assert vector._collection().count() == 0


def test_vector_sync_skips_without_embedding_provider(tmp_path):
    db_path = tmp_path / "index.sqlite"
    store = SQLiteIndexStore(db_path)
    request = SyncRequest(
        request_id="vector-skip-provider",
        files=[
            SyncFilePayload(
                path="01_世界观/秘火.md",
                content="# 秘火\n\n秘火是一种苍白火焰。\n",
                content_hash="hash-skip-provider",
            )
        ],
    )
    store.apply(request)
    vector = ChromaVectorIndex(
        db_path=db_path,
        chroma_path=tmp_path / "chroma",
        collection_name="novel_forge_test_chunks",
        embedding_provider=None,
        embedding_model="fake-embedding",
    )

    result = asyncio.run(vector.sync_files(request.files))

    assert result.chunks_indexed == 0
    assert result.chunks_skipped == 1
    assert result.warning_list
