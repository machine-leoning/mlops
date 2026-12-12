from __future__ import annotations

import asyncio
import os
import threading

_models: dict[str, "SentenceTransformerEmbedder"] = {}
_lock = threading.Lock()


class SentenceTransformerEmbedder:
    def __init__(self, model_name: str):
        from sentence_transformers import SentenceTransformer

        self.model_name = model_name
        self.model = SentenceTransformer(model_name, device="cpu", revision=os.environ.get("EMBEDDING_REVISION") or None)
        self.dim = int(self.model.get_embedding_dimension())
        self._lock = threading.Lock()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            vecs = self.model.encode([f"passage: {t}" for t in texts], normalize_embeddings=True, batch_size=32)
        return vecs.tolist()

    def embed_query(self, text: str) -> list[float]:
        with self._lock:
            vec = self.model.encode(f"query: {text}", normalize_embeddings=True)
        return vec.tolist()

    async def aembed_query(self, text: str) -> list[float]:
        return await asyncio.to_thread(self.embed_query, text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return await asyncio.to_thread(self.embed_documents, texts)


def get_embedder(model_name: str) -> SentenceTransformerEmbedder:
    with _lock:
        if model_name not in _models:
            _models[model_name] = SentenceTransformerEmbedder(model_name)
        return _models[model_name]
