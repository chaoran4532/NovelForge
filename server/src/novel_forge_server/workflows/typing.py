from dataclasses import dataclass

from novel_forge_server.providers.base import GenerationProvider
from novel_forge_server.retrieval import HybridRetriever
from novel_forge_server.trace_store import TraceStore


@dataclass(frozen=True)
class WorkflowRuntime:
    provider: GenerationProvider
    retriever: HybridRetriever | None
    model: str
    max_output_tokens: int
    trace_store: TraceStore

