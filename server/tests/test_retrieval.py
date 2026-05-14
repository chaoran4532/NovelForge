import asyncio
import hashlib
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novel_forge_server.config import Settings, get_settings
from novel_forge_server.index_store import SQLiteIndexStore
from novel_forge_server.main import app
from novel_forge_server.retrieval import HybridRetriever
from novel_forge_server.schemas import RetrieveContextRequest, SyncFilePayload, SyncRequest
from novel_forge_server.providers.base import ProviderResult
from novel_forge_server.vector_index import ChromaVectorIndex


class FakeEmbeddingProvider:
    terms = ["秘火", "玄铁令", "旧伤", "沈照", "第001章", "顾砚", "星砂罗盘", "暗河"]

    async def embed_texts(self, texts: list[str], *, model: str) -> list[list[float]]:
        return [[float(text.count(term)) for term in self.terms] for text in texts]


def make_sync_request() -> SyncRequest:
    return SyncRequest(
        request_id="retrieval-sync",
        vault_id="test",
        files=[
            SyncFilePayload(
                path="02_大纲/系列大纲.md",
                content='---\nnf_type: "series_outline"\nproject: "长夜"\n---\n\n# 系列大纲\n\n黑塔旧案牵出秘火与玄铁令。\n',
                content_hash="hash-series",
            ),
            SyncFilePayload(
                path="02_大纲/第01卷.md",
                content='---\nnf_type: "volume_outline"\nproject: "长夜"\nvolume: "第01卷"\n---\n\n# 第01卷\n\n沈照追查黑塔旧案。\n',
                content_hash="hash-volume",
            ),
            SyncFilePayload(
                path="04_章节规划/第01卷/第001章.md",
                content='---\nnf_type: "chapter_goal"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n\n目标：让 [[沈照]] 得到玄铁令，并意识到秘火能照出旧伤。\n',
                content_hash="hash-chapter-1",
            ),
            SyncFilePayload(
                path="01_世界观/秘火与玄铁令.md",
                content='---\nnf_type: "world"\nproject: "长夜"\n---\n\n# 秘火与玄铁令\n\n秘火能够照出被誓约遮蔽的旧伤。玄铁令遇到秘火会低鸣。\n',
                content_hash="hash-world",
            ),
            SyncFilePayload(
                path="03_人物/沈照.md",
                content='---\nnf_type: "character"\nproject: "长夜"\n---\n\n# 沈照\n\n沈照曾是黑塔巡夜人。\n',
                content_hash="hash-character",
            ),
            SyncFilePayload(
                path="05_正文/第01卷/第001章.md",
                content='---\nnf_type: "draft_chunk"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n\n沈照握住玄铁令，秘火从裂纹里亮起，把墙上旧伤照出。\n',
                content_hash="hash-draft-1",
            ),
        ],
    )


def make_store(tmp_path):
    db_path = tmp_path / "index.sqlite"
    store = SQLiteIndexStore(db_path)
    request = make_sync_request()
    store.apply(request)
    return store, request


def test_retrieve_context_uses_fts_and_planning_without_vector(tmp_path):
    store, _ = make_store(tmp_path)
    response = asyncio.run(
        HybridRetriever(store).retrieve(
            RetrieveContextRequest(
                request_id="retrieval-fts-planning",
                query="沈照拿到玄铁令后秘火照出旧伤",
                current_file="05_正文/第01卷/第001章.md",
                project_name="长夜",
                volume_no=1,
                chapter_no=1,
                max_context_chars=2500,
            )
        )
    )

    assert response.status == "success"
    assert "Planning Assets" in response.packed_context
    assert "第001章" in response.packed_context
    assert "玄铁令" in response.packed_context
    assert len(response.packed_context) <= 2500
    assert any("planning" in hit.sources for hit in response.hits)
    assert any("fts" in hit.sources for hit in response.hits)
    assert any("Vector retrieval skipped" in warning for warning in response.warnings)


