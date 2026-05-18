import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from novel_forge_server.config import Settings, get_settings
from novel_forge_server.main import app
from novel_forge_server.vector_index import ChromaVectorIndex


class FakeEmbeddingProvider:
    terms = ["火焰", "旧伤", "能照出", "钥匙", "新钥匙", "旧钥匙", "沈照", "钟楼"]

    async def embed_texts(self, texts: list[str], *, model: str) -> list[list[float]]:
        return [[float(text.count(term)) for term in self.terms] for text in texts]


def test_obsidian_test_samples_support_vector_search(tmp_path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[2]
    sample_root = repo_root / "Obsidian_test"
    markdown_files = sorted(sample_root.rglob("*.md"))
    assert markdown_files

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
            chroma_collection="obsidian_vector_test",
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
    files = []
    for file_path in markdown_files:
        content = file_path.read_text(encoding="utf-8")
        files.append(
            {
                "path": file_path.relative_to(sample_root).as_posix(),
                "content": content,
                "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "event": "upsert",
            }
        )

    app.dependency_overrides[get_settings] = override_settings
    try:
        client = TestClient(app)
        sync_response = client.post(
            "/sync/apply",
            json={"request_id": "obsidian-test-vector-sync", "vault_id": "Obsidian_test", "files": files},
        )
        assert sync_response.status_code == 200
        assert sync_response.json()["vector_chunks_indexed"] >= len(files)

        response = client.post(
            "/search_vector",
            json={"request_id": "obsidian-test-vector-1", "query": "能照出旧伤的火焰", "limit": 3},
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "success"
        assert payload["results"][0]["file_path"] == "01_世界观/秘火与玄铁令.md"
    finally:
        app.dependency_overrides.clear()
