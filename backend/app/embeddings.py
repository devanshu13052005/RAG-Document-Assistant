"""Text embeddings.

Production: intfloat/multilingual-e5-large (1024-d, Hindi + English and ~100 other
languages) through fastembed's ONNX runtime, on CPU. e5 models need the prefixes
"query: " / "passage: ", which fastembed does not add for this model, so we add them.

Tests: EMBEDDING_BACKEND=hash gives a deterministic hashed bag-of-stems vector, so the
suite runs in seconds without the 2.2 GB model. It is lexical, not semantic.
"""

import hashlib
import threading
from typing import List, Sequence

import numpy as np

from app import config
from app.textproc import analyze

_lock = threading.Lock()
_model = None


def model_name() -> str:
    return config.EMBEDDING_MODEL if config.EMBEDDING_BACKEND == "e5" else "hash-bow-1024"


def _e5():
    global _model
    with _lock:
        if _model is None:
            from fastembed import TextEmbedding

            _model = TextEmbedding(config.EMBEDDING_MODEL, cache_dir=config.EMBEDDING_CACHE_DIR)
        return _model


def warm_up() -> None:
    """Load the model now (worker/API start) instead of on the first request."""
    if config.EMBEDDING_BACKEND == "e5":
        _e5()


def _normalize(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (m / norms).astype(np.float32)


def _hash_embed(texts: Sequence[str]) -> np.ndarray:
    out = np.zeros((len(texts), config.EMBEDDING_DIM), dtype=np.float32)
    for i, text in enumerate(texts):
        for term in analyze(text):
            h = hashlib.blake2b(term.encode(), digest_size=8).digest()
            idx = int.from_bytes(h[:4], "little") % config.EMBEDDING_DIM
            out[i, idx] += 1.0 if h[4] & 1 else -1.0
    return _normalize(np.sign(out) * np.log1p(np.abs(out)))


def _embed(prefix: str, texts: Sequence[str]) -> np.ndarray:
    if not texts:
        return np.zeros((0, config.EMBEDDING_DIM), dtype=np.float32)
    if config.EMBEDDING_BACKEND == "hash":
        return _hash_embed(texts)
    if config.EMBEDDING_BACKEND != "e5":
        raise RuntimeError(f"unknown EMBEDDING_BACKEND {config.EMBEDDING_BACKEND!r}")
    prefixed = [f"{prefix}{t}" for t in texts]
    vecs = np.stack(list(_e5().embed(prefixed, batch_size=config.EMBEDDING_BATCH)))
    return _normalize(vecs)


def embed_passages(texts: Sequence[str]) -> np.ndarray:
    return _embed("passage: ", list(texts))


def embed_query(text: str) -> np.ndarray:
    return _embed("query: ", [text])[0]
