"""Deterministic 384-d multilingual morphological subword + character n-gram embedder."""

from __future__ import annotations

import hashlib
import math

import numpy as np

from services.memory.models import _URL_RE, _WORD_RE, EMBEDDING_DIM


def _hash_feature(feature: str) -> tuple[int, float]:
    """Deterministic 64-bit hash mapping a feature string to (dimension_index, sign)."""
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    val = int.from_bytes(digest, "little")
    idx = val % EMBEDDING_DIM
    sign = 1.0 if ((val >> 32) & 1) == 0 else -1.0
    return idx, sign


def _hash_feature_secondary(feature: str) -> tuple[int, float]:
    """Secondary hash projection for reduced collision variance."""
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8, key=b"munito_v2").digest()
    val = int.from_bytes(digest, "little")
    idx = val % EMBEDDING_DIM
    sign = 1.0 if ((val >> 32) & 1) == 0 else -1.0
    return idx, sign


class HybridEmbedder:
    """
    Produces 384-dimensional L2-normalized float32 embeddings using a fast,
    zero-dependency multilingual morphological subword + character n-gram embedder.
    """

    def __init__(self, use_fastembed: bool | None = None) -> None:
        # Retained parameter for backwards compatibility; built-in subword embedder is always used.
        _ = use_fastembed

    @property
    def backend_name(self) -> str:
        return "multilingual-subword-384"

    def embed(self, text: str) -> np.ndarray:
        """Compute a 384-dimensional L2-normalized float32 vector for `text`."""
        if not text or not text.strip():
            return np.zeros(EMBEDDING_DIM, dtype=np.float32)

        return self._embed_subword(text)

    @staticmethod
    def _embed_subword(text: str) -> np.ndarray:
        """
        Multilingual morphological subword + word + char n-gram feature hashing into 384-d float32.
        Handles Ukrainian, Russian, and English inflections via stem prefixes and char 3/4-grams.
        """
        vec = np.zeros(EMBEDDING_DIM, dtype=np.float32)
        cleaned = _URL_RE.sub(" ", text.lower())
        words = _WORD_RE.findall(cleaned)
        if not words:
            return vec

        feature_weights: dict[str, float] = {}

        def add_feat(feat: str, weight: float) -> None:
            feature_weights[feat] = feature_weights.get(feat, 0.0) + weight

        for idx_w, w in enumerate(words):
            add_feat(f"w:{w}", 1.6)

            w_len = len(w)
            if w_len >= 4:
                add_feat(f"p4:{w[:4]}", 1.4)
            if w_len >= 5:
                add_feat(f"p5:{w[:5]}", 1.5)
            if w_len >= 6:
                add_feat(f"p6:{w[:6]}", 1.3)

            padded = f"<{w}>"
            for n in (3, 4):
                if len(padded) >= n:
                    for i in range(len(padded) - n + 1):
                        add_feat(f"c{n}:{padded[i : i + n]}", 0.55)

            if idx_w + 1 < len(words):
                add_feat(f"bi:{w}_{words[idx_w + 1]}", 1.1)

        for feat, raw_tf in feature_weights.items():
            scaled = 1.0 + math.log(raw_tf) if raw_tf > 1.0 else raw_tf
            i1, s1 = _hash_feature(feat)
            i2, s2 = _hash_feature_secondary(feat)
            vec[i1] += s1 * scaled
            vec[i2] += s2 * (scaled * 0.7)

        norm = float(np.linalg.norm(vec))
        if norm > 1e-8:
            vec /= norm
        return vec


def cosine_similarity(v1: np.ndarray, v2: np.ndarray) -> float:
    """Compute cosine similarity between two L2-normalized vectors."""
    if v1.shape != v2.shape or v1.size == 0:
        return 0.0
    return float(np.dot(v1, v2))
