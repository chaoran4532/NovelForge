import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from novel_forge_server.config import Settings, get_settings
from novel_forge_server.main import app


def test_obsidian_test_samples_support_fts_search(tmp_path):
    repo_root = Path(__file__).resolve().parents[2]
    sample_root = repo_root / "Obsidian_test"
    markdown_files = sorted(sample_root.rglob("*.md"))
    assert markdown_files

    db_path = tmp_path / "index.sqlite"
    trace_dir = tmp_path / "traces"

    def override_settings() -> Settings:
        return Settings(
            openai_api_key=None,
            trace_dir=trace_dir,
            index_db_path=db_path,
            api_key=None,
        )

    files = []
    for file_path in markdown_files:
        content = file_path.read_text(encoding="utf-8")
        relative_path = file_path.relative_to(sample_root).as_posix()
        files.append(
            {
                "path": relative_path,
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
            json={"request_id": "obsidian-test-fts-sync", "vault_id": "Obsidian_test", "files": files},
        )
        assert sync_response.status_code == 200
        assert sync_response.json()["fts_chunks_indexed"] >= len(files)

        secret_fire = client.post("/search_fts", json={"request_id": "obsidian-test-fts-1", "query": "秘火"})
        iron_token = client.post("/search_fts", json={"request_id": "obsidian-test-fts-2", "query": "玄铁令", "limit": 30})
        chapter = client.post("/search_fts", json={"request_id": "obsidian-test-fts-3", "query": "第001章"})

        assert secret_fire.status_code == 200
        assert iron_token.status_code == 200
        assert chapter.status_code == 200

        secret_paths = {result["file_path"] for result in secret_fire.json()["results"]}
        iron_paths = {result["file_path"] for result in iron_token.json()["results"]}
        chapter_paths = {result["file_path"] for result in chapter.json()["results"]}

        assert "01_世界观/秘火与玄铁令.md" in secret_paths
        assert "05_正文/第01卷/第001章.md" in iron_paths
        assert "04_章节规划/第01卷/第001章.md" in chapter_paths
        assert any("沈照" in result["matched_entities"] for result in iron_token.json()["results"])
    finally:
        app.dependency_overrides.clear()
