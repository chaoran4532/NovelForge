import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient

from novel_forge_server.config import Settings, get_settings
from novel_forge_server.main import app
from novel_forge_server.providers.base import ProviderResult
from novel_forge_server.vector_index import ChromaVectorIndex


CURRENT_FILE = "05_正文/第01卷/第001章.md"


class FakeOpenAIProvider:
    calls: list[list[dict[str, str]]] = []
    reviewer_text = '{"status":"pass","summary":"规划检查通过。","warnings":[],"evidence_refs":["04_章节规划/第01卷/第001章.md"]}'
    writer_text = "沈照屏住呼吸，玄铁令在掌心低鸣，秘火映出墙缝里更深的一道旧痕。"

    def __init__(self, *, api_key: str | None, base_url: str | None = None):
        self.api_key = api_key
        self.base_url = base_url

    async def generate(self, messages, *, model, max_output_tokens, temperature=None):
        self.__class__.calls.append(messages)
        if len(self.__class__.calls) == 1:
            return ProviderResult(
                text=self.__class__.writer_text,
                model=model,
                token_usage={"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            )
        return ProviderResult(
            text=self.__class__.reviewer_text,
            model=model,
            token_usage={"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
        )


class FakeEmbeddingProvider:
    terms = ["秘火", "玄铁令", "旧伤", "沈照", "顾砚", "暗河", "星砂罗盘", "第001章"]

    async def embed_texts(self, texts: list[str], *, model: str) -> list[list[float]]:
        return [[float(text.count(term)) for term in self.terms] for text in texts]


def reset_fake_provider(writer_text: str | None = None, reviewer_text: str | None = None) -> None:
    FakeOpenAIProvider.calls = []
    FakeOpenAIProvider.writer_text = writer_text or "沈照屏住呼吸，玄铁令在掌心低鸣，秘火映出墙缝里更深的一道旧痕。"
    FakeOpenAIProvider.reviewer_text = (
        reviewer_text
        or '{"status":"pass","summary":"规划检查通过。","warnings":[],"evidence_refs":["04_章节规划/第01卷/第001章.md"]}'
    )


def override_settings(tmp_path):
    def _override() -> Settings:
        return Settings(
            openai_api_key="fake-generation-key",
            trace_dir=tmp_path / "traces",
            index_db_path=tmp_path / "index.sqlite",
            vector_index_enabled=False,
            api_key=None,
        )

    return _override


def generation_request(request_id: str = "continue-graph-1") -> dict:
    return {
        "request_id": request_id,
        "current_file": CURRENT_FILE,
        "cursor_position": {"line": 8, "ch": 0},
        "selection": "",
        "nearby_text": "沈照握住玄铁令，秘火从裂纹里亮起，把墙上旧伤照出。",
        "user_prompt": "让沈照发现旧伤背后的暗门。",
        "mode": "continue",
        "base_content_hash": "hash-draft",
        "max_output_tokens": 600,
    }


def sync_full_planning(client: TestClient) -> None:
    response = client.post(
        "/sync/apply",
        json={
            "request_id": "continue-graph-sync",
            "files": [
                {
                    "path": "02_大纲/第01卷.md",
                    "content": '---\nnf_type: "volume_outline"\nproject: "长夜"\nvolume: "第01卷"\n---\n\n# 第01卷\n\n沈照追查黑塔旧案。\n',
                    "content_hash": "hash-volume",
                },
                {
                    "path": "04_章节规划/第01卷/第001章.md",
                    "content": '---\nnf_type: "chapter_goal"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n\n目标：让 [[沈照]] 得到玄铁令，并意识到秘火能照出旧伤。\n',
                    "content_hash": "hash-chapter",
                },
                {
                    "path": "04_章节规划/第01卷/第001章-场景01.md",
                    "content": '---\nnf_type: "scene_beat"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\nscene: "001"\nbeat: "001"\n---\n\n# 场景01\n\nBeat：玄铁令低鸣，暗门露出线索。\n',
                    "content_hash": "hash-beat",
                },
                {
                    "path": "01_世界观/秘火与玄铁令.md",
                    "content": '---\nnf_type: "world"\nproject: "长夜"\n---\n\n# 秘火与玄铁令\n\n秘火能够照出被誓约遮蔽的旧伤。玄铁令遇到秘火会低鸣。\n',
                    "content_hash": "hash-world",
                },
                {
                    "path": CURRENT_FILE,
                    "content": '---\nnf_type: "draft_chunk"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\nscene: "001"\nbeat: "001"\n---\n\n# 第001章\n\n沈照握住玄铁令，秘火从裂纹里亮起，把墙上旧伤照出。\n',
                    "content_hash": "hash-draft",
                },
            ],
        },
    )
    assert response.status_code == 200


def test_generate_continue_runs_graph_retrieval_writer_reviewer_and_trace(tmp_path, monkeypatch):
    reset_fake_provider()
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeOpenAIProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_full_planning(client)

        response = client.post("/generate", json=generation_request())

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "success"
        assert payload["patch"]["operations"][0]["type"] == "insert_text"
        assert payload["patch"]["auto_apply"] is True
        assert payload["retrieval_context"]["packed_context"]
        assert payload["planning_review"]["status"] == "pass"
        assert payload["token_usage"]["raw"]["writer"]["total_tokens"] == 30
        assert payload["token_usage"]["raw"]["reviewer"]["total_tokens"] == 7
        assert len(FakeOpenAIProvider.calls) == 2
        assert "RAG / planning context" in FakeOpenAIProvider.calls[0][1]["content"]
        assert "目标：让" in FakeOpenAIProvider.calls[0][1]["content"]

        trace = json.loads((tmp_path / "traces" / "continue-graph-1.json").read_text(encoding="utf-8"))
        assert trace["request_planner"]["intent"] == "continue_writing"
        assert trace["retrieval"]["response"]["packed_context"]
        assert trace["writer"]["prompt"]
        assert trace["writer"]["result"]["text"] == FakeOpenAIProvider.writer_text
        assert trace["planning_reviewer"]["planning_review"]["status"] == "pass"
        assert trace["patch_builder"]["patch"]["operations"][0]["type"] == "insert_text"
        assert trace["final_response"]["trace_id"] == "continue-graph-1"
    finally:
        app.dependency_overrides.clear()


def test_continue_missing_chapter_goal_or_beat_warns_without_blocking(tmp_path, monkeypatch):
    reset_fake_provider()
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeOpenAIProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        response = client.post(
            "/sync/apply",
            json={
                "request_id": "missing-planning-sync",
                "files": [
                    {
                        "path": CURRENT_FILE,
                        "content": '---\nnf_type: "draft_chunk"\nproject: "长夜"\n---\n\n# 第001章\n\n沈照握住玄铁令。\n',
                        "content_hash": "hash-draft",
                    }
                ],
            },
        )
        assert response.status_code == 200

        payload = client.post("/generate", json=generation_request("missing-planning")).json()

        assert payload["status"] == "success"
        assert payload["patch"]["auto_apply"] is True
        assert any("No chapter goal" in warning for warning in payload["warnings"])
        assert any("No scene or beat" in warning for warning in payload["warnings"])
        trace = (tmp_path / "traces" / "missing-planning.json").read_text(encoding="utf-8")
        assert "missing_chapter_goal" in trace
        assert "missing_scene_or_beat" in trace
    finally:
        app.dependency_overrides.clear()


def test_reviewer_warning_keeps_patch_auto_apply(tmp_path, monkeypatch):
    reset_fake_provider(
        reviewer_text='{"status":"warning","summary":"有轻微规划缺口。","warnings":["需要留意暗门线索。"],"evidence_refs":["04_章节规划/第01卷/第001章.md"]}'
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeOpenAIProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_full_planning(client)

        payload = client.post("/generate", json=generation_request("review-warning")).json()

        assert payload["status"] == "success"
        assert payload["planning_review"]["status"] == "warning"
        assert payload["patch"]["auto_apply"] is True
        assert "需要留意暗门线索。" in payload["warnings"]
    finally:
        app.dependency_overrides.clear()


def test_reviewer_fail_or_invalid_json_returns_partial_success_preview(tmp_path, monkeypatch):
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeOpenAIProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_full_planning(client)

        reset_fake_provider(
            reviewer_text='{"status":"fail","summary":"偏离章节目标。","warnings":["偏离规划。"],"evidence_refs":[]}'
        )
        fail_payload = client.post("/generate", json=generation_request("review-fail")).json()
        assert fail_payload["status"] == "partial_success"
        assert fail_payload["patch"]["auto_apply"] is False
        assert fail_payload["planning_review"]["status"] == "fail"

        reset_fake_provider(reviewer_text="这不是 JSON")
        invalid_payload = client.post("/generate", json=generation_request("review-invalid")).json()
        assert invalid_payload["status"] == "partial_success"
        assert invalid_payload["patch"]["auto_apply"] is False
        assert invalid_payload["planning_review"]["status"] == "fail"
        assert any("invalid JSON" in warning for warning in invalid_payload["warnings"])
    finally:
        app.dependency_overrides.clear()


def test_rewrite_endpoint_keeps_existing_generation_flow(tmp_path, monkeypatch):
    reset_fake_provider(writer_text="改写后的正文")
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeOpenAIProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        request = generation_request("rewrite-unchanged")
        request.update(
            {
                "mode": "continue",
                "selection": "旧正文",
                "selection_range": {"start": {"line": 1, "ch": 0}, "end": {"line": 1, "ch": 3}},
            }
        )

        payload = client.post("/rewrite", json=request).json()

        assert payload["status"] == "success"
        assert payload["patch"]["operations"][0]["type"] == "replace_range"
        assert payload["retrieval_context"] is None
        assert payload["planning_review"] is None
        assert len(FakeOpenAIProvider.calls) == 1
        assert "RAG / planning context" not in FakeOpenAIProvider.calls[0][1]["content"]
    finally:
        app.dependency_overrides.clear()


def test_obsidian_test_generate_continue_trace_includes_rag_planning_and_reviewer(tmp_path, monkeypatch):
    reset_fake_provider()
    repo_root = Path(__file__).resolve().parents[2]
    sample_root = repo_root / "Obsidian_test"
    markdown_files = sorted(sample_root.rglob("*.md"))
    assert markdown_files

    def _override_settings() -> Settings:
        return Settings(
            openai_api_key="fake-generation-key",
            embedding_api_key="fake-embedding-key",
            trace_dir=tmp_path / "traces",
            index_db_path=tmp_path / "index.sqlite",
            chroma_path=tmp_path / "chroma",
            chroma_collection="obsidian_continue_graph",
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

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeOpenAIProvider)
    monkeypatch.setattr(main_module, "build_vector_index", fake_vector_index)
    app.dependency_overrides[get_settings] = _override_settings
    try:
        client = TestClient(app)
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
        sync_response = client.post(
            "/sync/apply",
            json={"request_id": "obsidian-continue-sync", "vault_id": "Obsidian_test", "files": files},
        )
        assert sync_response.status_code == 200

        draft = sample_root / CURRENT_FILE
        request = generation_request("obsidian-continue-generate")
        request["nearby_text"] = draft.read_text(encoding="utf-8")[-1200:]
        response = client.post("/generate", json=request)

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "success"
        assert payload["retrieval_context"]["packed_context"]
        assert payload["planning_review"]["status"] in {"pass", "warning"}

        trace = json.loads((tmp_path / "traces" / "obsidian-continue-generate.json").read_text(encoding="utf-8"))
        assert "Planning Assets" in trace["retrieval"]["response"]["packed_context"]
        assert any("vector" in hit["sources"] for hit in trace["retrieval"]["response"]["hits"])
        assert any("04_章节规划" in ref for ref in trace["planning_reviewer"]["planning_review"]["evidence_refs"])
        assert trace["planning_reviewer"]["planning_review"]["status"] in {"pass", "warning"}
    finally:
        app.dependency_overrides.clear()
