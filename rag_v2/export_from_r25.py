"""Export active R25 corpus, vectors, parents, and FTS5 index into portable rag_v2/data."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import jieba
import numpy as np

from rag_v2.config import Settings

PARA_ID_RE = re.compile(r"\[/body/p\[@paraId=[A-Za-z0-9]+\]\]\s*")
YEAR_RE = re.compile(r"(?<!\d)(20[12][0-9])(?!\d)")
FTS_SPECIAL_RE = re.compile(r'["\*\+\-\(\)\:\^\~\{\}\[\]\\/]')
ALNUM_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[.\-][A-Za-z0-9]+)*")


def clean_text(text: str) -> str:
    if not text:
        return ""
    cleaned = PARA_ID_RE.sub("", text)
    cleaned = cleaned.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def tokenize_for_fts(text: str) -> str:
    """Tokenize Chinese with jieba.cut_for_search while preserving raw numbers & codes."""
    if not text:
        return ""
    cleaned = clean_text(text)
    tokens: list[str] = []
    # Preserve raw alphanumeric/decimal tokens (e.g., 191.3, 3.59, MY08, 2024)
    for m in ALNUM_TOKEN_RE.finditer(cleaned):
        tok = m.group(0).lower()
        if tok:
            tokens.append(tok)
    for tok in jieba.cut_for_search(cleaned):
        t = FTS_SPECIAL_RE.sub(" ", tok).strip().lower()
        if t and not t.isspace():
            for part in t.split():
                if part:
                    tokens.append(part)
    return " ".join(tokens)


def make_rel_path(raw_path: str) -> str:
    if not raw_path:
        return ""
    norm = raw_path.replace("\\", "/")
    parts = [p for p in norm.split("/") if p and ":" not in p]
    if len(parts) >= 3:
        return "/".join(parts[-3:])
    return "/".join(parts)


def infer_doc_type(file_name: str, rel_path: str) -> str:
    text = f"{file_name} {rel_path}"
    if any(k in text for k in ("手册", "制度", "办法", "规定", "管理指南", "标准", "清单2.0")):
        return "制度手册"
    if any(k in text for k in ("任务书",)):
        return "设计任务书"
    if any(k in text for k in ("纪要", "评审会", "会议")):
        return "会议纪要"
    if any(k in text for k in ("经验总结", "复盘", "交流", "分享")):
        return "经验总结"
    if any(k in text for k in ("台账", "清单", "统计", "指标库")):
        return "台账清单"
    if any(k in text for k in ("方案", "策划", "建设方案", "讲稿")):
        return "技术方案"
    if any(k in text for k in ("总结", "述职", "计划", "通报", "督导", "评价报告")):
        return "工作总结"
    return "其他"


def infer_project_hint(file_name: str, record: dict[str, Any]) -> str:
    loc = record.get("location") or {}
    if isinstance(loc, dict) and loc.get("document_project"):
        return str(loc["document_project"]).strip()
    stem = Path(file_name).stem
    stem = re.sub(r"^(?:\d{1,2}[\.\-_\s]?)", "", stem)
    stem = re.sub(r"(?:EPC)?设计管理经验总结|设计任务书|项目|-|（.*?）|\(.*?\)", " ", stem)
    return re.sub(r"\s+", " ", stem).strip()[:80]


def infer_year_hint(file_name: str, rel_path: str) -> str:
    years = YEAR_RE.findall(f"{file_name} {rel_path}")
    return years[-1] if years else ""


def format_display_location(record: dict[str, Any]) -> tuple[str, int | None]:
    if record.get("display_location"):
        loc = record.get("location") or {}
        page = loc.get("page") if isinstance(loc, dict) else None
        return str(record["display_location"]), int(page) if isinstance(page, int) else None
    loc = record.get("location") or {}
    heading = str(record.get("heading_path") or "").strip()
    if isinstance(loc, dict):
        page = loc.get("page")
        table = loc.get("table")
        row = loc.get("row")
        parts = []
        if heading:
            parts.append(heading)
        if page and f"Page {page}" not in heading and f"第{page}页" not in heading:
            parts.append(f"第{page}页")
        if table is not None and row is not None:
            parts.append(f"表{table}第{row}行")
        elif table is not None:
            parts.append(f"表{table}")
        return (" · ".join(parts) or "正文"), (int(page) if isinstance(page, int) else None)
    return (heading or "正文"), None


def export_corpus(settings: Settings | None = None) -> dict[str, Any]:
    started = time.perf_counter()
    settings = settings or Settings.load()
    settings.data_dir.mkdir(parents=False, exist_ok=False)
    settings.ensure_dirs()
    repo_root = settings.repo_root
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from app.retrieval import institution_canonical, project_range_rules, work_summary_dedup
    from app.retrieval.named_source_scope import path_key
    from app.retrieval.unified_candidate import UnifiedCandidate

    package = repo_root / "evaluation/platform_490_quality_20261024/candidate_compatibility_01"
    home = package / "platform_trial_01"
    spec = json.loads((home / "prepared.json").read_text(encoding="utf-8-sig"))

    project_range_rules.configure(spec.get("project_range_manifest"), spec["candidate_hash"])
    work_summary_dedup.MANIFEST_PATH = spec.get("work_summary_dedup_manifest")
    institution_canonical.MANIFEST_PATH = spec.get("institution_canonical_manifest")

    candidate = UnifiedCandidate(
        package / "index",
        encoder=None,
        reranker=None,
        personnel_folder=package / "personnel",
        quality_folder=package / "quality",
        scalar_links=json.loads((repo_root / "evaluation/platform_closeout_20261022/source_scopes.json").read_text(encoding="utf-8")),
        text_cleanup_folder=spec.get("text_cleanup_folder"),
        paragraph_repair_folder=spec.get("paragraph_repair_folder"),
        native_table_folder=spec.get("native_table_folder"),
        flowchart_folder=spec.get("flowchart_folder"),
        additional_paragraph_folder=spec.get("additional_paragraph_folder"),
        reviewed_table_folder=spec.get("reviewed_table_folder"),
        flow_relations_folder=spec.get("flow_relations_folder"),
        input_quality_folder=spec.get("input_quality_folder"),
        retrieval_policy=spec.get("retrieval_policy"),
        native_heading_folder=spec.get("native_heading_folder"),
        body_admissions_folder=spec.get("body_admissions_folder"),
        screening_folder=spec.get("screening_folder"),
    )

    # Display name map from source_processing_file if present
    display_names: dict[str, str] = {}
    if spec.get("source_processing_file") and Path(spec["source_processing_file"]).exists():
        sp = json.loads(Path(spec["source_processing_file"]).read_text(encoding="utf-8-sig"))
        for item in sp.get("items", []):
            if item.get("source_id") and item.get("display_name"):
                display_names[item["source_id"]] = item["display_name"]

    # Collect active chunks
    active_rows: list[tuple[dict[str, Any], np.ndarray | None]] = []
    seen_eids: set[str] = set()
    for idx, rec in enumerate(candidate.records):
        eid = rec["evidence_id"]
        if eid in seen_eids:
            continue
        if eid in candidate.quality_exclusions:
            continue
        if path_key(rec["source_path"]) in candidate.reference_only:
            continue
        txt = clean_text(rec.get("text") or "")
        if not txt:
            continue
        seen_eids.add(eid)
        vec = candidate.vectors[idx] if idx < len(candidate.vectors) else None
        active_rows.append((rec, vec))

    # Build parents dictionary
    parents_map: dict[str, tuple[str, str, str]] = {}
    for pid, pdata in (candidate.encoding_parents or {}).items():
        if isinstance(pdata, dict):
            ptxt = clean_text(pdata.get("text") or "")
            if ptxt:
                parents_map[str(pid)] = (
                    str(pdata.get("source_id") or ""),
                    str(pdata.get("heading_path") or ""),
                    ptxt,
                )

    sections_path = package / "index" / "sections.json"
    if sections_path.exists():
        for sec in json.loads(sections_path.read_text(encoding="utf-8-sig")):
            sid_sec = sec.get("section_id")
            stxt = clean_text(sec.get("text") or "")
            if sid_sec and stxt:
                parents_map.setdefault(
                    f"sec:{sid_sec}",
                    ("", str(sec.get("heading_path") or sec.get("title") or ""), stxt),
                )

    # Reconstruct full tables by (source_id, table_id)
    table_groups: dict[tuple[str, str], list[tuple[int, str, str]]] = defaultdict(list)
    for idx_in_active, (rec, _) in enumerate(active_rows):
        tid = rec.get("table_id")
        if tid:
            ord_val = int(rec.get("ordinal") or idx_in_active)
            table_groups[(rec["source_id"], str(tid))].append(
                (ord_val, str(rec.get("heading_path") or ""), clean_text(rec.get("text") or ""))
            )
    for (src_id, tid), items in table_groups.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: x[0])
        joined = "\n".join(x[2] for x in items)
        if len(joined) <= 8000:
            parents_map[f"tbl:{src_id}:{tid}"] = (src_id, items[0][1], joined)

    # Aggregate document metadata
    docs_meta: dict[str, dict[str, Any]] = {}
    for rec, _ in active_rows:
        src_id = rec["source_id"]
        if src_id not in docs_meta:
            fname = rec.get("file_name") or Path(rec["source_path"]).name
            dname = display_names.get(src_id) or fname
            rel_path = make_rel_path(rec.get("source_path") or fname)
            docs_meta[src_id] = {
                "source_id": src_id,
                "document_id": rec.get("document_id") or "",
                "file_name": fname,
                "display_name": dname,
                "file_type": rec.get("file_type") or Path(fname).suffix.lower(),
                "rel_path": rel_path,
                "original_path_hint": make_rel_path(
                    (candidate.documents.get(rec.get("document_id"), {}).get("source_lineage") or {}).get("original_source")
                    or rel_path
                ),
                "source_version": rec.get("source_version") or "",
                "doc_type": infer_doc_type(fname, rel_path),
                "project_hint": infer_project_hint(fname, rec),
                "year_hint": infer_year_hint(fname, rel_path),
                "chunk_count": 0,
            }
        docs_meta[src_id]["chunk_count"] += 1

    # Stage both outputs in the new directory; a failed export may leave that directory incomplete.
    tmp_db = settings.corpus_db_path.with_suffix(".sqlite.tmp")
    tmp_npy = settings.embeddings_path.with_suffix(".npy.tmp")
    if tmp_db.exists() or tmp_db.is_symlink() or tmp_npy.exists() or tmp_npy.is_symlink():
        raise FileExistsError('Export staging files already exist')

    n_rows = len(active_rows)
    emb_matrix = np.zeros((n_rows, 1024), dtype=np.float16)

    conn = sqlite3.connect(str(tmp_db))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(
        """
        CREATE TABLE documents (
            source_id TEXT PRIMARY KEY,
            document_id TEXT,
            file_name TEXT NOT NULL,
            display_name TEXT NOT NULL,
            file_type TEXT,
            rel_path TEXT,
            original_path_hint TEXT,
            source_version TEXT,
            doc_type TEXT,
            project_hint TEXT,
            year_hint TEXT,
            chunk_count INTEGER DEFAULT 0
        );
        CREATE TABLE chunks (
            row_idx INTEGER PRIMARY KEY,
            evidence_id TEXT UNIQUE NOT NULL,
            source_id TEXT NOT NULL,
            document_id TEXT,
            file_name TEXT NOT NULL,
            display_name TEXT NOT NULL,
            heading_path TEXT,
            section_id TEXT,
            parent_id TEXT,
            table_id TEXT,
            chunk_kind TEXT,
            text TEXT NOT NULL,
            display_location TEXT,
            page_num INTEGER,
            location_json TEXT,
            ordinal INTEGER,
            has_vec INTEGER DEFAULT 1
        );
        CREATE TABLE parents (
            parent_id TEXT PRIMARY KEY,
            source_id TEXT,
            heading_path TEXT,
            text TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            row_idx UNINDEXED,
            title_tokens,
            heading_tokens,
            body_tokens,
            tokenize='unicode61'
        );
        CREATE INDEX idx_chunks_source ON chunks(source_id, ordinal);
        CREATE INDEX idx_chunks_table ON chunks(source_id, table_id);
        """
    )

    conn.executemany(
        """
        INSERT INTO documents (
            source_id, document_id, file_name, display_name, file_type,
            rel_path, original_path_hint, source_version, doc_type,
            project_hint, year_hint, chunk_count
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                d["source_id"], d["document_id"], d["file_name"], d["display_name"],
                d["file_type"], d["rel_path"], d["original_path_hint"], d["source_version"],
                d["doc_type"], d["project_hint"], d["year_hint"], d["chunk_count"],
            )
            for d in docs_meta.values()
        ],
    )

    conn.executemany(
        "INSERT INTO parents (parent_id, source_id, heading_path, text) VALUES (?, ?, ?, ?)",
        [(pid, src_id, hp, txt) for pid, (src_id, hp, txt) in parents_map.items()],
    )

    chunk_batch: list[tuple[Any, ...]] = []
    fts_batch: list[tuple[Any, ...]] = []

    for row_idx, (rec, vec) in enumerate(active_rows):
        src_id = rec["source_id"]
        dmeta = docs_meta[src_id]
        txt = clean_text(rec.get("text") or "")
        hp = str(rec.get("heading_path") or rec.get("section_path") or "").strip()
        disp_loc, page_num = format_display_location(rec)
        loc = rec.get("location")
        loc_json = json.dumps(loc, ensure_ascii=False) if loc is not None else "{}"
        parent_id = rec.get("parent_chunk_id") or rec.get("encoding_parent_id")
        if parent_id == "None":
            parent_id = None
        if not parent_id and rec.get("section_id") and f"sec:{rec['section_id']}" in parents_map:
            parent_id = f"sec:{rec['section_id']}"

        has_vec = 0
        if vec is not None:
            v = np.asarray(vec, dtype=np.float32)
            norm = float(np.linalg.norm(v))
            if norm > 0 and np.isfinite(v).all():
                emb_matrix[row_idx] = (v / norm).astype(np.float16)
                has_vec = 1

        ord_raw = rec.get("ordinal")
        try:
            ordinal = int(ord_raw) if ord_raw is not None else row_idx
        except (TypeError, ValueError):
            ordinal = row_idx

        chunk_kind = "table" if rec.get("table_id") or rec.get("reviewed_table_row") else "prose"
        chunk_batch.append(
            (
                row_idx,
                rec["evidence_id"],
                src_id,
                rec.get("document_id") or "",
                dmeta["file_name"],
                dmeta["display_name"],
                hp,
                str(rec.get("section_id") or ""),
                str(parent_id) if parent_id else None,
                str(rec.get("table_id") or "") if rec.get("table_id") else None,
                chunk_kind,
                txt,
                disp_loc,
                page_num,
                loc_json,
                ordinal,
                has_vec,
            )
        )
        fts_batch.append(
            (
                row_idx,
                tokenize_for_fts(f"{dmeta['file_name']} {dmeta['display_name']} {dmeta['project_hint']}"),
                tokenize_for_fts(hp),
                tokenize_for_fts(txt),
            )
        )

        if len(chunk_batch) >= 2000:
            conn.executemany(
                """
                INSERT INTO chunks (
                    row_idx, evidence_id, source_id, document_id, file_name, display_name,
                    heading_path, section_id, parent_id, table_id, chunk_kind, text,
                    display_location, page_num, location_json, ordinal, has_vec
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                chunk_batch,
            )
            conn.executemany(
                "INSERT INTO chunks_fts (row_idx, title_tokens, heading_tokens, body_tokens) VALUES (?, ?, ?, ?)",
                fts_batch,
            )
            chunk_batch.clear()
            fts_batch.clear()

    if chunk_batch:
        conn.executemany(
            """
            INSERT INTO chunks (
                row_idx, evidence_id, source_id, document_id, file_name, display_name,
                heading_path, section_id, parent_id, table_id, chunk_kind, text,
                display_location, page_num, location_json, ordinal, has_vec
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            chunk_batch,
        )
        conn.executemany(
            "INSERT INTO chunks_fts (row_idx, title_tokens, heading_tokens, body_tokens) VALUES (?, ?, ?, ?)",
            fts_batch,
        )

    conn.commit()
    checkpoint = conn.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
    if checkpoint and checkpoint[0] != 0:
        conn.close()
        raise RuntimeError('Export database checkpoint did not complete')
    conn.close()

    with tmp_npy.open("xb") as f:
        np.save(f, emb_matrix)

    os.link(tmp_db, settings.corpus_db_path)
    os.link(tmp_npy, settings.embeddings_path)
    tmp_db.unlink()
    tmp_npy.unlink()

    manifest = {
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source_candidate_hash": candidate.candidate_hash,
        "documents": len(docs_meta),
        "chunks": n_rows,
        "parents": len(parents_map),
        "embeddings_shape": list(emb_matrix.shape),
        "embeddings_dtype": str(emb_matrix.dtype),
        "elapsed_seconds": round(time.perf_counter() - started, 2),
        "db_sha256": hashlib.sha256(settings.corpus_db_path.read_bytes()).hexdigest(),
    }
    with settings.export_manifest_path.open('x', encoding='utf-8') as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description='Export to a new isolated directory; existing data is never replaced.')
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    result = export_corpus(Settings.load(data_dir=args.output_dir))
    print(json.dumps(result, ensure_ascii=False, indent=2))
