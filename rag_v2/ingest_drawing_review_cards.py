"""Administrative workflow using approved local inputs."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import tempfile
import uuid
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.private_project_markers import required_project_marker as _private_value
from rag_v2.private_inputs import configured_path

from rag_v2.config import Settings  # noqa: E402
from rag_v2.export_from_r25 import tokenize_for_fts  # noqa: E402
from rag_v2.ingest import parse_file_to_chunks  # noqa: E402
from rag_v2.models_local import LocalModelManager  # noqa: E402

WIKI_DIR = configured_path('RAG_V2_REVIEW_WIKI_DIR')
REL_PREFIX = "wiki/09_图纸审查风险库"
EXPECTED_BASE_CHUNKS = int(_private_value('m0080'))


def split_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    if not raw.startswith("---"):
        return {}, raw
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}, raw
    meta: dict[str, str] = {}
    for line in parts[1].splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, parts[2].lstrip("\n")


def build_targets(cards_dir: Path) -> list[Path]:
    cards = sorted(cards_dir.glob("PL*_图审风险预判卡.md"))
    idx = cards_dir / "INDEX.md"
    if len(cards) != int(_private_value('m0078')):
        raise SystemExit(f"卡片数量与基线不符：{len(cards)}")
    if not idx.exists():
        raise SystemExit("INDEX.md 缺失")
    return cards + [idx]


def main() -> None:
    parser = argparse.ArgumentParser(description="Append-only ingest for drawing review cards.")
    parser.add_argument("--cards-dir", type=Path, default=WIKI_DIR)
    parser.add_argument("--allow-any-base", action="store_true")
    args = parser.parse_args()
    if args.allow_any_base:
        raise SystemExit("Alternate baselines are disabled pending safe database/vector validation")

    settings = Settings.load()
    db_path = settings.corpus_db_path
    npy_path = settings.embeddings_path

    targets = build_targets(args.cards_dir)

    # ---------- 前置校验 ----------
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    base_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    base_max = conn.execute("SELECT COALESCE(MAX(row_idx), -1) FROM chunks").fetchone()[0]
    base_emb = np.load(npy_path, mmap_mode="r").shape[0]
    print(f"[前置] chunks={base_chunks} max_row_idx={base_max} embeddings_rows={base_emb}")
    if not args.allow_any_base and base_chunks != EXPECTED_BASE_CHUNKS:
        raise SystemExit(f"前置校验失败：chunks={base_chunks} 期望 {EXPECTED_BASE_CHUNKS}")
    if base_emb != base_chunks:
        raise SystemExit(f"前置校验失败：向量行数 {base_emb} != chunks {base_chunks}")

    # ---------- 解析 + 切片 ----------
    plans: list[dict] = []
    for p in targets:
        raw = p.read_text(encoding="utf-8")
        meta, body = split_frontmatter(raw)
        sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        tmpdir = Path(tempfile.mkdtemp())
        tmp = tmpdir / p.name
        tmp.write_text(body, encoding="utf-8")
        chunks = parse_file_to_chunks(tmp)
        if not chunks:
            raise SystemExit(f"切片为空：{p.name}")
        is_index = p.name == "INDEX.md"
        pl = meta.get("product_line", "")
        plans.append(
            {
                "path": p,
                "file_name": p.name,
                "meta": meta,
                "sha": sha,
                "chunks": chunks,
                "source_id": "SRC_DRW" + sha[:16].upper(),
                "document_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{p.name}:{sha}")),
                "doc_type": "图审风险索引" if is_index else "图审风险预判卡",
                "product_line": pl,
                "project_hint": "图纸审查风险库",
                "year_hint": meta.get("year_hint", "2026"),
                "tag_reason": (
                    "图审风险库索引卡，产品线=多产品线上位索引（图审口径编号）"
                    if is_index
                    else f"图审风险库产品线卡，产品线取自卡片 frontmatter（图审口径编号 {pl}）"
                ),
            }
        )

    total_new = sum(len(x["chunks"]) for x in plans)
    print(f"[计划] 文档 {len(plans)} 份，新增 chunk {total_new} 条，"
          f"row_idx 将从 {base_max + 1} 到 {base_max + total_new}")

    # ---------- 幂等检查 ----------
    existing = {
        r[0] for r in conn.execute(
            "SELECT source_id FROM documents WHERE source_id LIKE 'SRC_DRW%'"
        ).fetchall()
    }
    todo = [x for x in plans if x["source_id"] not in existing]
    if not todo:
        print("[跳过] 全部 9 卡 + INDEX 已入库，无新增。")
        conn.close()
        return
    if len(todo) != len(plans):
        print(f"[幂等] {len(plans) - len(todo)} 份已存在，仅处理剩余 {len(todo)} 份")

    # ---------- 向量化 ----------
    print("[向量] 加载 bge-m3 并编码 ...")
    models = LocalModelManager(settings)
    texts = [c["text"] for x in todo for c in x["chunks"]]
    vecs = models.embed_documents(texts, max_length=1024)
    if len(vecs) != len(texts):
        raise SystemExit(f"向量数 {len(vecs)} != 文本数 {len(texts)}")
    new_mat = np.stack([np.asarray(v, dtype=np.float16) for v in vecs], axis=0)
    print(f"[向量] 完成 shape={new_mat.shape} dtype={new_mat.dtype}")

    # ---------- 写库（事务） ----------
    row_idx = base_max + 1
    written_chunks = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        for x in todo:
            off0 = 0
            n = len(x["chunks"])
            conn.execute(
                "INSERT INTO documents (source_id, document_id, file_name, display_name, file_type, "
                "rel_path, original_path_hint, source_version, doc_type, project_hint, year_hint, "
                "chunk_count, product_line, product_lines_json, management_domain, tag_confidence, "
                "tag_reason, asset_scope, is_active, exclude_reason, effective_status) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    x["source_id"], x["document_id"], x["file_name"], x["file_name"], ".md",
                    f"{REL_PREFIX}/{x['file_name']}", f"{REL_PREFIX}/{x['file_name']}", x["sha"],
                    x["doc_type"], x["project_hint"], x["year_hint"], n,
                    x["product_line"],
                    json.dumps([x["product_line"]] if x["product_line"] else [], ensure_ascii=False),
                    "设计管理", "高", x["tag_reason"], "产品线资料", 1, "", "现行有效",
                ),
            )
            chunk_rows = []
            fts_rows = []
            for c in x["chunks"]:
                eid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{x['source_id']}:{off0}"))
                disp = c["heading_path"] or "正文"
                chunk_rows.append(
                    (
                        row_idx, eid, x["source_id"], x["document_id"], x["file_name"], x["file_name"],
                        c["heading_path"], "", None, None, c["kind"], c["text"], disp, None,
                        json.dumps({"wiki": True, "path": f"{REL_PREFIX}/{x['file_name']}"}, ensure_ascii=False),
                        off0, 1,
                    )
                )
                fts_rows.append(
                    (
                        row_idx,
                        tokenize_for_fts(f"{x['file_name']} {x['project_hint']} {x['product_line']}"),
                        tokenize_for_fts(c["heading_path"]),
                        tokenize_for_fts(c["text"]),
                    )
                )
                row_idx += 1
                off0 += 1
            conn.executemany(
                "INSERT INTO chunks (row_idx, evidence_id, source_id, document_id, file_name, display_name, "
                "heading_path, section_id, parent_id, table_id, chunk_kind, text, display_location, page_num, "
                "location_json, ordinal, has_vec) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                chunk_rows,
            )
            conn.executemany(
                "INSERT INTO chunks_fts (row_idx, title_tokens, heading_tokens, body_tokens) VALUES (?,?,?,?)",
                fts_rows,
            )
            written_chunks += n
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    # ---------- 向量追加（原子替换） ----------
    old_mat = np.load(npy_path)
    if old_mat.shape[0] != EXPECTED_BASE_CHUNKS:
        raise SystemExit(f"[中止] DB 已写入但向量基线异常 {old_mat.shape}，请从备份恢复。")
    combined = np.concatenate([old_mat, new_mat], axis=0)
    tmp_npy = npy_path.with_suffix(".npy.tmp")
    with tmp_npy.open("wb") as f:
        np.save(f, combined)
    tmp_npy.replace(npy_path)
    print(f"[向量] 追加完成 -> {combined.shape}")

    # ---------- 事后校验 ----------
    conn = sqlite3.connect(str(db_path))
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    n_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    n_fts = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
    n_emb = np.load(npy_path, mmap_mode="r").shape[0]
    min_old = conn.execute("SELECT MIN(row_idx) FROM chunks").fetchone()[0]
    max_row = conn.execute("SELECT MAX(row_idx) FROM chunks").fetchone()[0]
    gap = conn.execute(
        "SELECT COUNT(*) FROM (SELECT row_idx FROM chunks ORDER BY row_idx) c "
        "JOIN (SELECT 0 AS x) ON 1=1 WHERE 0=1"
    ).fetchone()[0]
    # 行号连续性检查
    rows = conn.execute("SELECT row_idx FROM chunks ORDER BY row_idx").fetchall()
    contiguous = all(r[0] == i for i, r in enumerate(rows))
    conn.close()

    print("\n===== 入库结果 =====")
    print(f"documents : {n_docs}  (+{len(todo)})")
    print(f"chunks    : {n_chunks}  (+{written_chunks})   min_row_idx={min_old} max_row_idx={max_row}")
    print(f"chunks_fts: {n_fts}")
    print(f"embeddings: {n_emb}")
    print(f"行号连续  : {contiguous}")
    print(f"三方对齐  : {n_chunks == n_fts == n_emb}")
    if not (n_chunks == n_fts == n_emb and contiguous and min_old == 0):
        raise SystemExit("[失败] 对齐校验未通过")


if __name__ == "__main__":
    main()
