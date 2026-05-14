from novel_forge_server.markdown_index import parse_markdown


def test_parse_frontmatter_chunks_wikilinks_and_planning_asset():
    content = """---
nf_type: "volume_outline"
project: "长夜"
status: "draft"
volume: "第01卷"
parents:
  - "02_大纲/系列大纲.md"
---

# 第01卷

主角遇见 [[03_人物/主角|沈照]]。

## 高潮

他发现 [[秘火#来源]]。
"""

    indexed = parse_markdown("小说设定/02_大纲/卷纲/第01卷.md", content, "hash-1")

    assert indexed.frontmatter["nf_type"] == "volume_outline"
    assert indexed.frontmatter["parents"] == ["02_大纲/系列大纲.md"]
    assert [chunk.heading for chunk in indexed.chunks] == ["第01卷", "高潮"]
    assert indexed.chunks[0].start_line == 9
    assert indexed.chunks[0].end_line == 11
    assert {entity.canonical_name for entity in indexed.entities} == {"主角", "秘火"}
    assert indexed.mentions[0].surface_text == "沈照"
    assert indexed.mentions[0].canonical_name == "主角"
    assert indexed.mentions[1].canonical_name == "秘火"
    assert indexed.planning_asset is not None
    assert indexed.planning_asset.asset_type == "volume_outline"
    assert indexed.planning_asset.title == "第01卷"
    assert indexed.planning_asset.volume_no == 1


def test_character_frontmatter_creates_entity_without_planning_asset():
    content = """---
nf_type: "character"
project: "长夜"
status: "draft"
---

# 主角

姓名：沈照
"""

    indexed = parse_markdown("小说设定/03_人物/角色卡/主角.md", content, "hash-2")

    assert len(indexed.entities) == 1
    assert indexed.entities[0].canonical_name == "主角"
    assert indexed.entities[0].entity_type == "character"
    assert indexed.planning_asset is None


def test_planning_numbers_fall_back_to_path_and_title():
    content = """---
nf_type: "scene_beat"
project: "长夜"
status: "draft"
---

# 场景01

[[主角]] 拆解机甲。
"""

    indexed = parse_markdown("小说设定/04_章节规划/第01卷/第001章_场景01.md", content, "hash-3")

    assert indexed.planning_asset is not None
    assert indexed.planning_asset.volume_no == 1
    assert indexed.planning_asset.chapter_no == 1
    assert indexed.planning_asset.scene_no == 1


def test_draft_chunk_summary_prefers_frontmatter_summary():
    content = """---
nf_type: "draft_chunk"
project: "长夜"
volume: "第01卷"
chapter: "第002章"
summary: "沈照在第二章确认玄铁令与秘火同源。"
---

# 第002章

这一章正文很长，索引摘要应优先使用 frontmatter。
"""

    indexed = parse_markdown("小说设定/05_正文/第01卷/第002章.md", content, "hash-summary")

    assert indexed.planning_asset is not None
    assert indexed.planning_asset.asset_type == "draft_chunk"
    assert indexed.planning_asset.summary == "沈照在第二章确认玄铁令与秘火同源。"
