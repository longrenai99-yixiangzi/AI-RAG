"""CPU-first, VRAM-safe lazy loader for local BGE-M3 embedding and BGE-Reranker-v2-m3."""
from __future__ import annotations

import logging
import os
import threading
from functools import lru_cache
from pathlib import Path
from types import MethodType
from typing import Sequence

import httpx
import numpy as np

from rag_v2.config import Settings

logger = logging.getLogger(__name__)


def _ensure_prepare_for_model(tokenizer: object) -> None:
    """Bridge FlagEmbedding 1.4.0 to Transformers 5 tokenizer API."""
    if hasattr(tokenizer, "prepare_for_model"):
        return

    def prepare_for_model(
        self: object,
        ids: list[int],
        pair_ids: list[int] | None = None,
        *,
        truncation: str = "only_second",
        max_length: int | None = None,
        padding: bool = False,
        **kwargs: object,
    ) -> dict[str, list[int]]:
        first = list(ids)
        second = list(pair_ids or [])
        if max_length is not None:
            special_tokens = (
                self.num_special_tokens_to_add(pair=True)  # type: ignore[attr-defined]
                if hasattr(self, "num_special_tokens_to_add")
                else 4
            )
            while len(first) + len(second) + special_tokens > max_length:
                if truncation == "only_second" and second:
                    second.pop()
                elif second and len(second) >= len(first):
                    second.pop()
                elif first:
                    first.pop()
                else:
                    break
        if hasattr(self, "build_inputs_with_special_tokens"):
            input_ids = self.build_inputs_with_special_tokens(first, second)  # type: ignore[attr-defined]
        else:
            bos_id = getattr(self, "bos_token_id", 0)
            eos_id = getattr(self, "eos_token_id", 2)
            input_ids = [bos_id, *first, eos_id, eos_id, *second, eos_id]
        return {
            "input_ids": input_ids,
            "attention_mask": [1] * len(input_ids),
        }

    setattr(tokenizer, "prepare_for_model", MethodType(prepare_for_model, tokenizer))


def resolve_device(preferred: str = "auto", min_vram_gb: float = 2.5) -> tuple[str, bool]:
    """Select CUDA only when free VRAM >= min_vram_gb; otherwise fall back to CPU."""
    pref = (preferred or "auto").lower()
    if pref == "cpu":
        return ("cpu", False)
    try:
        import torch

        if pref in ("auto", "cuda") and torch.cuda.is_available():
            free_bytes, _ = torch.cuda.mem_get_info()
            if free_bytes >= min_vram_gb * (1024 ** 3):
                return ("cuda:0", True)
            logger.info(
                "Free CUDA VRAM %.2f GiB < %.2f GiB; falling back to CPU.",
                free_bytes / (1024 ** 3),
                min_vram_gb,
            )
    except Exception as exc:
        logger.warning("CUDA probe failed (%s); falling back to CPU.", exc)
    return ("cpu", False)


