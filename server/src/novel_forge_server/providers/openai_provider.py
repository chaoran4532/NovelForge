from openai import AsyncOpenAI

from .base import ProviderResult


class OpenAIProvider:
    def __init__(self, api_key: str | None, base_url: str | None = None):
        if not api_key:
            raise ValueError("NOVEL_FORGE_OPENAI_API_KEY is not configured.")
        self._client = AsyncOpenAI(api_key=api_key, base_url=base_url)

    async def generate(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        max_output_tokens: int,
        temperature: float = 0.75,
    ) -> ProviderResult:
        response = await self._client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_output_tokens,
        )
        choice = response.choices[0] if response.choices else None
        text = choice.message.content if choice and choice.message else ""
        usage = response.usage.model_dump() if response.usage else {}
        raw = response.model_dump(exclude_none=True)
        return ProviderResult(text=text.strip(), model=model, token_usage=usage, raw=raw)

    async def embed_texts(self, texts: list[str], *, model: str) -> list[list[float]]:
        if not texts:
            return []
        response = await self._client.embeddings.create(
            model=model,
            input=texts,
            encoding_format="float",
        )
        return [item.embedding for item in sorted(response.data, key=lambda item: item.index)]
