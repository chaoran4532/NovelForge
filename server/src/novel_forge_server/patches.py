from uuid import uuid4

from .schemas import GenerationRequest, Patch, PatchOperation


def build_patch(request: GenerationRequest, generated_text: str) -> Patch:
    warnings: list[str] = []

    if not request.write_policy.allow_patch:
        warnings.append("Patch generation was disabled by write_policy.allow_patch.")

    if request.mode == "rewrite" and request.selection_range is not None:
        summary = "Modified the selected text only."
        operation = PatchOperation(
            type="replace_range",
            start=request.selection_range.start,
            end=request.selection_range.end,
            old_text=request.selection,
            new_text=generated_text,
            text=generated_text,
        )
    else:
        if request.mode == "rewrite":
            warnings.append("No selection_range was provided; falling back to cursor insertion.")
        summary = "Added new continuation text at the cursor."
        operation = PatchOperation(
            type="insert_text",
            line=request.cursor_position.line,
            ch=request.cursor_position.ch,
            new_text=generated_text,
            text=generated_text,
        )

    return Patch(
        patch_id=str(uuid4()),
        target_file=request.current_file,
        base_content_hash=request.base_content_hash,
        edit_kind="modify" if request.mode == "rewrite" and request.selection_range is not None else "add",
        summary=summary,
        auto_apply=True,
        operations=[operation],
        warnings=warnings,
        link_density=request.write_policy.link_density,
    )