class LocalModelManager:
    """Lazy, thread-safe manager for BGE-M3 and BGE-Reranker-v2-m3."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.load()
        self._embed_lock = threading.Lock()
        self._rerank_lock = threading.Lock()
        self._embed_model: object | None = None
        self._rerank_model: object | None = None
        self._device: str | None = None
        self._use_fp16: bool = False
        self._rerank_failed: bool = False

        @lru_cache(maxsize=512)
        def _cached_query(text: str) -> bytes:
            vec = self._encode_uncached([text])[0]
            return vec.tobytes()

        self._cached_query = _cached_query

    def _prepare_env(self) -> tuple[str, bool]:
        if self._device is None:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
            device, fp16 = resolve_device(self.settings.device)
            if device == "cpu":
                try:
                    import torch

                    torch.set_num_threads(min(4, os.cpu_count() or 2))
                except Exception:
                    pass
            self._device = device
            self._use_fp16 = fp16
        return self._device, self._use_fp16

    def _load_embedder(self) -> object:
        if self._embed_model is not None:
            return self._embed_model
        with self._embed_lock:
            if self._embed_model is not None:
                return self._embed_model
            device, use_fp16 = self._prepare_env()
            model_path = self.settings.models_dir / "bge-m3"
            if not model_path.is_dir():
                raise FileNotFoundError(f"BGE-M3 model directory not found: {model_path}")
            from FlagEmbedding import BGEM3FlagModel

            logger.info("Loading BGE-M3 on %s (fp16=%s)...", device, use_fp16)
            self._embed_model = BGEM3FlagModel(
                str(model_path),
                use_fp16=use_fp16,
                devices=device,
                normalize_embeddings=True,
            )
            return self._embed_model

    def _load_reranker(self) -> object | None:
        if self.settings.rerank_enabled in ("0", "false", "no", "off"):
            return None
        if self._rerank_failed:
            return None
        if self._rerank_model is not None:
            return self._rerank_model
        with self._rerank_lock:
            if self._rerank_model is not None:
                return self._rerank_model
            try:
                device, use_fp16 = self._prepare_env()
                model_path = self.settings.models_dir / "bge-reranker-v2-m3"
                if not model_path.is_dir():
                    logger.warning("Reranker directory not found: %s", model_path)
                    self._rerank_failed = True
                    return None
                from FlagEmbedding import FlagReranker

                logger.info("Loading bge-reranker-v2-m3 on %s (fp16=%s)...", device, use_fp16)
                model = FlagReranker(
                    str(model_path),
                    use_fp16=use_fp16,
                    devices=device,
                    max_length=512,
                )
                _ensure_prepare_for_model(model.tokenizer)
                self._rerank_model = model
                return model
            except Exception as exc:
                logger.warning("Failed to load reranker (%s); degrading gracefully.", exc)
                self._rerank_failed = True
                return None

    def _encode_remote(self, texts: Sequence[str], max_length: int = 2048) -> list[np.ndarray]:
        out: list[np.ndarray] = []
        url = self.settings.embed_api_url
        model_name = self.settings.embed_api_model
        char_limit = max_length * 2
        with httpx.Client(timeout=120.0, trust_env=False) as client:
            for i in range(0, len(texts), 32):
                batch = [(t or "").strip()[:char_limit] or " " for t in texts[i : i + 32]]
                resp = client.post(url, json={"input": batch, "model": model_name})
                resp.raise_for_status()
                data = sorted(resp.json()["data"], key=lambda x: x["index"])
                for item in data:
                    arr = np.asarray(item["embedding"], dtype=np.float32)
                    norm = float(np.linalg.norm(arr))
                    if norm > 0:
                        arr = arr / norm
                    out.append(arr)
        return out

    def _encode_uncached(self, texts: Sequence[str], max_length: int = 512) -> list[np.ndarray]:
        if self.settings.embed_api_url:
            return self._encode_remote(texts, max_length=max_length)
        model = self._load_embedder()
        safe_texts = [t[: max_length * 2] if t else "" for t in texts]
        with self._embed_lock:
            result = model.encode(  # type: ignore[attr-defined]
                safe_texts,
                batch_size=4,
                max_length=max_length,
                return_dense=True,
                return_sparse=False,
                return_colbert_vecs=False,
            )
        vecs = result["dense_vecs"]
        out: list[np.ndarray] = []
        for v in vecs:
            arr = np.asarray(v, dtype=np.float32)
            norm = float(np.linalg.norm(arr))
            if norm > 0:
                arr = arr / norm
            out.append(arr)
        return out

    def embed_query(self, text: str) -> np.ndarray:
        raw = self._cached_query(text.strip()[:1024])
        return np.frombuffer(raw, dtype=np.float32).copy()

    def embed_documents(self, texts: Sequence[str], max_length: int = 1024) -> list[np.ndarray]:
        if not texts:
            return []
        return self._encode_uncached(texts, max_length=max_length)

    def rerank(self, query: str, passages: Sequence[str], max_length: int = 512) -> list[float] | None:
        if not passages:
            return []
        if self.settings.rerank_enabled in ("0", "false", "no", "off"):
            return None
        if self.settings.rerank_api_url:
            q = query.strip()[:500]
            docs = [(p or "").strip()[:1200] for p in passages]
            try:
                with httpx.Client(timeout=30.0, trust_env=False) as client:
                    resp = client.post(
                        self.settings.rerank_api_url,
                        json={"query": q, "documents": docs, "top_n": len(docs)},
                    )
                    resp.raise_for_status()
                    results = resp.json().get("results") or []
                scores = [0.0] * len(docs)
                for r in results:
                    idx = int(r["index"])
                    if 0 <= idx < len(scores):
                        scores[idx] = float(r["relevance_score"])
                return scores
            except Exception as exc:
                logger.warning("Remote rerank failed (%s); falling back to RRF.", exc)
                return None
        model = self._load_reranker()
        if model is None:
            return None
        q = query.strip()[:300]
        pairs = [[q, (p or "").strip()[:450]] for p in passages]
        try:
            with self._rerank_lock:
                scores = model.compute_score(  # type: ignore[attr-defined]
                    pairs,
                    batch_size=4,
                    max_length=max_length,
                    normalize=False,
                )
            if isinstance(scores, (int, float)):
                return [float(scores)]
            return [float(s) for s in scores]
        except Exception as exc:
            logger.warning("Rerank inference failed (%s); falling back to RRF.", exc)
            return None
