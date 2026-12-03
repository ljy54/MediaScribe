from functools import lru_cache
from typing import Protocol, TypedDict
from urllib.parse import urlsplit

import httpx

from ..config import settings
from ..services.usage import provider_call


class Message(TypedDict):
    role: str
    content: str


class LLMProvider(Protocol):
    def chat(self, messages: list[Message], *, max_tokens: int) -> str: ...


class LLMError(RuntimeError):
    """A provider failure whose message is safe to log."""

    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class OpenAICompatibleProvider:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        timeout: float,
        *,
        requires_key: bool = False,
    ) -> None:
        self._model = model
        self._deepseek_v4 = urlsplit(base_url).hostname == "api.deepseek.com" and model.startswith("deepseek-v4-")
        self._requires_key = requires_key
        self._api_key = api_key.strip()
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        self._client = httpx.Client(base_url=base_url, headers=headers, timeout=timeout)

    def chat(self, messages: list[Message], *, max_tokens: int) -> str:
        if self._requires_key and not self._api_key:
            raise LLMError("Set LLM_API_KEY for the configured hosted model.")
        payload: dict[str, object] = {
            "model": self._model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if self._deepseek_v4:
            # Reasoning tokens otherwise count against the short title budget.
            payload["thinking"] = {"type": "disabled"}
        with provider_call("openai-compatible", self._model) as metrics:
            try:
                response = self._client.post("chat/completions", json=payload)
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                raise LLMError(
                    f"Model endpoint returned HTTP {status}.", retryable=status in (408, 429) or status >= 500,
                ) from None
            except httpx.RequestError as exc:
                raise LLMError(f"Model request failed ({type(exc).__name__}).", retryable=True) from None

            try:
                payload = response.json()
                usage = payload.get("usage")
                if isinstance(usage, dict):
                    metrics.update(usage)
                choice = payload["choices"][0]
                content = choice["message"]["content"]
            except (ValueError, TypeError, AttributeError, KeyError, IndexError):
                raise LLMError("Unexpected response from the model endpoint.") from None
            if choice.get("finish_reason") in ("length", "content_filter"):
                raise LLMError("The model returned an incomplete response.")
            if not isinstance(content, str) or not content.strip():
                raise LLMError("The model returned no text.")
            return content.strip()

    def close(self) -> None:
        self._client.close()


@lru_cache(maxsize=1)
def _configured_provider() -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        settings.llm_base_url,
        settings.llm_model,
        settings.llm_api_key.get_secret_value() if settings.llm_api_key else "",
        settings.llm_timeout_seconds,
        requires_key=settings.llm_requires_key,
    )


def get_llm_provider() -> LLMProvider:
    return _configured_provider()


def close_llm_provider() -> None:
    if _configured_provider.cache_info().currsize:
        _configured_provider().close()
        _configured_provider.cache_clear()
