"""Local embeddings with Sentence Transformers (no network calls after the model download).

nomic-embed-text expects task prefixes: `search_document:` for indexed text and
`search_query:` for queries. Models without prefixes get no prefix.
"""

from __future__ import annotations

import logging
import threading
from functools import lru_cache
from typing import Any, Protocol

from app.core.config import get_settings

log = logging.getLogger(__name__)

_PREFIXES = {
    "BAAI/bge-small-en-v1.5": ("", "Represent this sentence for searching relevant passages: "),
    "BAAI/bge-base-en-v1.5": ("", "Represent this sentence for searching relevant passages: "),
    "nomic-ai/nomic-embed-text-v1.5": ("search_document: ", "search_query: "),
    "nomic-ai/nomic-embed-text-v1": ("search_document: ", "search_query: "),
}


# Only models listed here may run custom code from the Hub.
_TRUST_REMOTE_CODE: set[str] = set()


class Embedder(Protocol):
    model_name: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class SentenceTransformerEmbedder:
    def __init__(
        self, model_name: str, device: str = "auto", batch_size: int = 32, max_seq_length: int = 2048
    ):
        self.model_name = model_name
        self.batch_size = batch_size
        self._device = device
        self._max_seq = max_seq_length
        self._model: Any = None
        self._lock = threading.Lock()
        self._doc_prefix, self._query_prefix = _PREFIXES.get(model_name, ("", ""))
        self.dim = get_settings().embedding_dim

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                from sentence_transformers import SentenceTransformer

                device = self._device
                if device == "auto":
                    import torch

                    device = "cuda" if torch.cuda.is_available() else "cpu"
                log.info("loading embedding model %s on %s", self.model_name, device)
                import torch

                # fp16 on CPU is extremely slow; use fp32 there, fp16 on GPU
                dtype = torch.float16 if device.startswith("cuda") else torch.float32
                self._model = SentenceTransformer(
                    self.model_name,
                    device=device,
                    trust_remote_code=self.model_name in _TRUST_REMOTE_CODE,
                    model_kwargs={"dtype": dtype},
                )
                self._model.max_seq_length = self._max_seq
                get_dim = getattr(self._model, "get_embedding_dimension", None)
                if get_dim is None:  # sentence-transformers < 5
                    get_dim = self._model.get_sentence_embedding_dimension
                self.dim = get_dim() or self.dim
        return self._model

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def _encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._load()
        vecs = model.encode(
            texts,
            batch_size=self.batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
            convert_to_numpy=True,
        )
        return [v.tolist() for v in vecs]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode([self._doc_prefix + t for t in texts])

    def embed_query(self, text: str) -> list[float]:
        return self._encode([self._query_prefix + text])[0]


@lru_cache
def get_embedder() -> SentenceTransformerEmbedder:
    s = get_settings()
    return SentenceTransformerEmbedder(
        s.embedding_model, s.embedding_device, s.embedding_batch_size, s.embedding_max_seq_length
    )


def embedding_text(header: str, content: str) -> str:
    return f"{header}\n\n{content}"
