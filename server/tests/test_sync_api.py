import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from novel_forge_server.config import Settings, get_settings
from novel_forge_server.main import app
from novel_forge_server.vector_index import ChromaVectorIndex


class FakeEmbeddingProvider:
    terms = ["火焰", "旧伤", "能照出", "钥匙", "新钥匙", "旧钥匙", "沈照", "钟楼"]

    async def embed_texts(self, texts: list[str], *, model: str) -> list[list[float]]:
        return [[float(text.count(term)) for term in self.terms] for text in texts]


def test_sync_plan_and_apply_endpoints(tmp_path):
    db_path = tmp_path / "index.sqlite"
    trace_dir = tmp_path / "traces"

    def override_settings() -> Settings:
        return Settings(
            openai_api_key=None,
            trace_dir=trace_dir,
            index_db_path=db_path,
            api_key=None,
        )

    app.dependency_overrides[get_settings] = override_settings
    try:
        client = TestClient(app)
        payload = {
            "request_id": "api-sync-1",
            "vault_id": "test-vault",
            "files": [
                {
                    "path": "小说设定/世界观.md",
                    "content": "---\nnf_type: \"world\"\nproject: \"长夜\"\nstatus: \"draft\"\n---\n\n# 世界观\n\n[[主角]] 看见秘火。",
                    "content_hash": "hash-world",
                    "mtime": 1,
                    "event": "upsert",
                }
            ],
        }

        plan_response = client.post("/sync/plan", json=payload)
        assert plan_response.status_code == 200
        assert plan_response.json()["files_to_upsert"] == 1
        assert plan_response.json()["estimated_planning_assets"] == 1
        assert not db_path.exists()

        apply_response = client.post("/sync/apply", json=payload)
        assert apply_response.status_code == 200
        assert apply_response.json()["files_upserted"] == 1
        assert apply_response.json()["fts_chunks_indexed"] == 1
        assert apply_response.json()["planning_assets_indexed"] == 1

        with sqlite3.connect(db_path) as conn:
            entity_count = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
            fts_count = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
            asset_count = conn.execute("SELECT COUNT(*) FROM planning_assets").fetchone()[0]
        assert entity_count == 1
        assert fts_count == 1
        assert asset_count == 1
    finally:
        app.dependency_overrides.clear()


def test_retrieve_planning_context_endpoint(tmp_path):
    db_path = tmp_path / "index.sqlite"
    trace_dir = tmp_path / "traces"

    def override_settings() -> Settings:
        return Settings(
            openai_api_key=None,
            trace_dir=trace_dir,
            index_db_path=db_path,
            api_key=None,
        )

    app.dependency_overrides[get_settings] = override_settings
    try:
        client = TestClient(app)
        sync_payload = {
            "request_id": "api-context-setup",
            "files": [
                {
                    "path": "小说设定/02_大纲/卷纲/第01卷.md",
                    "content": "---\nnf_type: \"volume_outline\"\nproject: \"长夜\"\nvolume: \"第01卷\"\n---\n\n# 第01卷\n",
                    "content_hash": "hash-volume",
                },
                {
                    "path": "小说设定/04_章节规划/第01卷/第001章.md",
                    "content": "---\nnf_type: \"chapter_goal\"\nproject: \"长夜\"\nvolume: \"第01卷\"\nchapter: \"001\"\n---\n\n# 第001章\n",
                    "content_hash": "hash-chapter",
                },
            ],
        }
        assert client.post("/sync/apply", json=sync_payload).status_code == 200

        context_response = client.post(
            "/retrieve/planning-context",
            json={
                "request_id": "api-context-1",
                "current_file": "小说设定/04_章节规划/第01卷/第001章.md",
            },
        )

        assert context_response.status_code == 200
        payload = context_response.json()
        assert payload["status"] == "success"
        assert [asset["title"] for asset in payload["assets"]] == ["第001章", "第01卷"]
        assert payload["edges"][0]["relation_type"] == "derives_from"
    finally:
        app.dependency_overrides.clear()


