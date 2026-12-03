import hashlib
import math
import re
import unicodedata
from typing import Protocol

import httpx
import numpy as np

from ..config import settings
from ..services.usage import provider_call
from .llm import LLMError

WORD = re.compile(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", re.UNICODE)
STOP = frozenset(
    """
a an the of is are what which when who where how much many any about was were
for to in on by do does did can could would will should with regarding named
and or as at it this that their its they me tell please about answer
请问 什么 多少 哪些 哪个 何时 何处 是否 能否 告诉 知道 负责 是谁
""".split()
)


def terms(text: str) -> list[str]:
    words = WORD.findall(unicodedata.normalize("NFKC", text).casefold())
    result = []
    for word in words:
        if "\u3400" <= word[0] <= "\u9fff" and len(word) > 1:
            result.extend(pair for pair in zip_bigrams(word) if pair not in STOP)
        elif word not in STOP:
            result.append(word)
    return result


def zip_bigrams(word: str):
    return (left + right for left, right in zip(word, word[1:]))


class EmbeddingProvider(Protocol):
    key: str
    semantic: bool

    def embed(self, texts: list[str]) -> list[bytes]: ...


def _packed(vector: np.ndarray) -> bytes:
    norm = float(np.linalg.norm(vector))
    if not math.isfinite(norm):
        raise LLMError("Embedding response contains invalid values.")
    return np.asarray(vector / norm if norm else vector, dtype="<f4").tobytes()


class LocalEmbeddings:
    key = "local-hash-v1"
    semantic = False

    def embed(self, texts: list[str]) -> list[bytes]:
        rows = []
        for value in texts:
            vector = np.zeros(384, dtype=np.float32)
            for term in terms(value):
                digest = hashlib.blake2b(term.encode(), digest_size=8).digest()
                number = int.from_bytes(digest, "big")
                vector[number % len(vector)] += -1 if number & (1 << 63) else 1
            rows.append(_packed(np.sign(vector) * np.sqrt(np.abs(vector))))
        return rows


class CompatibleEmbeddings:
    semantic = True

    def __init__(self, url: str, model: str, api_key: str):
        self.url = url
        self.model = model
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.key = (
            "openai:" + hashlib.sha256(f"{url}/{model}".encode()).hexdigest()[:24]
        )

    def embed(self, texts: list[str]) -> list[bytes]:
        with provider_call("openai-embeddings", self.model) as metrics:
            try:
                response = httpx.post(
                    self.url + "/embeddings",
                    json={"model": self.model, "input": texts},
                    headers=self.headers,
                    timeout=settings.kb_embedding_timeout_seconds,
                )
                response.raise_for_status()
                payload = response.json()
                rows = sorted(payload["data"], key=lambda item: item["index"])
                if [row["index"] for row in rows] != list(range(len(texts))):
                    raise ValueError("Invalid indexes")
                metrics["prompt_tokens"] = payload.get("usage", {}).get("prompt_tokens")
                vectors = [
                    np.asarray(row["embedding"], dtype=np.float32) for row in rows
                ]
                if len({vector.shape for vector in vectors}) != 1 or any(
                    vector.ndim != 1 or not 1 <= vector.size <= 4096
                    for vector in vectors
                ):
                    raise ValueError("Invalid embedding dimensions")
                return [_packed(vector) for vector in vectors]
            except (
                httpx.HTTPError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                OverflowError,
            ):
                raise LLMError(
                    "The embedding endpoint did not return usable vectors.",
                    retryable=True,
                ) from None


def get_embedding_provider() -> EmbeddingProvider:
    if settings.kb_embedding_base_url:
        return CompatibleEmbeddings(
            settings.kb_embedding_base_url,
            settings.kb_embedding_model,
            settings.kb_embedding_api_key.get_secret_value()
            if settings.kb_embedding_api_key
            else "",
        )
    return LocalEmbeddings()
