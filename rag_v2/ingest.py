"""Incremental document parser and indexer for admin uploads (.md/.txt/.docx/.xlsx/.pptx/.pdf)."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

import fitz
import numpy as np
import openpyxl
from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from pptx import Presentation

from rag_v2.config import Settings
from rag_v2.export_from_r25 import (
    clean_text,
    infer_doc_type,
    infer_project_hint,
    infer_year_hint,
    tokenize_for_fts,
)

_INGEST_LOCK = threading.Lock()


def _format_table_md(rows: list[list[str]]) -> str:
    clean_rows = []
    max_cols = 0
    for r in rows:
        cr = [re.sub(r"[\r\n]+", " ", str(c or "")).replace("|", r"\|").strip() for c in r]
        if any(cr):
            clean_rows.append(cr)
            max_cols = max(max_cols, len(cr))
    if not clean_rows or max_cols == 0:
        return ""
    norm = [r + [""] * (max_cols - len(r)) for r in clean_rows]
    header = "| " + " | ".join(norm[0]) + " |"
    sep = "| " + " | ".join(["---"] * max_cols) + " |"
    body = ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return "\n".join([header, sep, *body])


def parse_file_to_chunks(file_path: Path) -> list[dict[str, Any]]:
    """Parse supported document into structured chunks (heading_path, text, page_num, kind)."""
    ext = file_path.suffix.lower()
    chunks: list[dict[str, Any]] = []

    if ext in (".md", ".txt"):
        raw = file_path.read_text(encoding="utf-8", errors="replace")
        heading = file_path.stem
        buf: list[str] = []
        for line in raw.splitlines():
            m = re.match(r"^(#{1,4})\s+(.+)$", line.strip())
            if m:
                if buf:
                    txt = clean_text("\n".join(buf))
                    if txt:
                        chunks.append({"heading_path": heading, "text": txt, "page_num": None, "kind": "prose"})
                    buf.clear()
                heading = m.group(2).strip()
            else:
                buf.append(line)
        if buf:
            txt = clean_text("\n".join(buf))
            if txt:
                chunks.append({"heading_path": heading, "text": txt, "page_num": None, "kind": "prose"})

    elif ext == ".docx":
        doc = Document(str(file_path))
        heading = file_path.stem
        buf: list[str] = []
        for child in doc.element.body.iterchildren():
            if isinstance(child, CT_P):
                p = Paragraph(child, doc)
                t = p.text.strip()
                if not t:
                    continue
                sname = (p.style.name or "").lower() if p.style else ""
                if "heading" in sname or "标题" in sname:
                    if buf:
                        txt = clean_text("\n".join(buf))
                        if txt:
                            chunks.append({"heading_path": heading, "text": txt, "page_num": None, "kind": "prose"})
                        buf.clear()
                    heading = t
                else:
                    buf.append(t)
            elif isinstance(child, CT_Tbl):
                if buf:
                    txt = clean_text("\n".join(buf))
                    if txt:
                        chunks.append({"heading_path": heading, "text": txt, "page_num": None, "kind": "prose"})
                    buf.clear()
                tbl = Table(child, doc)
                rows = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
                md_tbl = _format_table_md(rows)
                if md_tbl:
                    chunks.append({"heading_path": heading, "text": md_tbl, "page_num": None, "kind": "table"})
        if buf:
            txt = clean_text("\n".join(buf))
            if txt:
                chunks.append({"heading_path": heading, "text": txt, "page_num": None, "kind": "prose"})

    elif ext == ".xlsx":
        wb = openpyxl.load_workbook(str(file_path), data_only=True, read_only=True)
        try:
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                rows = []
                for row in ws.iter_rows(values_only=True):
                    if any(v is not None and str(v).strip() != "" for v in row):
                        rows.append(["" if v is None else str(v) for v in row])
                if not rows:
                    continue
                header_row = rows[0]
                for i in range(0, len(rows), 25):
                    batch = rows[i : i + 25] if i == 0 else [header_row, *rows[i : i + 25]]
                    md_tbl = _format_table_md(batch)
                    if md_tbl:
                        chunks.append({"heading_path": f"Sheet: {sheet_name}", "text": md_tbl, "page_num": None, "kind": "table"})
        finally:
            wb.close()

    elif ext == ".pptx":
        prs = Presentation(str(file_path))
        for idx, slide in enumerate(prs.slides, 1):
            parts: list[str] = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    t = shape.text_frame.text.strip()
                    if t:
                        parts.append(t)
                if shape.has_table:
                    rows = [[cell.text.strip() for cell in row.cells] for row in shape.table.rows]
                    md_tbl = _format_table_md(rows)
                    if md_tbl:
                        parts.append(md_tbl)
            if parts:
                chunks.append({"heading_path": f"第 {idx} 页", "text": clean_text("\n\n".join(parts)), "page_num": idx, "kind": "prose"})

    elif ext == ".pdf":
        doc = fitz.open(str(file_path))
        try:
            for idx, page in enumerate(doc, 1):
                txt = clean_text(page.get_text("text"))
                if txt:
                    chunks.append({"heading_path": f"第 {idx} 页", "text": txt, "page_num": idx, "kind": "prose"})
        finally:
            doc.close()
    else:
        raise ValueError(f"暂不支持的文件格式：{ext}（支持 .md/.txt/.docx/.xlsx/.pptx/.pdf）")

    # Split oversized chunks (> 1100 chars) cleanly
    final_chunks: list[dict[str, Any]] = []
    for c in chunks:
        txt = c["text"]
        if len(txt) <= 1100:
            final_chunks.append(c)
        else:
            for start in range(0, len(txt), 900):
                part = txt[start : start + 1000].strip()
                if part:
                    final_chunks.append({**c, "text": part})
    return final_chunks


def ingest_uploaded_file(
    file_path: Path,
    *,
    settings: Settings,
    model_manager: Any,
    retriever: Any,
    management_domain: str = "设计管理",
    asset_scope: str = "",
    product_line: str = "",
    effective_status: str = "现行有效",
) -> dict[str, Any]:
    """Parse, embed, and append an uploaded file into corpus.sqlite + embeddings.f16.npy."""
    raw_bytes = file_path.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()
    parsed_chunks = parse_file_to_chunks(file_path)
    if not parsed_chunks:
        raise ValueError("未能从文件中提取出有效文本（如果是纯扫描件 PDF，请先 OCR 后上传）。")

    vecs = model_manager.embed_documents([c["text"] for c in parsed_chunks], max_length=1024)
    src_id = "SRC_UP_" + sha[:20]
    doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{file_path.name}:{sha}"))
    fname = file_path.name
    rel_path = f"uploads/{fname}"
    doc_type = infer_doc_type(fname, rel_path)
    proj_hint = infer_project_hint(fname, {})
    year_hint = infer_year_hint(fname, rel_path)
    domain_val = (management_domain or "设计管理").strip()
    pl_val = (product_line or "").strip()
    scope_val = (asset_scope or ("产品线资料" if pl_val else "非产品线(制度/报告/通用)")).strip()
    status_val = (effective_status or "现行有效").strip()

    with _INGEST_LOCK:
        conn = sqlite3.connect(str(settings.corpus_db_path), check_same_thread=False)
        try:
            existing_doc = conn.execute("SELECT source_id FROM documents WHERE source_id = ?", (src_id,)).fetchone()
            if existing_doc:
                return {"status": "ALREADY_EXISTS", "source_id": src_id, "file_name": fname, "chunks_added": 0}

            max_row = conn.execute("SELECT COALESCE(MAX(row_idx), -1) FROM chunks").fetchone()[0]
            start_idx = int(max_row) + 1

            doc_cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
            insert_cols = [
                "source_id", "document_id", "file_name", "display_name", "file_type",
                "rel_path", "original_path_hint", "source_version", "doc_type",
                "project_hint", "year_hint", "chunk_count",
            ]
            insert_vals: list[Any] = [
                src_id, doc_id, fname, fname, file_path.suffix.lower(),
                rel_path, rel_path, sha, doc_type, proj_hint, year_hint, len(parsed_chunks),
            ]
            optional_map = {
                "management_domain": domain_val,
                "asset_scope": scope_val,
                "product_line": pl_val,
                "product_lines_json": json.dumps([pl_val] if pl_val else [], ensure_ascii=False),
                "effective_status": status_val,
                "is_active": 1,
            }
            for col_name, col_val in optional_map.items():
                if col_name in doc_cols:
                    insert_cols.append(col_name)
                    insert_vals.append(col_val)

            placeholders = ", ".join("?" * len(insert_cols))
            conn.execute(
                f"INSERT INTO documents ({', '.join(insert_cols)}) VALUES ({placeholders})",
                tuple(insert_vals),
            )

            chunk_rows = []
            fts_rows = []
            for offset, (c, v) in enumerate(zip(parsed_chunks, vecs)):
                ridx = start_idx + offset
                eid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{src_id}:{offset}"))
                disp_loc = c["heading_path"] or (f"第{c['page_num']}页" if c["page_num"] else "正文")
                chunk_rows.append(
                    (
                        ridx, eid, src_id, doc_id, fname, fname,
                        c["heading_path"], "", None, None, c["kind"],
                        c["text"], disp_loc, c["page_num"],
                        json.dumps({"page": c["page_num"], "uploaded": True}, ensure_ascii=False),
                        offset, 1,
                    )
                )
                fts_rows.append(
                    (
                        ridx,
                        tokenize_for_fts(f"{fname} {proj_hint}"),
                        tokenize_for_fts(c["heading_path"]),
                        tokenize_for_fts(c["text"]),
                    )
                )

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
        finally:
            conn.close()

        # Append vectors atomically
        new_mat = np.stack([v.astype(np.float16) for v in vecs], axis=0)
        if settings.embeddings_path.exists():
            old_mat = np.load(settings.embeddings_path)
            combined = np.concatenate([old_mat, new_mat], axis=0)
        else:
            combined = new_mat
        tmp_npy = settings.embeddings_path.with_suffix(".npy.tmp")
        with tmp_npy.open("wb") as f:
            np.save(f, combined)
        tmp_npy.replace(settings.embeddings_path)

        retriever.reload()

    return {
        "status": "INGESTED",
        "source_id": src_id,
        "file_name": fname,
        "chunks_added": len(parsed_chunks),
    }