def test_retrieve_context_merges_vector_fts_and_rerank_reasons(tmp_path):
    store, sync_request = make_store(tmp_path)
    vector = ChromaVectorIndex(
        db_path=store.db_path,
        chroma_path=tmp_path / "chroma",
        collection_name="retrieval_test",
        embedding_provider=FakeEmbeddingProvider(),
        embedding_model="fake",
    )
    asyncio.run(vector.sync_files(sync_request.files))

    response = asyncio.run(
        HybridRetriever(store, vector).retrieve(
            RetrieveContextRequest(
                request_id="retrieval-hybrid",
                query="沈照拿到玄铁令后秘火照出旧伤",
                current_file="05_正文/第01卷/第001章.md",
                project_name="长夜",
                volume_no=1,
                chapter_no=1,
            )
        )
    )

    assert response.status == "success"
    assert any("vector" in hit.sources for hit in response.hits)
    assert len({hit.chunk_id for hit in response.hits if hit.chunk_id is not None}) == len(
        [hit for hit in response.hits if hit.chunk_id is not None]
    )
    all_reasons = " ".join(reason for hit in response.hits for reason in hit.reasons)
    assert "entity match" in all_reasons
    assert "chapter distance" in all_reasons
    assert "planning asset" in all_reasons


def test_retrieve_context_endpoint_with_obsidian_test_samples(tmp_path, monkeypatch):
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
            chroma_collection="obsidian_retrieval_test",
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
            json={"request_id": "obsidian-test-retrieval-sync", "vault_id": "Obsidian_test", "files": files},
        )
        assert sync_response.status_code == 200

        response = client.post(
            "/retrieve/context",
            json={
                "request_id": "obsidian-test-retrieval",
                "query": "沈照拿到玄铁令后秘火照出旧伤，下一章该遵守哪些设定",
                "current_file": "05_正文/第01卷/第001章.md",
                "project_name": "长夜",
                "volume_no": 1,
                "chapter_no": 1,
                "max_context_chars": 5000,
            },
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "success"
        assert "秘火与玄铁令" in payload["packed_context"]
        assert "沈照" in payload["packed_context"]
        assert "第001章" in payload["packed_context"]
        assert any("vector" in hit["sources"] for hit in payload["hits"])
    finally:
        app.dependency_overrides.clear()


def test_agent_chat_trace_includes_retrieval_context_and_prompt(tmp_path, monkeypatch):
    db_path = tmp_path / "index.sqlite"
    trace_dir = tmp_path / "traces"

    def override_settings() -> Settings:
        return Settings(
            openai_api_key="fake-generation-key",
            trace_dir=trace_dir,
            index_db_path=db_path,
            vector_index_enabled=False,
            api_key=None,
        )

    class FakeOpenAIProvider:
        def __init__(self, *, api_key: str | None, base_url: str | None = None):
            self.api_key = api_key
            self.base_url = base_url
            self.calls = 0

        async def generate(self, messages, *, model, max_output_tokens, temperature=None):
            self.calls += 1
            if self.calls == 1:
                return ProviderResult(
                    text=json.dumps(
                        {
                            "target_workflow": "general_agent_chat",
                            "planning_mode": None,
                            "user_prompt": "沈照看到秘火后下一段怎么写？",
                            "summary": "我识别为普通 Agent Chat 请求，将结合上下文生成回复。",
                            "confidence": 0.92,
                            "warnings": [],
                        },
                        ensure_ascii=False,
                    ),
                    model=model,
                    token_usage={"total_tokens": 5},
                )
            assert "RAG 检索上下文" in messages[1]["content"]
            assert "秘火" in messages[1]["content"]
            return ProviderResult(
                text='{"assistant_message":"已参考检索上下文。","actions":[],"warnings":[]}',
                model=model,
                token_usage={"total_tokens": 10},
            )

    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeOpenAIProvider)
    app.dependency_overrides[get_settings] = override_settings
    try:
        client = TestClient(app)
        sync_payload = {
            "request_id": "agent-rag-sync",
            "files": [
                {
                    "path": "05_正文/第01卷/第001章.md",
                    "content": "---\nnf_type: \"draft_chunk\"\nproject: \"长夜\"\nvolume: \"第01卷\"\nchapter: \"001\"\n---\n\n# 第001章\n\n沈照握住玄铁令，秘火照出旧伤。",
                    "content_hash": "hash-agent-rag",
                }
            ],
        }
        assert client.post("/sync/apply", json=sync_payload).status_code == 200

        response = client.post(
            "/agent/chat",
            json={
                "request_id": "agent-rag-chat",
                "messages": [{"role": "user", "content": "沈照看到秘火后下一段怎么写？"}],
                "current_file": "05_正文/第01卷/第001章.md",
                "nearby_text": "沈照握住玄铁令，秘火照出旧伤。",
            },
        )

        assert response.status_code == 200
        payload = response.json()
        assert "已参考检索上下文。" in payload["assistant_message"]
        assert payload["retrieval_context"]["packed_context"]
        trace = (trace_dir / "agent-rag-chat.json").read_text(encoding="utf-8")
        assert "AgentOrchestratorGraph" in trace
        assert "retrieval_context" in trace
        assert "RAG 检索上下文" in trace
    finally:
        app.dependency_overrides.clear()


