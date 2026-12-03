"""Two-phase, resumable GPU ingestion for cleaned Technical Management .md ZIP packages.

Phase 1 (--prepare-only): Reads .md entries directly from ZIP, strips placeholder boilerplate,
re-masks any remaining 11-digit phones, auto-tags product_line / asset_scope, chunks by heading,
and computes embeddings via LocalModelManager (e.g., remote GPU 4096-dim) into --work-dir.

Phase 2 (--commit): Stages embeddings before appending records. Database and vector replacement
are separate operations; a final replacement failure requires recovery from backup.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import uuid
import zipfile
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rag_v2.config import Settings  # noqa: E402
from rag_v2.export_from_r25 import tokenize_for_fts  # noqa: E402
from rag_v2.models_local import LocalModelManager  # noqa: E402
from rag_v2.tag_product_lines import NON_PL_KEYWORDS, _match_product_lines  # noqa: E402

PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
PLACEHOLDER_RE = re.compile(r"(?m)^>?\s*【?图片型占位说明】?[^\n]*\n?")
YAML_FM_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)

MAX_CHUNKS_PER_DOC = 60
CHUNK_SIZE = 900
CHUNK_OVERLAP = 120


def parse_yaml_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    m = YAML_FM_RE.match(raw)
    if not m:
        return {}, raw
    meta: dict[str, str] = {}
    for ln in m.group(1).splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#") or ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        v = v.strip().strip('"').strip("'")
        meta[k.strip()] = v
    return meta, raw[m.end() :]


def infer_tech_doc_type(topic: str, title: str) -> str:
    txt = f"{topic} {title}"
    if any(k in txt for k in ("制度", "规定", "办法", "专委会", "工作流程")):
        return "制度手册"
    if any(k in txt for k in ("台账", "清单", "统计表")):
        return "台账清单"
    if any(k in txt for k in ("施组", "方案", "比选", "危大", "深化设计", "攻关")):
        return "技术方案"
    if any(k in txt for k in ("总结", "汇报", "亮点", "示范", "复盘")):
        return "经验总结"
    if any(k in txt for k in ("培训", "交底", "课件", "考试")):
        return "培训资料"
    if any(k in txt for k in ("检查", "履约", "整改", "审核", "验收", "不合格")):
        return "检查记录"
    return "技术资料"


def infer_tech_scope_and_pl(topic: str, title: str, body_head: str) -> tuple[str, str, list[str]]:
    meta_txt = f"{topic} | {title}"
    hits = _match_product_lines(meta_txt)
    if hits:
        pls = [pl for pl, _ in hits]
        return "产品线资料", pls[0], pls

    non_pl_topics = (
        "1_制度建设", "2_成立技术管理序列专业委员会", "3_技术序列专委会运行机制",
        "7_人员配置", "8_团队建设", "9_工作流程", "10_技术培训计划", "11_技术交流及培训",
        "15_资源储备", "25_资料管理",
    )
    if any(topic.startswith(t) for t in non_pl_topics) or any(k in meta_txt for k in NON_PL_KEYWORDS):
        return "非产品线(制度/报告/通用)", "", []

    body_hits = _match_product_lines(body_head[:1500])
    strong = [(pl, kws) for pl, kws in body_hits if len(kws) >= 2 or len(kws[0]) >= 3]
    if strong:
        pls = [pl for pl, _ in strong]
        return "产品线资料", pls[0], pls

    return "非产品线(制度/报告/通用)", "", []


def chunk_markdown(body: str, title: str) -> list[dict[str, str]]:
    """Split Markdown by headings into <=900-char chunks with 120-char overlap."""
    sections: list[tuple[str, str]] = []
    cur_heading = title
    cur_lines: list[str] = []

    for ln in body.splitlines():
        hm = re.match(r"^(#{1,4})\s+(.+)$", ln.strip())
        if hm:
            text_sec = "\n".join(cur_lines).strip()
            if text_sec:
                sections.append((cur_heading, text_sec))
            cur_heading = hm.group(2).strip()[:80]
            cur_lines = []
        else:
            cur_lines.append(ln)
    tail = "\n".join(cur_lines).strip()
    if tail:
        sections.append((cur_heading, tail))

    chunks: list[dict[str, str]] = []
    for heading, sec_text in sections:
        if len(sec_text) <= CHUNK_SIZE:
            if len(sec_text) >= 20:
                chunks.append({"heading": heading, "text": sec_text})
        else:
            start = 0
            while start < len(sec_text):
                end = min(len(sec_text), start + CHUNK_SIZE)
                piece = sec_text[start:end].strip()
                if len(piece) >= 20:
                    chunks.append({"heading": heading, "text": piece})
                if end >= len(sec_text):
                    break
                start = max(start + 1, end - CHUNK_OVERLAP)
                if len(chunks) >= MAX_CHUNKS_PER_DOC:
                    break
        if len(chunks) >= MAX_CHUNKS_PER_DOC:
            break
    return chunks


def prepare(zip_path: Path, db_path: Path, work_dir: Path, batch_size: int = 32) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    docs_jl = work_dir / "staged_docs.jsonl"
    chunks_jl = work_dir / "staged_chunks.jsonl"
    vecs_npy = work_dir / "staged_vecs.f16.npy"

    # Existing source_ids in target DB
    conn = sqlite3.connect(str(db_path))
    existing_sids = {r[0] for r in conn.execute("SELECT source_id FROM documents").fetchall()}
    conn.close()

    # Resume support
    done_sids: set[str] = set()
    staged_docs: list[dict[str, Any]] = []
    staged_chunks: list[dict[str, Any]] = []
    vec_batches: list[np.ndarray] = []

    if docs_jl.exists() and chunks_jl.exists() and vecs_npy.exists():
        staged_docs = [json.loads(l) for l in docs_jl.open(encoding="utf-8") if l.strip()]
        staged_chunks = [json.loads(l) for l in chunks_jl.open(encoding="utf-8") if l.strip()]
        existing_vecs = np.load(vecs_npy)
        if len(staged_chunks) == existing_vecs.shape[0]:
            done_sids = {d["source_id"] for d in staged_docs}
            vec_batches.append(existing_vecs)
            print(f"[RESUME] Loaded {len(staged_docs)} docs, {len(staged_chunks)} chunks from checkpoint.")

    settings = Settings.load()
    models = LocalModelManager(settings)

    pending_docs: list[dict[str, Any]] = []
    pending_chunks: list[dict[str, Any]] = []
    skipped_short = 0
    skipped_existing = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        md_entries = sorted(
            n for n in zf.namelist()
            if n.startswith("tech_md_ready/") and n.endswith(".md")
        )
        print(f"[SCAN] Found {len(md_entries)} .md entries in {zip_path.name}")
        for entry in md_entries:
            raw = zf.read(entry).decode("utf-8", errors="replace")
            meta, body = parse_yaml_frontmatter(raw)
            body = PLACEHOLDER_RE.sub("", body).strip()
            body = PHONE_RE.sub("[手机号已脱敏]", body)
            if len(body) < 150:
                skipped_short += 1
                continue

            sha = meta.get("source_sha256") or hashlib.sha256(raw.encode("utf-8")).hexdigest()
            src_id = "SRC_TECH_" + sha[:20]
            if src_id in existing_sids or src_id in done_sids:
                skipped_existing += 1
                continue

            rel_sub = entry[len("tech_md_ready/"):]
            topic = meta.get("business_topic") or (rel_sub.split("/")[0] if "/" in rel_sub else "技术管理")
            title = (meta.get("title") or Path(entry).stem).strip()
            doc_chunks = chunk_markdown(body, title)
            if not doc_chunks:
                skipped_short += 1
                continue

            scope, pl, pls = infer_tech_scope_and_pl(topic, title, body[:1500])
            dtype = infer_tech_doc_type(topic, title)
            doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{src_id}:{rel_sub}"))
            year_hint = (meta.get("year_hint") or "").strip()
            eff_status = (meta.get("effective_status") or "待核").strip()
            fname = Path(entry).name
            rel_path = f"02_技术管理/{rel_sub}"

            pending_docs.append({
                "source_id": src_id,
                "document_id": doc_id,
                "file_name": fname,
                "display_name": f"[{topic}] {title}" if len(title) <= 6 else title,
                "file_type": ".md",
                "rel_path": rel_path,
                "original_path_hint": meta.get("source_file") or rel_path,
                "source_version": sha,
                "doc_type": dtype,
                "project_hint": topic,
                "year_hint": year_hint,
                "chunk_count": len(doc_chunks),
                "asset_scope": scope,
                "product_line": pl,
                "product_lines_json": json.dumps(pls, ensure_ascii=False),
                "management_domain": "技术管理",
                "tag_confidence": "自动入库",
                "tag_reason": f"技术板块清洗MD({topic})",
                "is_active": 1,
                "exclude_reason": "",
                "effective_status": eff_status,
            })
            for idx_c, ch in enumerate(doc_chunks):
                pending_chunks.append({
                    "source_id": src_id,
                    "document_id": doc_id,
                    "file_name": fname,
                    "display_name": title,
                    "heading_path": ch["heading"],
                    "text": ch["text"],
                    "ordinal": idx_c,
                    "project_hint": topic,
                })

    print(
        f"[PLAN] new_docs={len(pending_docs)}, new_chunks={len(pending_chunks)}, "
        f"skipped_short={skipped_short}, skipped_existing={skipped_existing}"
    )
    if not pending_chunks:
        print("[DONE] Nothing new to embed.")
        return

    # Embed in batches with checkpointing every 10 batches
    doc_by_sid = {d["source_id"]: d for d in pending_docs}
    embedded_sids: set[str] = set()

    def _save_checkpoint() -> None:
        all_mat = np.concatenate(vec_batches, axis=0).astype(np.float16) if vec_batches else np.zeros((0, 4096), dtype=np.float16)
        tmp_npy = work_dir / "staged_vecs.tmp.npy"
        with tmp_npy.open("wb") as f:
            np.save(f, all_mat)
        tmp_npy.replace(vecs_npy)
        with docs_jl.open("w", encoding="utf-8") as f:
            for d in staged_docs:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
        with chunks_jl.open("w", encoding="utf-8") as f:
            for c in staged_chunks:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")

    total = len(pending_chunks)
    for start in range(0, total, batch_size):
        batch = pending_chunks[start : start + batch_size]
        vecs = np.asarray(
            models.embed_documents([c["text"] for c in batch], max_length=1024),
            dtype=np.float16,
        )
        vec_batches.append(vecs)
        for c in batch:
            staged_chunks.append(c)
            sid = c["source_id"]
            if sid not in embedded_sids:
                embedded_sids.add(sid)
                staged_docs.append(doc_by_sid[sid])

        done_cnt = start + len(batch)
        if done_cnt % (batch_size * 10) == 0 or done_cnt == total:
            _save_checkpoint()
            print(f"[EMBED] {done_cnt}/{total} chunks ({done_cnt * 100 / total:.1f}%) checkpointed.")

    print(f"[PREPARE_OK] staged_docs={len(staged_docs)}, staged_chunks={len(staged_chunks)}")


def commit(db_path: Path, npy_path: Path, work_dir: Path) -> None:
    docs_jl = work_dir / "staged_docs.jsonl"
    chunks_jl = work_dir / "staged_chunks.jsonl"
    vecs_npy = work_dir / "staged_vecs.f16.npy"

    staged_docs = [json.loads(l) for l in docs_jl.open(encoding="utf-8") if l.strip()]
    staged_chunks = [json.loads(l) for l in chunks_jl.open(encoding="utf-8") if l.strip()]
    new_vecs = np.load(vecs_npy)
    if len(staged_chunks) != new_vecs.shape[0]:
        raise ValueError("Staged chunks/vecs count mismatch")

    old_vecs = np.load(npy_path)
    if old_vecs.ndim != 2 or new_vecs.ndim != 2 or old_vecs.shape[1] != new_vecs.shape[1]:
        raise ValueError("Embedding dimension mismatch")

    conn = sqlite3.connect(str(db_path))
    try:
        existing_sids = {r[0] for r in conn.execute("SELECT source_id FROM documents").fetchall()}
        base_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        if base_chunks != old_vecs.shape[0]:
            raise ValueError(f"Pre-commit mismatch: chunks={base_chunks}, emb={old_vecs.shape[0]}")

        docs_to_insert = [d for d in staged_docs if d["source_id"] not in existing_sids]
        allowed_sids = {d["source_id"] for d in docs_to_insert}

        keep_indices: list[int] = []
        chunks_to_insert: list[dict[str, Any]] = []
        for idx_c, c in enumerate(staged_chunks):
            if c["source_id"] in allowed_sids:
                keep_indices.append(idx_c)
                chunks_to_insert.append(c)

        if not docs_to_insert:
            print("[COMMIT] All staged docs already committed. Nothing to do.")
            return

        new_vecs_filtered = new_vecs[keep_indices]
        combined = np.concatenate([old_vecs, new_vecs_filtered], axis=0).astype(np.float16)
        tmp_npy = npy_path.with_suffix(".npy.tmp")
        with tmp_npy.open("xb") as stream:
            np.save(stream, combined)
        max_row = conn.execute("SELECT COALESCE(MAX(row_idx), -1) FROM chunks").fetchone()[0]
        start_idx = int(max_row) + 1

        doc_cols = list(docs_to_insert[0].keys())
        placeholders = ", ".join("?" * len(doc_cols))
        conn.executemany(
            f"INSERT INTO documents ({', '.join(doc_cols)}) VALUES ({placeholders})",
            [tuple(d[k] for k in doc_cols) for d in docs_to_insert],
        )

        chunk_rows = []
        fts_rows = []
        for offset, c in enumerate(chunks_to_insert):
            ridx = start_idx + offset
            sid = c["source_id"]
            eid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{sid}:{c['ordinal']}"))
            chunk_rows.append((
                ridx, eid, sid, c["document_id"], c["file_name"], c["display_name"],
                c["heading_path"], "", None, None, "prose",
                c["text"], c["heading_path"] or "正文", None,
                json.dumps({"tech_md": True}, ensure_ascii=False), c["ordinal"], 1,
            ))
            fts_rows.append((
                ridx,
                tokenize_for_fts(f"{c['display_name']} {c['project_hint']}"),
                tokenize_for_fts(c["heading_path"]),
                tokenize_for_fts(c["text"]),
            ))

        conn.executemany(
            "INSERT INTO chunks (row_idx, evidence_id, source_id, document_id, file_name, display_name, "
            "heading_path, section_id, parent_id, table_id, chunk_kind, text, display_location, "
            "page_num, location_json, ordinal, has_vec) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            chunk_rows,
        )
        conn.executemany(
            "INSERT INTO chunks_fts (row_idx, title_tokens, heading_tokens, body_tokens) VALUES (?, ?, ?, ?)",
            fts_rows,
        )
        conn.commit()

        tmp_npy.replace(npy_path)

        final_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        final_active = conn.execute("SELECT COUNT(*) FROM documents WHERE COALESCE(is_active,1)=1").fetchone()[0]
        by_dom = conn.execute(
            "SELECT COALESCE(management_domain,'设计管理'), COUNT(*) FROM documents WHERE COALESCE(is_active,1)=1 GROUP BY 1"
        ).fetchall()
        print(f"[COMMIT_OK] added_docs={len(docs_to_insert)}, added_chunks={len(chunks_to_insert)}")
        print(f"[FINAL] emb_shape={combined.shape}, chunks={final_chunks}, active_docs={final_active}, by_domain={by_dom}")
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Two-phase GPU ingest for Technical Management MD ZIP.")
    parser.add_argument("--zip", type=Path, default=None)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--npy", type=Path, default=None)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--commit", action="store_true")
    parser.add_argument("--batch-size", type=int, default=32)
    args = parser.parse_args()

    if args.prepare_only:
        assert args.zip is not None
        prepare(args.zip, args.db, args.work_dir, batch_size=args.batch_size)
    elif args.commit:
        assert args.npy is not None
        commit(args.db, args.npy, args.work_dir)
    else:
        raise SystemExit("Specify --prepare-only or --commit")


if __name__ == "__main__":
    main()
