from novel_forge_server.patches import build_patch
from novel_forge_server.schemas import CursorPosition, GenerationRequest, TextRange


def make_request(mode="continue", selection_range=None):
    return GenerationRequest(
        request_id="req-1",
        current_file="第一卷/第1章.md",
        cursor_position=CursorPosition(line=3, ch=4),
        selection="旧文本" if selection_range else "",
        nearby_text="附近正文",
        user_prompt="继续",
        mode=mode,
        base_content_hash="hash-1",
        selection_range=selection_range,
    )


def test_continue_builds_insert_patch():
    patch = build_patch(make_request(), "新文本")

    assert patch.target_file == "第一卷/第1章.md"
    assert patch.base_content_hash == "hash-1"
    assert patch.edit_kind == "add"
    assert patch.auto_apply is True
    assert patch.summary == "Added new continuation text at the cursor."
    assert patch.operations[0].type == "insert_text"
    assert patch.operations[0].line == 3
    assert patch.operations[0].ch == 4
    assert patch.operations[0].text == "新文本"


def test_rewrite_builds_replace_patch():
    selection_range = TextRange(
        start=CursorPosition(line=1, ch=0),
        end=CursorPosition(line=1, ch=3),
    )

    patch = build_patch(make_request(mode="rewrite", selection_range=selection_range), "新文本")

    assert patch.edit_kind == "modify"
    assert patch.summary == "Modified the selected text only."
    assert patch.operations[0].type == "replace_range"
    assert patch.operations[0].start == selection_range.start
    assert patch.operations[0].end == selection_range.end
    assert patch.operations[0].old_text == "旧文本"
    assert patch.operations[0].new_text == "新文本"
    assert patch.operations[0].text == "新文本"
