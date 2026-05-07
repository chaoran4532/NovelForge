from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ProviderResult:
    text: str
    model: str
    token_usage: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)


class GenerationProvider(Protocol):
    async def generate(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        max_output_tokens: int,
    ) -> ProviderResult:
        ...


class EmbeddingProvider(Protocol):
    async def embed_texts(self, texts: list[str], *, model: str) -> list[list[float]]:
        ...
