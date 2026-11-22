"""Text embeddings: Ollama ``/api/embed`` (real) or a deterministic hashing embedder (tests/fake).

Both return L2-normalised vectors so cosine similarity is a dot product.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import re
from collections import OrderedDict
from collections.abc import Callable, Sequence
from typing import Protocol

import httpx
import structlog

from santro.api.errors import SantroError

log = structlog.get_logger(__name__)

EMBED_TIMEOUT_S = 60.0
EMBED_BATCH = 32
CACHE_SIZE = 512


DEFAULT_RECALL_THRESHOLD = 0.35
"""Cosine similarity a recalled memory must reach with real embedding models (bge-m3, nomic)."""


class Embedder(Protocol):
    @property
    def model(self) -> str: ...

    @property
    def recall_threshold(self) -> float:
        """Minimum cosine similarity for recall; each embedding space has its own scale."""
        ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def normalize(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:
        return [0.0 for _ in vector]
    return [v / norm for v in vector]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity of two vectors (inputs need not be normalised)."""
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return 0.0 if na == 0 or nb == 0 else dot / (na * nb)


_WORD = re.compile(r"[a-z0-9]+")


class HashingEmbedder:
    """Bag of word unigrams + bigrams hashed into ``dims`` buckets (signed). Offline, stable,
    and similar texts really do get similar vectors — good enough to test dedupe and recall."""

    def __init__(self, dims: int = 256) -> None:
        self.dims = dims

    @property
    def model(self) -> str:
        return f"hashing-{self.dims}"

    @property
    def recall_threshold(self) -> float:
        return 0.15  # word-overlap vectors: related ≈ 0.2, unrelated ≈ 0

    def _vector(self, text: str) -> list[float]:
        words = _WORD.findall(text.lower())
        features = words + [f"{a} {b}" for a, b in itertools.pairwise(words)]
        vector = [0.0] * self.dims
        for feature in features:
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "little") % self.dims
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign
        return normalize(vector)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]


class OllamaEmbedder:
    """``POST {ollama}/api/embed``; the model follows ``settings.models.embed`` live."""

    def __init__(self, model: Callable[[], str], base_url: str) -> None:
        self._model = model
        self._base_url = base_url.rstrip("/")

    @property
    def model(self) -> str:
        return self._model()

    @property
    def recall_threshold(self) -> float:
        return DEFAULT_RECALL_THRESHOLD

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self.model
        vectors: list[list[float]] = []
        try:
            # trust_env=False: Ollama is local; never route it through a system proxy.
            async with httpx.AsyncClient(timeout=EMBED_TIMEOUT_S, trust_env=False) as http:
                for start in range(0, len(texts), EMBED_BATCH):
                    batch = list(texts[start : start + EMBED_BATCH])
                    response = await http.post(
                        f"{self._base_url}/api/embed", json={"model": model, "input": batch}
                    )
                    if response.status_code == 404:
                        raise SantroError(
                            "unavailable",
                            f"The embedding model {model} is not installed. Run: ollama pull "
                            f"{model}",
                        )
                    response.raise_for_status()
                    vectors += [normalize(v) for v in response.json()["embeddings"]]
        except httpx.HTTPError as exc:
            raise SantroError(
                "unavailable", f"Can't reach Ollama at {self._base_url} for embeddings"
            ) from exc
        except (KeyError, ValueError, TypeError) as exc:
            raise SantroError("internal", "Unexpected embedding response from Ollama") from exc
        return vectors


class CachedEmbedder:
    """LRU cache in front of an embedder (the writer and the indexer embed the same texts)."""

    def __init__(self, inner: Embedder, size: int = CACHE_SIZE) -> None:
        self._inner = inner
        self._size = size
        self._cache: OrderedDict[tuple[str, str], list[float]] = OrderedDict()

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def recall_threshold(self) -> float:
        return self._inner.recall_threshold

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        model = self.model
        missing = [t for t in dict.fromkeys(texts) if (model, t) not in self._cache]
        if missing:
            for text, vector in zip(missing, await self._inner.embed(missing), strict=True):
                self._cache[(model, text)] = vector
                if len(self._cache) > self._size:
                    self._cache.popitem(last=False)
        result: list[list[float]] = []
        for text in texts:
            self._cache.move_to_end((model, text))
            result.append(self._cache[(model, text)])
        return result
