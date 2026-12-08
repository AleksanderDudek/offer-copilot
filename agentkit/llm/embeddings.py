"""Embedding models behind one interface, chosen in ``models.yaml`` (``embeddings.model``).

* ``fastembed:<model>`` - local ONNX model (default: multilingual MiniLM, 384 dims), no API key.
* ``hash:<dim>`` - deterministic hashing embedder (word + character trigram features). No download,
  no network: used by tests and CI, and good enough to exercise the hybrid-search plumbing.

Vectors are stored with ``embedding_model`` so a model switch is detectable (re-index required).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections import OrderedDict
from functools import lru_cache
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

Vector = NDArray[np.float32]


class Embedder(Protocol):
    model_id: str

    async def embed_documents(self, texts: list[str]) -> list[Vector]: ...

    async def embed_query(self, text: str) -> Vector: ...


class HashEmbedder:
    def __init__(self, dim: int = 256) -> None:
        self.dim = dim
        self.model_id = f"hash:{dim}"

    def _features(self, text: str) -> list[str]:
        words = re.findall(r"\w+", text.casefold())
        grams = [w[i : i + 3] for w in words for i in range(max(1, len(w) - 2))]
        return words + ["#" + g for g in grams]

    def _vec(self, text: str) -> Vector:
        v = np.zeros(self.dim, dtype=np.float32)
        for f in self._features(text):
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "little")
            v[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
        n = float(np.linalg.norm(v))
        return v / n if n else v

    async def embed_documents(self, texts: list[str]) -> list[Vector]:
        return [self._vec(t) for t in texts]

    async def embed_query(self, text: str) -> Vector:
        return self._vec(text)


class FastEmbedEmbedder:
    def __init__(self, model_name: str, cache_dir: str | None = None) -> None:
        self.model_name = model_name
        self.model_id = f"fastembed:{model_name}"
        self._cache_dir = cache_dir
        self._model: Any = None
        self._lock = asyncio.Lock()

    async def _get(self) -> Any:
        async with self._lock:
            if self._model is None:
                from fastembed import TextEmbedding

                self._model = await asyncio.to_thread(
                    TextEmbedding, model_name=self.model_name, cache_dir=self._cache_dir
                )
        return self._model

    async def embed_documents(self, texts: list[str]) -> list[Vector]:
        if not texts:
            return []
        model = await self._get()
        vectors = await asyncio.to_thread(lambda: list(model.embed(texts, batch_size=32)))
        return [np.asarray(v, dtype=np.float32) for v in vectors]

    async def embed_query(self, text: str) -> Vector:
        return (await self.embed_documents([text]))[0]


def configured_embeddings_model() -> str:
    from agentkit.llm.config import get_models_config
    from agentkit.settings import get_agentkit_settings

    return get_agentkit_settings().embeddings_model or get_models_config().embeddings.model


@lru_cache(maxsize=4)
def _build(model_id: str) -> Embedder:
    kind, _, name = model_id.partition(":")
    if kind == "hash":
        return HashEmbedder(int(name or 256))
    if kind == "fastembed":
        from agentkit.settings import get_agentkit_settings

        return FastEmbedEmbedder(name, str(get_agentkit_settings().fastembed_cache_dir))
    raise ValueError(f"unsupported embeddings model {model_id!r} (use fastembed:<name> or hash:<dim>)")


def get_embedder(model_id: str | None = None) -> Embedder:
    return _build(model_id or configured_embeddings_model())


class CachedQueryEmbedder:
    """An embedder whose *query* embeddings are kept in an in-process LRU: the same skills are searched offer
    after offer. Document embeddings pass through (they are stored in the database anyway)."""

    def __init__(self, inner: Embedder, max_entries: int = 1024) -> None:
        self.inner = inner
        self.model_id = inner.model_id
        self.max_entries = max_entries
        self.hits = self.misses = 0
        self._cache: OrderedDict[str, Vector] = OrderedDict()

    async def embed_documents(self, texts: list[str]) -> list[Vector]:
        return await self.inner.embed_documents(texts)

    async def embed_query(self, text: str) -> Vector:
        vec = self._cache.get(text)
        if vec is not None:
            self._cache.move_to_end(text)
            self.hits += 1
            return vec
        self.misses += 1
        vec = await self.inner.embed_query(text)
        vec.setflags(write=False)  # shared between callers: nobody may change it in place
        self._cache[text] = vec
        if len(self._cache) > self.max_entries:
            self._cache.popitem(last=False)
        return vec


def cosine(a: Vector, b: Vector) -> float:
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    return float(np.dot(a, b) / (na * nb)) if na and nb else 0.0