@pytest.mark.skipif(
    os.environ.get("NOVEL_FORGE_RUN_REAL_EMBEDDING_TEST") != "1",
    reason="Set NOVEL_FORGE_RUN_REAL_EMBEDDING_TEST=1 and embedding API credentials to run.",
)
def test_obsidian_test_real_embedding_smoke(tmp_path):
    repo_root = Path(__file__).resolve().parents[2]
    sample_root = repo_root / "Obsidian_test"
    markdown_files = sorted(sample_root.rglob("*.md"))
    assert markdown_files

    settings = Settings(
        index_db_path=tmp_path / "index.sqlite",
        trace_dir=tmp_path / "traces",
        chroma_path=tmp_path / "chroma",
        chroma_collection="obsidian_real_embedding_smoke",
        embedding_api_key=os.environ.get("NOVEL_FORGE_EMBEDDING_API_KEY"),
        embedding_base_url=os.environ.get("NOVEL_FORGE_EMBEDDING_BASE_URL") or None,
        openai_api_key=os.environ.get("NOVEL_FORGE_OPENAI_API_KEY"),
        openai_base_url=os.environ.get("NOVEL_FORGE_OPENAI_BASE_URL") or None,
    )
    assert settings.embedding_api_key or settings.openai_api_key

    store = SQLiteIndexStore(settings.index_db_path)
    files = []
    for file_path in markdown_files:
        content = file_path.read_text(encoding="utf-8")
        files.append(
            SyncFilePayload(
                path=file_path.relative_to(sample_root).as_posix(),
                content=content,
                content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            )
        )
    request = SyncRequest(request_id="real-embedding-sync", vault_id="Obsidian_test", files=files)
    store.apply(request)

    from novel_forge_server.main import build_vector_index

    vector = build_vector_index(settings)
    asyncio.run(vector.sync_files(files))
    response = asyncio.run(
        HybridRetriever(store, vector).retrieve(
            RetrieveContextRequest(
                request_id="real-embedding-retrieval",
                query="沈照拿到玄铁令后秘火照出旧伤，下一章该遵守哪些设定",
                current_file="05_正文/第01卷/第001章.md",
                project_name="长夜",
                volume_no=1,
                chapter_no=1,
            )
        )
    )

    assert response.status == "success"
    assert "秘火与玄铁令" in response.packed_context
    assert "沈照" in response.packed_context
    assert "第001章" in response.packed_context
