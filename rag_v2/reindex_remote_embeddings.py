"""Re-embed all chunks in corpus.sqlite using a remote OpenAI-compatible embedding API."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from rag_v2.config import Settings


def _embed_batch(
    url: str,
    model: str,
    batch_idx: int,
    texts: list[str],
    max_retries: int = 3,
) -> tuple[int, np.ndarray]:
    last_err: Exception | None = None
    for attempt in range(max_retries):
        try:
            with httpx.Client(timeout=120.0, trust_env=False) as client:
                resp = client.post(url, json={"input": texts, "model": model})
                resp.raise_for_status()
                data = sorted(resp.json()["data"], key=lambda x: x["index"])
                arr = np.asarray([d["embedding"] for d in data], dtype=np.float32)
                norms = np.linalg.norm(arr, axis=1, keepdims=True)
                norms = np.where(norms > 0, norms, 1.0)
                arr = (arr / norms).astype(np.float16)
                return batch_idx, arr
        except Exception as exc:
            last_err = exc
            time.sleep(1.0 + attempt)
    raise RuntimeError(f"Batch {batch_idx} failed after {max_retries} attempts: {last_err}")


def reindex_remote(
    *,
    embed_url: str,
    embed_model: str = "qwen3-embedding:8b",
    batch_size: int = 32,
    workers: int = 4,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    cfg = Settings.load(data_dir=data_dir)
    conn = sqlite3.connect(str(cfg.corpus_db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT row_idx, display_name, heading_path, text FROM chunks ORDER BY row_idx ASC"
        ).fetchall()
    finally:
        conn.close()

    n = len(rows)
    if n == 0:
        raise RuntimeError("corpus.sqlite has 0 chunks")
    for i, r in enumerate(rows):
        if int(r["row_idx"]) != i:
            raise RuntimeError(f"Non-contiguous row_idx at {i}: got {r['row_idx']}")

    texts = [
        (f"{r['display_name']} | {r['heading_path']}\n{r['text']}".strip()[:2400] or " ")
        for r in rows
    ]
    batches = [(i, texts[i : i + batch_size]) for i in range(0, n, batch_size)]
    print(f"Re-embedding {n} chunks in {len(batches)} batches (workers={workers}, batch_size={batch_size})...", flush=True)

    results: dict[int, np.ndarray] = {}
    done_rows = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [
            pool.submit(_embed_batch, embed_url, embed_model, start, btexts)
            for start, btexts in batches
        ]
        for fut in concurrent.futures.as_completed(futs):
            start, mat = fut.result()
            results[start] = mat
            done_rows += mat.shape[0]
            if done_rows % (batch_size * 40) == 0 or done_rows == n:
                elapsed = time.perf_counter() - t0
                print(f"  progress: {done_rows}/{n} ({done_rows/max(elapsed,0.1):.1f} chunks/s)", flush=True)

    dim = next(iter(results.values())).shape[1]
    full_mat = np.zeros((n, dim), dtype=np.float16)
    for start, mat in results.items():
        full_mat[start : start + mat.shape[0]] = mat

    if not np.isfinite(full_mat).all():
        raise RuntimeError("Non-finite values detected in re-embedded matrix")

    tmp_path = cfg.data_dir / "embeddings.remote.f16.npy.tmp"
    with tmp_path.open("wb") as f:
        np.save(f, full_mat)

    bak_path = cfg.data_dir / "embeddings.bge1024.f16.npy.bak"
    if cfg.embeddings_path.exists() and not bak_path.exists():
        cfg.embeddings_path.rename(bak_path)
    tmp_path.replace(cfg.embeddings_path)

    conn = sqlite3.connect(str(cfg.corpus_db_path))
    try:
        conn.execute("UPDATE chunks SET has_vec = 1")
        conn.commit()
    finally:
        conn.close()

    elapsed = round(time.perf_counter() - t0, 2)
    summary = {
        "rows": n,
        "dim": dim,
        "elapsed_seconds": elapsed,
        "chunks_per_sec": round(n / max(elapsed, 0.1), 1),
        "embeddings_path": str(cfg.embeddings_path),
    }
    print("REINDEX_DONE:", json.dumps(summary, ensure_ascii=False))
    return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--embed-url", required=True)
    p.add_argument("--model", default="qwen3-embedding:8b")
    p.add_argument("--batch-size", type=int, default=32)
    p.add_argument("--workers", type=int, default=4)
    args = p.parse_args()
    reindex_remote(
        embed_url=args.embed_url,
        embed_model=args.model,
        batch_size=args.batch_size,
        workers=args.workers,
    )
