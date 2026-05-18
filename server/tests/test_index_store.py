import sqlite3

from novel_forge_server.index_store import SQLiteIndexStore
from novel_forge_server.schemas import FTSSearchRequest, PlanningContextRequest, SyncFilePayload, SyncRequest


def make_request(content: str, request_id: str = "sync-1") -> SyncRequest:
    return SyncRequest(
        request_id=request_id,
        vault_id="test-vault",
        files=[
            SyncFilePayload(
                path="小说设定/作品设定主页.md",
                content=content,
                content_hash=f"hash-{request_id}",
                mtime=1.0,
                event="upsert",
            )
        ],
    )


def test_schema_init_is_repeatable(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")

    store.ensure_schema()
    store.ensure_schema()

    with sqlite3.connect(tmp_path / "index.sqlite") as conn:
        row = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
        fts_row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'chunks_fts'"
        ).fetchone()
    assert row[0] == "5"
    assert fts_row[0] == "chunks_fts"


def test_chapter_summary_index_is_derived_from_frontmatter(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    content = """---
nf_type: "draft_chunk"
project: "长夜"
volume: "第01卷"
chapter: "001"
summary: "沈照拿到玄铁令并看见秘火照出旧伤。"
---

# 第001章

沈照握住玄铁令。
"""

    store.apply(make_request(content, "summary-1"))

    summaries = store.retrieve_chapter_summaries(
        query="玄铁令 秘火",
        current_file="小说设定/作品设定主页.md",
        project_name="长夜",
        volume_no=1,
        chapter_no=1,
    )

    assert summaries
    assert summaries[0].summary == "沈照拿到玄铁令并看见秘火照出旧伤。"
    assert summaries[0].chapter_no == 1


def test_apply_is_idempotent_for_unchanged_file(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    content = """---
nf_type: "project"
project: "长夜"
status: "draft"
---

# 作品设定主页

[[主角]] 开始行动。
"""

    first = store.apply(make_request(content))
    second = store.apply(make_request(content))

    assert first.files_upserted == 1
    assert first.chunks_indexed == 1
    assert first.fts_chunks_indexed == 1
    assert first.entities_upserted == 1
    assert first.mentions_indexed == 1
    assert first.planning_assets_indexed == 1
    assert second.files_upserted == 0
    assert second.skipped_unchanged == 1


def test_delete_marks_file_and_clears_derived_indexes(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    content = "# 正文\n\n[[主角]] 出场。"
    store.apply(make_request(content))

    delete_response = store.apply(
        SyncRequest(
            request_id="delete-1",
            files=[
                SyncFilePayload(
                    path="小说设定/作品设定主页.md",
                    content_hash="hash-delete",
                    event="delete",
                )
            ],
        )
    )

    assert delete_response.files_deleted == 1
    with sqlite3.connect(tmp_path / "index.sqlite") as conn:
        file_row = conn.execute("SELECT is_deleted FROM files WHERE path = ?", ("小说设定/作品设定主页.md",)).fetchone()
        chunk_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        fts_count = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        mention_count = conn.execute("SELECT COUNT(*) FROM mentions").fetchone()[0]
        asset_count = conn.execute("SELECT COUNT(*) FROM planning_assets").fetchone()[0]
    assert file_row[0] == 1
    assert chunk_count == 0
    assert fts_count == 0
    assert mention_count == 0
    assert asset_count == 0


def test_plan_does_not_write_business_rows(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    response = store.plan(make_request("# 第一章\n\n[[主角]] 出场。"))

    assert response.files_to_upsert == 1
    assert response.estimated_chunks == 1
    assert response.estimated_entities == 1
    assert not (tmp_path / "index.sqlite").exists()


def test_search_fts_matches_contiguous_chinese_keywords(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    content = """---
nf_type: "chapter_goal"
project: "长夜"
volume: "第01卷"
chapter: "001"
---

# 第001章

[[沈照]] 握住玄铁令，秘火在掌心复燃。
"""
    store.apply(make_request(content, request_id="fts-chinese"))

    secret_fire = store.search_fts(FTSSearchRequest(request_id="fts-1", query="秘火"))
    iron_token = store.search_fts(FTSSearchRequest(request_id="fts-2", query="玄铁令"))
    protagonist = store.search_fts(FTSSearchRequest(request_id="fts-3", query="沈照"))
    chapter = store.search_fts(FTSSearchRequest(request_id="fts-4", query="第001章"))

    assert secret_fire.status == "success"
    assert secret_fire.results[0].file_path == "小说设定/作品设定主页.md"
    assert "[秘火]" in secret_fire.results[0].snippet
    assert iron_token.status == "success"
    assert "[玄铁令]" in iron_token.results[0].snippet
    assert protagonist.status == "success"
    assert "沈照" in protagonist.results[0].matched_entities
    assert chapter.status == "success"
    assert chapter.results[0].heading == "第001章"


def test_search_fts_clears_stale_rows_on_update_and_delete(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    first = """# 第一章

旧钥匙藏在墙缝里。
"""
    updated = """# 第一章

新钥匙落在秘火旁。
"""
    store.apply(make_request(first, request_id="fts-update-1"))
    store.apply(make_request(updated, request_id="fts-update-2"))

    old_result = store.search_fts(FTSSearchRequest(request_id="fts-old", query="旧钥匙"))
    new_result = store.search_fts(FTSSearchRequest(request_id="fts-new", query="新钥匙"))

    assert old_result.results == []
    assert new_result.status == "success"
    assert "新钥匙" in new_result.results[0].text

    store.apply(
        SyncRequest(
            request_id="fts-delete",
            files=[
                SyncFilePayload(
                    path="小说设定/作品设定主页.md",
                    content_hash="hash-delete",
                    event="delete",
                )
            ],
        )
    )
    deleted_result = store.search_fts(FTSSearchRequest(request_id="fts-deleted", query="新钥匙"))
    assert deleted_result.results == []


def test_planning_edges_use_wikilinks_parents_and_hierarchy(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    response = store.apply(
        SyncRequest(
            request_id="edges-1",
            files=[
                SyncFilePayload(
                    path="小说设定/02_大纲/系列大纲.md",
                    content='---\nnf_type: "series_outline"\nproject: "长夜"\nstatus: "draft"\n---\n\n# 系列大纲\n',
                    content_hash="hash-series",
                ),
                SyncFilePayload(
                    path="小说设定/02_大纲/卷纲/第01卷.md",
                    content='---\nnf_type: "volume_outline"\nproject: "长夜"\nvolume: "第01卷"\nparents:\n  - "02_大纲/系列大纲.md"\n---\n\n# 第01卷\n',
                    content_hash="hash-volume",
                ),
                SyncFilePayload(
                    path="小说设定/04_章节规划/第01卷/第001章.md",
                    content='---\nnf_type: "chapter_goal"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\nparents:\n  - "02_大纲/卷纲/第01卷.md"\n---\n\n# 第001章\n\n[[主角]] 发现 [[秘火|那团苍白火焰]]。\n',
                    content_hash="hash-chapter",
                ),
                SyncFilePayload(
                    path="小说设定/04_章节规划/第01卷/第001章_场景.md",
                    content='---\nnf_type: "scene_list"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章场景列表\n',
                    content_hash="hash-scene-list",
                ),
            ],
        )
    )

    assert response.planning_assets_indexed == 4
    assert response.planning_edges_indexed >= 4
    with sqlite3.connect(tmp_path / "index.sqlite") as conn:
        edge_rows = conn.execute(
            """
            SELECT pe.relation_type, source.title, target.title, pe.source_type
            FROM planning_edges pe
            LEFT JOIN planning_assets source ON source.id = pe.source_asset_id
            LEFT JOIN planning_assets target ON target.id = pe.target_asset_id
            WHERE pe.target_asset_id IS NOT NULL
            ORDER BY source.title, target.title
            """
        ).fetchall()
        entity_edge_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM planning_edges pe
            JOIN entities e ON e.id = pe.target_entity_id
            WHERE pe.relation_type = 'involves_entity' AND e.canonical_name = '主角'
            """
        ).fetchone()[0]

    assert ("derives_from", "第001章", "第01卷", "frontmatter_parent") in edge_rows
    assert ("derives_from", "第001章场景列表", "第001章", "system_hierarchy") in edge_rows
    assert entity_edge_count == 1


def test_related_entities_do_not_create_default_planning_edges(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    response = store.apply(
        SyncRequest(
            request_id="related-entities-1",
            files=[
                SyncFilePayload(
                    path="小说设定/04_章节规划/第01卷/第002章.md",
                    content='---\nnf_type: "chapter_goal"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "002"\nrelated_entities:\n  - "主角"\n---\n\n# 第002章\n\n没有双链标注。\n',
                    content_hash="hash-chapter-2",
                ),
            ],
        )
    )

    assert response.planning_edges_indexed == 0
    with sqlite3.connect(tmp_path / "index.sqlite") as conn:
        entity_count = conn.execute("SELECT COUNT(*) FROM entities WHERE canonical_name = '主角'").fetchone()[0]
        edge_count = conn.execute("SELECT COUNT(*) FROM planning_edges WHERE relation_type = 'involves_entity'").fetchone()[0]
    assert entity_count == 0
    assert edge_count == 0


def test_hierarchy_inference_requires_child_metadata(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    response = store.apply(
        SyncRequest(
            request_id="missing-metadata-1",
            files=[
                SyncFilePayload(
                    path="小说设定/02_大纲/卷纲/第01卷.md",
                    content='---\nnf_type: "volume_outline"\nproject: "长夜"\nvolume: "第01卷"\n---\n\n# 第01卷\n',
                    content_hash="hash-volume-missing",
                ),
                SyncFilePayload(
                    path="小说设定/04_章节规划/未知章节.md",
                    content='---\nnf_type: "chapter_goal"\nproject: "长夜"\n---\n\n# 未知章节\n',
                    content_hash="hash-chapter-missing",
                ),
            ],
        )
    )

    assert response.planning_edges_indexed == 0
    with sqlite3.connect(tmp_path / "index.sqlite") as conn:
        edge_count = conn.execute("SELECT COUNT(*) FROM planning_edges").fetchone()[0]
    assert edge_count == 0


def test_retrieve_planning_context_returns_ancestors(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    store.apply(
        SyncRequest(
            request_id="context-setup",
            files=[
                SyncFilePayload(
                    path="小说设定/02_大纲/系列大纲.md",
                    content='---\nnf_type: "series_outline"\nproject: "长夜"\n---\n\n# 系列大纲\n',
                    content_hash="hash-series",
                ),
                SyncFilePayload(
                    path="小说设定/02_大纲/卷纲/第01卷.md",
                    content='---\nnf_type: "volume_outline"\nproject: "长夜"\nvolume: "第01卷"\n---\n\n# 第01卷\n',
                    content_hash="hash-volume",
                ),
                SyncFilePayload(
                    path="小说设定/04_章节规划/第01卷/第001章.md",
                    content='---\nnf_type: "chapter_goal"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章\n',
                    content_hash="hash-chapter",
                ),
                SyncFilePayload(
                    path="小说设定/04_章节规划/第01卷/第001章_场景.md",
                    content='---\nnf_type: "scene_list"\nproject: "长夜"\nvolume: "第01卷"\nchapter: "001"\n---\n\n# 第001章场景列表\n',
                    content_hash="hash-scene-list",
                ),
            ],
        )
    )

    context = store.retrieve_planning_context(
        PlanningContextRequest(
            request_id="context-1",
            current_file="小说设定/04_章节规划/第01卷/第001章_场景.md",
            max_depth=4,
        )
    )

    assert context.status == "success"
    titles = [asset.title for asset in context.assets]
    assert titles[:4] == ["第001章场景列表", "第001章", "第01卷", "系列大纲"]
    assert [asset.direction for asset in context.assets[:4]] == ["seed", "ancestor", "ancestor", "ancestor"]
    assert any(edge.relation_type == "derives_from" for edge in context.edges)


def test_retrieve_planning_context_links_draft_to_full_chain_without_scene_list_scene_metadata(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    store.apply(
        SyncRequest(
            request_id="full-chain-setup",
            files=[
                SyncFilePayload(
                    path="小说设定/02_大纲/系列大纲.md",
                    content='---\nnf_type: "series_outline"\nproject: "源质武装"\n---\n\n# 系列大纲\n',
                    content_hash="hash-series-full",
                ),
                SyncFilePayload(
                    path="小说设定/02_大纲/卷纲/第01卷.md",
                    content='---\nnf_type: "volume_outline"\nproject: "源质武装"\n---\n\n# 第01卷\n',
                    content_hash="hash-volume-full",
                ),
                SyncFilePayload(
                    path="小说设定/04_章节规划/第01卷/第001章.md",
                    content='---\nnf_type: "chapter_goal"\nproject: "源质武装"\n---\n\n# 第001章\n\n[[林照夜]] 出场。\n',
                    content_hash="hash-chapter-full",
                ),
                SyncFilePayload(
                    path="小说设定/04_章节规划/第01卷/第001章_场景列表.md",
                    content='---\nnf_type: "scene_list"\nproject: "源质武装"\n---\n\n# 第001章场景列表\n',
                    content_hash="hash-scene-list-full",
                ),
                SyncFilePayload(
                    path="小说设定/04_章节规划/第01卷/第001章_场景01.md",
                    content='---\nnf_type: "scene_beat"\nproject: "源质武装"\n---\n\n# 场景01\n\n[[林照夜]] 面对 [[黑市废弃机甲]]。\n',
                    content_hash="hash-scene-beat-full",
                ),
                SyncFilePayload(
                    path="小说设定/05_正文/第01卷/第001章.md",
                    content='---\nnf_type: "draft_chunk"\nproject: "源质武装"\nscene: "001"\nbeat: "001"\n---\n\n# 第001章\n\n[[林照夜]] 听见引擎频段。\n',
                    content_hash="hash-draft-full",
                ),
            ],
        )
    )

    context = store.retrieve_planning_context(
        PlanningContextRequest(
            request_id="full-chain-context",
            current_file="小说设定/05_正文/第01卷/第001章.md",
            max_depth=5,
        )
    )

    assert context.status == "success"
    assert [asset.title for asset in context.assets[:6]] == [
        "第001章",
        "场景01",
        "第001章场景列表",
        "第001章",
        "第01卷",
        "系列大纲",
    ]
    assert any(edge.relation_type == "fulfills" for edge in context.edges)


def test_wikilink_planning_entity_edge_disappears_after_link_removed(tmp_path):
    store = SQLiteIndexStore(tmp_path / "index.sqlite")
    file_path = "小说设定/04_章节规划/第01卷/第001章.md"
    first = store.apply(
        SyncRequest(
            request_id="edge-removal-1",
            files=[
                SyncFilePayload(
                    path=file_path,
                    content='---\nnf_type: "chapter_goal"\nproject: "源质武装"\n---\n\n# 第001章\n\n[[林照夜]] 发现 [[秘火]]。\n',
                    content_hash="hash-with-links",
                )
            ],
        )
    )

    assert first.planning_edges_indexed == 2
    second = store.apply(
        SyncRequest(
            request_id="edge-removal-2",
            files=[
                SyncFilePayload(
                    path=file_path,
                    content='---\nnf_type: "chapter_goal"\nproject: "源质武装"\n---\n\n# 第001章\n\n林照夜发现秘火。\n',
                    content_hash="hash-without-links",
                )
            ],
        )
    )

    assert second.planning_edges_indexed == 0
    with sqlite3.connect(tmp_path / "index.sqlite") as conn:
        edge_count = conn.execute("SELECT COUNT(*) FROM planning_edges WHERE relation_type = 'involves_entity'").fetchone()[0]
        entity_count = conn.execute("SELECT COUNT(*) FROM entities WHERE canonical_name IN ('林照夜', '秘火')").fetchone()[0]
    assert edge_count == 0
    assert entity_count == 2
