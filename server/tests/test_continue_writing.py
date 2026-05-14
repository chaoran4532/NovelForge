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
    reviewer_text = '{"status":"pass","summary":"规划检查通过。","warnings":[],"evidence_refs":["04_章节规划/第01卷/第001章.md"],"proposal_suggestions":[]}'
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


class FailingOpenAIProvider(FakeOpenAIProvider):
    async def generate(self, messages, *, model, max_output_tokens, temperature=None):
        self.__class__.calls.append(messages)
        raise RuntimeError("provider unavailable")


def reset_fake_provider(writer_text: str | None = None, reviewer_text: str | None = None) -> None:
    FakeOpenAIProvider.calls = []
    FakeOpenAIProvider.writer_text = writer_text or "沈照屏住呼吸，玄铁令在掌心低鸣，秘火映出墙缝里更深的一道旧痕。"
    FakeOpenAIProvider.reviewer_text = (
        reviewer_text
        or '{"status":"pass","summary":"规划检查通过。","warnings":[],"evidence_refs":["04_章节规划/第01卷/第001章.md"],"proposal_suggestions":[]}'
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
        assert payload["proposal_suggestions"] == []
        assert payload["token_usage"]["raw"]["writer"]["total_tokens"] == 30
        assert payload["token_usage"]["raw"]["reviewer"]["total_tokens"] == 7
        assert len(FakeOpenAIProvider.calls) == 2
        assert "RAG / planning context" in FakeOpenAIProvider.calls[0][1]["content"]
        assert "当前写作约束" in FakeOpenAIProvider.calls[0][1]["content"]
        assert "目标：让" in FakeOpenAIProvider.calls[0][1]["content"]
        assert "Beat：玄铁令低鸣" in FakeOpenAIProvider.calls[0][1]["content"]
        assert "Enhanced Reviewer" in FakeOpenAIProvider.calls[1][0]["content"]

        trace = json.loads((tmp_path / "traces" / "continue-graph-1.json").read_text(encoding="utf-8"))
        assert trace["runner"] == {"engine": "langgraph", "graph": "ContinueWritingGraph"}
        assert trace["request_planner"]["intent"] == "continue_writing"
        assert trace["retrieval"]["response"]["packed_context"]
        assert any(item["asset_type"] == "chapter_goal" for item in trace["planning_constraints"])
        assert any(item["asset_type"] == "scene_beat" for item in trace["planning_constraints"])
        assert trace["chapter_runtime"]["chapter_intent"]["goal"]
        assert trace["chapter_runtime"]["context_package"]["selected_context"]
        assert trace["chapter_runtime"]["rule_stack"]["style_rules"]
        assert trace["writer"]["prompt"]
        assert trace["writer"]["result"]["text"] == FakeOpenAIProvider.writer_text
        assert trace["planning_reviewer"]["planning_review"]["status"] == "pass"
        assert trace["patch_builder"]["patch"]["operations"][0]["type"] == "insert_text"
        assert trace["final_response"]["trace_id"] == "continue-graph-1"
    finally:
        app.dependency_overrides.clear()


def test_continue_ai_tell_warning_is_traceable_and_auto_apply_stays_enabled(tmp_path, monkeypatch):
    reset_fake_provider(
        writer_text="\n\n".join(
            [
                "沈照似乎听见风声。然而他没有回头，然而墙缝里的光仍在抖。",
                "沈照似乎听见脚步。然而他握紧玄铁令，空气仿佛凝固。",
                "沈照似乎听见低语。然而秘火照亮旧伤，空气仿佛凝固。",
                "沈照似乎听见笑声。然而暗门终于打开，空气仿佛凝固。",
            ]
        )
    )
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeOpenAIProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_full_planning(client)

        payload = client.post("/generate", json=generation_request("ai-tell-warning")).json()

        assert payload["status"] == "success"
        assert payload["patch"]["auto_apply"] is True
        assert payload["planning_review"]["status"] == "warning"
        assert any("AI 腔检测" in warning for warning in payload["warnings"])
        trace = json.loads((tmp_path / "traces" / "ai-tell-warning.json").read_text(encoding="utf-8"))
        finding_codes = {item["code"] for item in trace["planning_reviewer"]["deterministic_findings"]}
        assert "ai_tell_hedge_density" in finding_codes
        assert "ai_tell_formulaic_transitions" in finding_codes
    finally:
        app.dependency_overrides.clear()


def test_continue_writer_failure_returns_error_response_and_trace(tmp_path, monkeypatch):
    FailingOpenAIProvider.calls = []
    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FailingOpenAIProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
    try:
        client = TestClient(app)
        sync_full_planning(client)

        response = client.post("/generate", json=generation_request("writer-failure"))

        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "error"
        assert payload["patch"] is None
        assert any("provider unavailable" in warning for warning in payload["warnings"])

        trace = json.loads((tmp_path / "traces" / "writer-failure.json").read_text(encoding="utf-8"))
        assert trace["runner"] == {"engine": "langgraph", "graph": "ContinueWritingGraph"}
        assert trace["error"]["type"] == "RuntimeError"
        assert trace["final_response"]["status"] == "error"
        assert trace["retrieval"]["response"]["packed_context"]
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
        assert payload["proposal_suggestions"] == []
        trace = (tmp_path / "traces" / "missing-planning.json").read_text(encoding="utf-8")
        assert "missing_chapter_goal" in trace
        assert "missing_scene_or_beat" in trace
    finally:
        app.dependency_overrides.clear()


def test_reviewer_warning_keeps_patch_auto_apply(tmp_path, monkeypatch):
    reset_fake_provider(
        reviewer_text=json.dumps(
            {
                "status": "warning",
                "summary": "有轻微规划偏离。",
                "warnings": ["需要留意暗门线索。"],
                "evidence_refs": ["04_章节规划/第01卷/第001章.md"],
                "proposal_suggestions": [
                    {
                        "proposal_type": "planning_deviation",
                        "target_path": "04_章节规划/第01卷/第001章.md",
                        "summary": "建议补充暗门线索进入章节目标。",
                        "rationale": "续写把暗门线索提前为本章明确转折。",
                        "risk_level": "medium",
                        "evidence_refs": ["04_章节规划/第01卷/第001章.md"],
                        "payload": {"suggested_update": "补充暗门线索"},
                    }
                ],
            },
            ensure_ascii=False,
        )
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
        assert payload["proposal_suggestions"][0]["proposal_type"] == "planning_deviation"
        assert payload["proposal_suggestions"][0]["target_path"] == "04_章节规划/第01卷/第001章.md"
        assert payload["planning_review"]["proposal_suggestions"] == payload["proposal_suggestions"]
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
            reviewer_text=json.dumps(
                {
                    "status": "fail",
                    "summary": "偏离章节目标。",
                    "warnings": ["偏离规划。"],
                    "evidence_refs": [],
                    "proposal_suggestions": [
                        {
                            "proposal_type": "planning_deviation",
                            "summary": "建议反向更新章节目标。",
                            "rationale": "续写引入了规划中没有的转折。",
                            "risk_level": "high",
                            "evidence_refs": ["04_章节规划/第01卷/第001章.md"],
                            "payload": {"deviation": "new_turn"},
                        }
                    ],
                },
                ensure_ascii=False,
            )
        )
        fail_payload = client.post("/generate", json=generation_request("review-fail")).json()
        assert fail_payload["status"] == "partial_success"
        assert fail_payload["patch"]["auto_apply"] is False
        assert fail_payload["planning_review"]["status"] == "fail"
        assert fail_payload["proposal_suggestions"][0]["risk_level"] == "high"

        reset_fake_provider(reviewer_text="这不是 JSON")
        invalid_payload = client.post("/generate", json=generation_request("review-invalid")).json()
        assert invalid_payload["status"] == "partial_success"
        assert invalid_payload["patch"]["auto_apply"] is False
        assert invalid_payload["planning_review"]["status"] == "fail"
        assert any("invalid JSON" in warning for warning in invalid_payload["warnings"])
        assert invalid_payload["proposal_suggestions"] == []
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
        assert payload["proposal_suggestions"] == []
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


def test_obsidian_test_planning_deviation_returns_proposal_suggestion(tmp_path, monkeypatch):
    reset_fake_provider(
        writer_text="顾砚忽然从沙丘后现身，把沈照手里的玄铁令按回雨水里。",
        reviewer_text=json.dumps(
            {
                "status": "warning",
                "summary": "续写偏离当前 beat。",
                "warnings": ["续写引入顾砚并转场到沙丘，偏离当前 beat 约束。"],
                "evidence_refs": ["04_章节规划/第01卷/第001章_场景01_beat01.md"],
                "proposal_suggestions": [
                    {
                        "proposal_type": "planning_deviation",
                        "target_path": "04_章节规划/第01卷/第001章_场景01_beat01.md",
                        "summary": "建议确认是否把顾砚提前出场纳入当前 beat。",
                        "rationale": "Obsidian_test 样例 beat 明确要求不引入顾砚且不转场到沙丘。",
                        "risk_level": "medium",
                        "evidence_refs": ["04_章节规划/第01卷/第001章_场景01_beat01.md"],
                        "payload": {"deviation": "introduced_gu_yan_and_desert_transition"},
                    }
                ],
            },
            ensure_ascii=False,
        ),
    )
    repo_root = Path(__file__).resolve().parents[2]
    sample_root = repo_root / "Obsidian_test"
    markdown_files = sorted(sample_root.rglob("*.md"))
    assert markdown_files

    import novel_forge_server.main as main_module

    monkeypatch.setattr(main_module, "OpenAIProvider", FakeOpenAIProvider)
    app.dependency_overrides[get_settings] = override_settings(tmp_path)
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
            json={"request_id": "obsidian-deviation-sync", "vault_id": "Obsidian_test", "files": files},
        )
        assert sync_response.status_code == 200

        draft = sample_root / CURRENT_FILE
        request = generation_request("obsidian-planning-deviation")
        request["nearby_text"] = draft.read_text(encoding="utf-8")[-1200:]
        payload = client.post("/generate", json=request).json()

        assert payload["status"] == "success"
        assert payload["patch"]["auto_apply"] is True
        assert payload["proposal_suggestions"][0]["proposal_type"] == "planning_deviation"
        assert payload["proposal_suggestions"][0]["target_path"] == (
            "04_章节规划/第01卷/第001章_场景01_beat01.md"
        )
        assert "顾砚" in payload["proposal_suggestions"][0]["rationale"]

        trace = json.loads((tmp_path / "traces" / "obsidian-planning-deviation.json").read_text(encoding="utf-8"))
        assert trace["planning_constraints"]
        assert any(
            item["file_path"] == "04_章节规划/第01卷/第001章_场景01_beat01.md"
            and "不引入顾砚" in (item.get("summary") or "")
            for item in trace["planning_constraints"]
        )
        assert trace["final_response"]["proposal_suggestions"][0]["proposal_type"] == "planning_deviation"
    finally:
        app.dependency_overrides.clear()
