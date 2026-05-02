# NovelForge Server

Local FastAPI service for NovelForge.

The server is the model-facing side of the system. It builds prompts, calls an OpenAI-compatible provider, parses Agent JSON, and writes trace files. It never writes to an Obsidian vault directly.

## Setup

```bash
cd server
uv venv --python 3.11
uv sync
cp .env.example .env
```

Set `NOVEL_FORGE_OPENAI_API_KEY` in `.env`, then run:

```bash
uv run uvicorn novel_forge_server.main:app --reload --host 127.0.0.1 --port 8765
```

## Environment

```env
NOVEL_FORGE_OPENAI_API_KEY=sk-...
NOVEL_FORGE_OPENAI_MODEL=gpt-4.1-mini
NOVEL_FORGE_OPENAI_BASE_URL=
NOVEL_FORGE_TRACE_DIR=traces
NOVEL_FORGE_API_KEY=
NOVEL_FORGE_MAX_OUTPUT_TOKENS=1200
```

`NOVEL_FORGE_MAX_OUTPUT_TOKENS` is the default for generation endpoints. Agent Chat currently enforces a minimum of `6000` output tokens for long JSON action responses.

## Endpoints

- `GET /health`
- `POST /agent/chat`
- `POST /generate`
- `POST /rewrite`
- `POST /trace/get`

## Agent Chat

`/agent/chat` returns a JSON response containing:

- `assistant_message`
- `actions`
- `warnings`
- `trace_id`
- `token_usage`

The plugin adapts returned actions into Claudian-style write tools:

- `create_file` -> `Write`
- `modify_file` -> `Edit`
- `create_folder` -> `CreateFolder`
- `delete_file` -> `Delete`

The plugin displays the tool diff and applies the write only after user authorization.

## Tests

```bash
uv run pytest
```