def test_search_fts_endpoint_returns_bm25_results_and_trace(tmp_path):
    db_path = tmp_path / "index.sqlite"
    trace_dir = tmp_path / "traces"

    def override_settings() -> Settings:
        return Settings(
            openai_api_key=None,
            trace_dir=trace_dir,
            index_db_path=db_path,
            api_key=None,
        )

    app.dependency_overrides[get_settings] = override_settings
    try:
        client = TestClient(app)
        sync_payload = {
            "request_id": "api-fts-setup",
            "files": [
                {
                    "path": "小说设定/05_正文/第01卷/第001章.md",
                    "content": "---\nnf_type: \"draft_chunk\"\nproject: \"长夜\"\nvolume: \"第01卷\"\nchapter: \"001\"\n---\n\n# 第001章\n\n[[沈照]] 把玄铁令按进机关，秘火照亮墙面。",
                    "content_hash": "hash-draft-fts",
                }
            ],
        }
        assert client.post("/sync/apply", json=sync_payload).status_code == 200

        search_response = client.post(
            "/search_fts",
            json={"request_id": "api-fts-1", "query": "玄铁令", "limit": 5},
        )

        assert search_response.status_code == 200
        payload = search_response.json()
        assert payload["status"] == "success"
        assert payload["results"][0]["file_path"] == "小说设定/05_正文/第01卷/第001章.md"
        assert payload["results"][0]["score"] > 0
        assert "沈照" in payload["results"][0]["matched_entities"]
        assert (trace_dir / "api-fts-1.json").exists()
    finally:
        app.dependency_overrides.clear()


def test_search_vector_endpoint_returns_results_and_trace(tmp_path, monkeypatch):
    db_path = tmp_path / "index.sqlite"
    trace_dir = tmp_path / "traces"
    chroma_path = tmp_path / "chroma"

    def override_settings() -> Settings:
        return Settings(
            openai_api_key=None,
            embedding_api_key="fake-embedding-key",
            trace_dir=trace_dir,
            index_db_path=db_path,
            chroma_path=chroma_path,
            chroma_collection="api_vector_test",
            embedding_model="fake-embedding",
            api_key=None,
        )

    def fake_vector_index(settings: Settings) -> ChromaVectorIndex:
        return ChromaVectorIndex(
            db_path=settings.index_db_path,
            chroma_path=settings.chroma_path,
            collection_name=settings.chroma_collection,
            embedding_provider=FakeEmbeddingProvider(),
            embedding_model=settings.embedding_model,
        )

    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "build_vector_index", fake_vector_index)
    app.dependency_overrides[get_settings] = override_settings
    try:
        client = TestClient(app)
        sync_payload = {
            "request_id": "api-vector-setup",
            "files": [
                {
                    "path": "小说设定/01_世界观/秘火.md",
                    "content": "---\nnf_type: \"world\"\nproject: \"长夜\"\n---\n\n# 秘火\n\n秘火是一种能照出旧伤的苍白火焰。",
                    "content_hash": "hash-vector-world",
                },
                {
                    "path": "小说设定/05_正文/第01卷/第001章.md",
                    "content": "---\nnf_type: \"draft_chunk\"\nproject: \"长夜\"\nvolume: \"第01卷\"\nchapter: \"001\"\n---\n\n# 第001章\n\n[[沈照]] 握住玄铁令。",
                    "content_hash": "hash-vector-draft",
                },
            ],
        }
        sync_response = client.post("/sync/apply", json=sync_payload)
        assert sync_response.status_code == 200
        assert sync_response.json()["vector_chunks_indexed"] == 2

        search_response = client.post(
            "/search_vector",
            json={"request_id": "api-vector-1", "query": "能照出旧伤的火焰", "limit": 2},
        )

        assert search_response.status_code == 200
        payload = search_response.json()
        assert payload["status"] == "success"
        assert payload["results"][0]["file_path"] == "小说设定/01_世界观/秘火.md"
        assert payload["results"][0]["score"] > 0
        assert (trace_dir / "api-vector-1.json").exists()
    finally:
        app.dependency_overrides.clear()
