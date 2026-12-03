"""Append remote embeddings to a baseline into a new output file.

The database, baseline, split point and remote endpoint must be supplied explicitly.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

import httpx
import numpy as np

EMBED_MODEL = "qwen3-embedding:8b"


def embed_batch(texts: list[str], *, url: str, model: str, max_retries: int = 4) -> np.ndarray:
    last: Exception | None = None
    for attempt in range(max_retries):
        try:
            with httpx.Client(timeout=180.0, trust_env=False) as client:
                resp = client.post(url, json={"input": texts, "model": model})
                resp.raise_for_status()
                data = sorted(resp.json()["data"], key=lambda x: x["index"])
                arr = np.asarray([d["embedding"] for d in data], dtype=np.float32)
                norms = np.linalg.norm(arr, axis=1, keepdims=True)
                norms = np.where(norms > 0, norms, 1.0)
                return (arr / norms).astype(np.float16)
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(2.0 * (attempt + 1))
    raise RuntimeError(f"batch failed after {max_retries} attempts: {last}")


def write_new_matrix(output: Path, matrix: np.ndarray) -> None:
    temporary = output.with_suffix(output.suffix + ".tmp")
    with temporary.open("xb") as stream:
        np.save(stream, matrix)
    # Linking is atomic and fails if another writer has already created output.
    os.link(temporary, output)
    temporary.unlink()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--split", type=int, required=True)
    ap.add_argument("--embed-url", required=True)
    ap.add_argument("--embed-model", default=EMBED_MODEL)
    ap.add_argument("--batch-size", type=int, default=8)
    args = ap.parse_args()

    if args.out.exists() or args.out.is_symlink():
        raise SystemExit("Output already exists; refusing overwrite")
    if args.split < 0 or args.batch_size < 1:
        raise SystemExit("Split and batch size must be valid")
    base = np.load(args.baseline)
    print(f"[基线] {args.baseline.name} shape={base.shape} dtype={base.dtype}", flush=True)
    dim = base.shape[1]
    if args.split > base.shape[0]:
        raise SystemExit(f"--split {args.split} 超出基线行数 {base.shape[0]}")

    conn = sqlite3.connect(str(args.db))
    rows = conn.execute(
        "SELECT row_idx, has_vec, COALESCE(display_name,''), COALESCE(heading_path,''), text "
        "FROM chunks WHERE row_idx >= ? ORDER BY row_idx ASC",
        (args.split,),
    ).fetchall()
    conn.close()
    print(f"[新增] row_idx >= {args.split} 共 {len(rows)} 条", flush=True)
    if not rows:
        raise SystemExit("无新增 chunks，无需补算")

    total_chunks = conn_total = sqlite3.connect(str(args.db)).execute(
        "SELECT COUNT(*) FROM chunks"
    ).fetchone()[0]
    print(f"[校验] corpus chunks 总数={total_chunks}，期望 {args.split + len(rows)}", flush=True)
    if total_chunks != args.split + len(rows):
        raise SystemExit("chunks 总数与 split+新增数不符，请检查 row_idx 连续性")

    vec_chunks = [r for r in rows if int(r[1] or 0) == 1]
    print(f"[分流] 需编码 {len(vec_chunks)} 条，零向量占位 {len(rows) - len(vec_chunks)} 条", flush=True)

    new_vecs: dict[int, np.ndarray] = {}
    bs = args.batch_size
    for i in range(0, len(vec_chunks), bs):
        batch = vec_chunks[i : i + bs]
        texts = [f"{r[2]} {r[3]} {r[4]}".strip() for r in batch]
        arr = embed_batch(texts, url=args.embed_url, model=args.embed_model)
        if arr.shape[1] != dim:
            raise SystemExit(f"维度不匹配：远程返回 {arr.shape[1]}，基线 {dim}")
        for r, v in zip(batch, arr):
            new_vecs[int(r[0])] = v
        done = min(i + bs, len(vec_chunks))
        print(f"  编码进度 {done}/{len(vec_chunks)}", flush=True)

    zeros = np.zeros((1, dim), dtype=np.float16)
    pieces = [base[: args.split]]
    for row_idx, has_vec, *_ in rows:
        if int(has_vec or 0) == 1:
            pieces.append(new_vecs[row_idx].reshape(1, -1))
        else:
            pieces.append(zeros)
    out_mat = np.concatenate(pieces, axis=0)
    print(f"[结果] 拼接后 shape={out_mat.shape}", flush=True)
    if out_mat.shape[0] != total_chunks:
        raise SystemExit(f"行数不匹配：向量 {out_mat.shape[0]} vs chunks {total_chunks}")

    write_new_matrix(args.out, out_mat)
    print(f"[完成] 已写出 {args.out} ({args.out.stat().st_size} 字节)", flush=True)


if __name__ == "__main__":
    sys.exit(main())
