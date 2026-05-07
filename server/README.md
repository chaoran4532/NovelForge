# NovelForge Server

Local FastAPI service for NovelForge.

The server is the model-facing side of the system. It builds prompts, calls an OpenAI-compatible provider, parses Agent JSON, and writes trace files. It never writes to an Obsidian vault directly.

## Setup

```bash
cd server
uv venv --python 3.11
uv sync --extra dev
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
NOVEL_FORGE_INDEX_DB_PATH=data/novel_forge.sqlite
NOVEL_FORGE_VECTOR_INDEX_ENABLED=true
NOVEL_FORGE_CHROMA_PATH=data/chroma
NOVEL_FORGE_CHROMA_COLLECTION=novel_forge_chunks
NOVEL_FORGE_EMBEDDING_API_KEY=
NOVEL_FORGE_EMBEDDING_BASE_URL=
NOVEL_FORGE_EMBEDDING_MODEL=text-embedding-3-small
NOVEL_FORGE_EMBEDDING_BATCH_SIZE=64
NOVEL_FORGE_API_KEY=
NOVEL_FORGE_MAX_OUTPUT_TOKENS=1200
```

`NOVEL_FORGE_MAX_OUTPUT_TOKENS` is the default for generation endpoints. Agent Chat currently enforces a minimum of `6000` output tokens for long JSON action responses.

## Endpoints

- `GET /health`
- `POST /agent/chat`
- `POST /sync/plan`
- `POST /sync/apply`
- `POST /retrieve/context`
- `POST /retrieve/planning-context`
- `POST /search_fts`
- `POST /search_vector`
- `POST /generate`
- `POST /rewrite`
- `POST /trace/get`

`/sync/plan` and `/sync/apply` maintain the local SQLite derived index for Markdown files, chunks, wikilink entities, mentions, planning assets, planning edges, and FTS5 rows. When vector indexing is enabled and an OpenAI-compatible embedding key is configured, `/sync/apply` also maintains local ChromaDB chunk embeddings. Embedding can use `NOVEL_FORGE_EMBEDDING_API_KEY` / `NOVEL_FORGE_EMBEDDING_BASE_URL`, separate from the generation provider.

`/retrieve/context` is the Hybrid RAG debugging endpoint. It combines conservative entity linking, planning asset retrieval, entity mention graph retrieval, FTS5/BM25, ChromaDB vector search, explainable rerank reasons, and context packing. If embedding is not configured or vector search fails, it returns a warning and falls back to planning assets, FTS, and graph results. `/agent/chat` runs the same retrieval path before model generation and includes `retrieval_context` in the response for the Obsidian debug panel. The server still never writes to an Obsidian vault.

## Agent Chat

`/agent/chat` returns a JSON response containing:

- `assistant_message`
- `actions`
- `warnings`
- `trace_id`
- `token_usage`
- `retrieval_context`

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

The deterministic test suite uses fake embeddings. To run the optional Obsidian_test real embedding smoke test, configure embedding credentials and run:

```bash
NOVEL_FORGE_RUN_REAL_EMBEDDING_TEST=1 uv run pytest tests/test_retrieval.py -k real_embedding
```
