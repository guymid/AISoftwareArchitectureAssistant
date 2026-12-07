"""Cross-encoder reranking (local, CPU by default: the GPU belongs to the LLM).

Scores are raw logits (higher = more relevant), so the abstention threshold depends on the
model. On the self_v1 code eval no web-trained reranker tried (ms-marco MiniLM, mxbai-xsmall,
bge-reranker-base) beat plain vector search, so hybrid_rerank is opt-in, not the default.
"""

from __future__ import annotations

import logging
import threading
from functools import lru_cache
from typing import Any

from app.core.config import get_settings

log = logging.getLogger(__name__)


class CrossEncoderReranker:
    def __init__(self, model_name: str, device: str = "cpu", max_chars: int = 1_500) -> None:
        self.model_name = model_name
        self.device = device
        self.max_chars = max_chars  # the head of a chunk carries its path, symbol and signature
        self._model: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from sentence_transformers import CrossEncoder

                    log.info("loading reranker %s on %s", self.model_name, self.device)
                    self._model = CrossEncoder(self.model_name, device=self.device, max_length=512)
        return self._model

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def score(self, query: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        model = self._load()
        pairs = [(query, p[: self.max_chars]) for p in passages]
        scores = model.predict(pairs, batch_size=16, show_progress_bar=False, convert_to_numpy=True)
        return [float(x) for x in scores]


@lru_cache
def get_reranker() -> CrossEncoderReranker:
    s = get_settings()
    return CrossEncoderReranker(s.rerank_model, s.rerank_device, s.rerank_max_chars)
