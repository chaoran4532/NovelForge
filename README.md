# NovelForge

NovelForge is a local-first Obsidian writing assistant for long-form Chinese web novel drafting.

The current codebase is an early but runnable vertical slice:

- `plugin/`: Obsidian plugin. The Agent Chat UI now follows a Claudian-style chat shell and write/edit tool model.
- `server/`: local FastAPI service. It calls an OpenAI-compatible model provider and returns Agent replies plus file-action proposals.
- `docs/`: architecture, implementation status, API, and development notes.
- `references/claudian/`: upstream reference project used for UI and write/edit workflow design.

## Current Main Flow

The primary entry point is:

```text
NovelForge: Open Agent Chat
```

Agent Chat collects the active note, selection, nearby text, vault file list, and explicit `@file` mentions, then calls:

```text
POST /agent/chat
```

The server never writes to the Obsidian vault. It returns `actions`, and the plugin adapts those actions into Claudian-style write tools:

- `create_file` -> `Write`
- `modify_file` -> `Edit`
- `create_folder` -> `CreateFolder`
- `delete_file` -> `Delete`
- future patch responses can use `apply_patch`

The plugin displays a diff-like write/edit block and applies changes only after user authorization.

## Legacy Commands

These older vertical-slice commands are still available:

```text
NovelForge: Continue Writing
NovelForge: Rewrite Selection
```

They still use the original single-operation patch flow with `base_content_hash` safety checks.

## Run Locally

Start with [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

For implementation details, see:

- [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md)
- [docs/API.md](docs/API.md)
- [docs/Architecture design.md](docs/Architecture%20design.md)
