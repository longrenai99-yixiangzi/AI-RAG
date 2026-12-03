"""Hybrid FTS5 + dense vector + soft-metadata retriever & structured context assembler."""
from __future__ import annotations

import fnmatch
import math
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jieba
import numpy as np

from rag_v2.config import Settings

EXPLICIT_FILE_RE = re.compile(r"《([^》]+)》")
YEAR_RE = re.compile(r"(?<!\d)(20[12][0-9])(?!\d)")
ALNUM_RE = re.compile(r"[A-Za-z0-9]+(?:[.\-][A-Za-z0-9]+)*")
FTS_STRIP_RE = re.compile(r'["\*\+\-\(\)\:\^\~\{\}\[\]\\/]')
PROJECT_SUFFIX_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z0-9·]{2,18}?(?:项目|二期|一期|三期|标段|产业园|训练馆|物流园|体育馆|体育场|人才公寓|公寓|国际社区|科创中心|能源站|发电厂|医院|学校|数据中心|电站|通道))"
)

STOPWORDS = {
    "什么", "哪些", "多少", "如何", "怎么", "怎样", "请问", "是否", "能否", "可以",
    "关于", "中的", "其中", "以及", "或者", "还是", "进行", "要求", "规定", "情况",
    "包括", "主要", "具体", "分别", "目前", "现在", "一下", "我们", "你们", "他们",
    "一个", "这个", "那个", "这些", "那些", "项目", "设计", "管理",
}


@dataclass(slots=True)
class QueryAnalysis:
    original: str
    intent: str
    explicit_files: list[str]
    years: list[str]
    doc_type_hints: list[str]
    project_terms: list[str]
    tokens: list[str]


@dataclass(slots=True)
class CitationItem:
    citation_id: int
    row_idx: int
    evidence_id: str
    source_id: str
    file_name: str
    display_name: str
    heading_path: str
    display_location: str
    page_num: int | None
    rel_path: str
    doc_type: str
    excerpt: str
    context_text: str
    score: float


@dataclass(slots=True)
class RetrievalResult:
    question: str
    analysis: QueryAnalysis
    citations: list[CitationItem]
    timings_ms: dict[str, float] = field(default_factory=dict)


def analyze_query(question: str) -> QueryAnalysis:
    q = (question or "").strip()
    explicit_files = [m.strip() for m in EXPLICIT_FILE_RE.findall(q) if m.strip()]
    years = YEAR_RE.findall(q)

    doc_type_hints: list[str] = []
    if any(k in q for k in ("手册", "制度", "办法", "规定", "指南", "标准", "十项关键动作", "十大关键动作", "三级四线", "激励")):
        doc_type_hints.append("制度手册")
    if any(k in q for k in ("纪要", "评审会", "会议")):
        doc_type_hints.append("会议纪要")
    if "任务书" in q:
        doc_type_hints.append("设计任务书")
    if any(k in q for k in ("台账", "清单", "统计", "指标")):
        doc_type_hints.append("台账清单")
    if any(k in q for k in ("经验", "复盘", "案例", "建议", "怎么控概", "如何做", "亮点", "做法")):
        doc_type_hints.append("经验总结")

    project_terms: list[str] = []
    q_no_book = EXPLICIT_FILE_RE.sub(" ", q)
    for m in PROJECT_SUFFIX_RE.finditer(q_no_book):
        term = m.group(1).strip()
        for prefix in ("在", "中", "的", "对", "关于", "请问"):
            if term.startswith(prefix) and len(term) > 3:
                term = term[len(prefix):]
        # strip trailing generic words to keep core entity name too
        core = re.sub(r"(?:项目|二期|一期|三期)$", "", term)
        if len(core) >= 2 and core not in project_terms and core not in STOPWORDS:
            project_terms.append(core)
        if len(term) >= 2 and term not in project_terms and term not in STOPWORDS:
            project_terms.append(term)

    if any(k in q for k in ("对比", "比较", "差异", "各项目", "哪些项目", "汇总")):
        intent = "COMPARISON_AGGREGATION"
    elif any(k in q for k in ("经验", "建议", "做法", "思路", "如何推进", "怎么优化", "典型案例")) and not explicit_files:
        intent = "EXPERIENCE_ADVICE"
    elif any(k in q for k in ("规定", "流程", "要求", "时限", "责任", "体系", "作用", "目的", "制度", "激励")):
        intent = "POLICY_PROCEDURE"
    elif explicit_files and any(k in q for k in ("要点", "总结", "主要内容", "会议", "意见", "概述")):
        intent = "SINGLE_DOC_SUMMARY"
    else:
        intent = "FACT_TABLE"

    tokens: list[str] = []
    seen_tok: set[str] = set()
    for m in ALNUM_RE.finditer(q):
        t = m.group(0).lower()
        if t and t not in seen_tok:
            seen_tok.add(t)
            tokens.append(t)
    for tok in jieba.cut_for_search(q):
        t = FTS_STRIP_RE.sub(" ", tok).strip().lower()
        for part in t.split():
            if len(part) >= 1 and part not in STOPWORDS and part not in seen_tok:
                seen_tok.add(part)
                tokens.append(part)

    return QueryAnalysis(
        original=q,
        intent=intent,
        explicit_files=explicit_files,
        years=years,
        doc_type_hints=doc_type_hints,
        project_terms=project_terms[:6],
        tokens=tokens[:32],
    )


def _build_fts_or_query(tokens: list[str]) -> str:
    safe: list[str] = []
    for t in tokens:
        cleaned = FTS_STRIP_RE.sub("", t).strip()
        if not cleaned:
            continue
        safe.append(f'"{cleaned}"')
    return " OR ".join(safe[:24])


def _matches_blacklist(doc: dict[str, Any], patterns: list[str]) -> bool:
    if not patterns:
        return False
    haystacks = (
        (doc.get("file_name") or "").lower(),
        (doc.get("display_name") or "").lower(),
        (doc.get("rel_path") or "").lower(),
        (doc.get("source_id") or "").lower(),
    )
    for raw_pat in patterns:
        pat = raw_pat.strip().lower()
        if not pat:
            continue
        if any(pat in h or fnmatch.fnmatch(h, pat) for h in haystacks):
            return True
    return False


class HybridRetriever:
    """Fast, read-only hybrid retriever backed by corpus.sqlite + float16 mmap."""

    def __init__(self, settings: Settings, model_manager: Any) -> None:
        self.settings = settings
        self.model_manager = model_manager
        self._db_path = settings.corpus_db_path
        self._emb_path = settings.embeddings_path
        self._vectors: np.ndarray | None = None
        self._has_vec_mask: np.ndarray | None = None
        self._docs: dict[str, dict[str, Any]] = {}
        self._doc_cols: set[str] = set()
        self._doc_pls: list[str] = []
        self._doc_types: list[str] = []
        self._has_active_col: bool = False
        self._has_dr_table: bool = False
        self._dr_projects: list[str] = []
        self._dr_product_lines: list[str] = []
        self._dr_local_pls: list[str] = []
        self._dr_disciplines: list[str] = []
        self.reload()

    def reload(self) -> None:
        if not self._db_path.exists():
            self._docs = {}
            self._vectors = None
            self._has_vec_mask = None
            return
        conn = self._connect()
        try:
            # Soft-delete support: only load active documents when the column exists.
            # Backward compatible: test fixture DBs without is_active load all rows.
            doc_cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
            self._doc_cols = doc_cols
            self._has_active_col = "is_active" in doc_cols
            active_clause = " WHERE COALESCE(is_active, 1) = 1" if self._has_active_col else ""
            rows = conn.execute(
                "SELECT source_id, document_id, file_name, display_name, file_type, rel_path, "
                "doc_type, project_hint, year_hint, chunk_count FROM documents" + active_clause
            ).fetchall()
            self._docs = {
                r["source_id"]: dict(r) for r in rows
            }
            self._doc_types = sorted({(d.get("doc_type") or "").strip() for d in self._docs.values() if (d.get("doc_type") or "").strip()})
            if "product_line" in doc_cols:
                self._doc_pls = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT product_line FROM documents"
                        + (active_clause + " AND " if active_clause else " WHERE ")
                        + "COALESCE(product_line, '') != ''"
                    ).fetchall()
                ]
            else:
                self._doc_pls = []
            vec_rows = conn.execute("SELECT row_idx, has_vec FROM chunks ORDER BY row_idx").fetchall()
            mask = np.zeros(len(vec_rows), dtype=bool)
            for r in vec_rows:
                if r["row_idx"] < len(mask):
                    mask[r["row_idx"]] = bool(r["has_vec"])
            self._has_vec_mask = mask
            has_dr = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='drawing_review_opinions'"
            ).fetchone()
            self._has_dr_table = bool(has_dr)
            if self._has_dr_table:
                self._dr_projects = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT project_hint FROM drawing_review_opinions WHERE is_active = 1 AND project_hint != ''"
                    ).fetchall()
                ]
                self._dr_product_lines = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT product_line FROM drawing_review_opinions WHERE is_active = 1 AND product_line != ''"
                    ).fetchall()
                ]
                self._dr_local_pls = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT local_product_line FROM drawing_review_opinions WHERE is_active = 1 AND local_product_line != ''"
                    ).fetchall()
                ]
                self._dr_disciplines = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT discipline FROM drawing_review_opinions WHERE is_active = 1 AND discipline != ''"
                    ).fetchall()
                ]
            else:
                self._dr_projects = []
                self._dr_product_lines = []
                self._dr_local_pls = []
                self._dr_disciplines = []
        finally:
            conn.close()
        if self._emb_path.exists():
            self._vectors = np.load(self._emb_path, mmap_mode="r")
        else:
            self._vectors = None

    def close(self) -> None:
        if self._vectors is not None:
            mmap_obj = getattr(self._vectors, "_mmap", None)
            if mmap_obj is not None:
                mmap_obj.close()
            self._vectors = None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _matching_source_ids(self, analysis: QueryAnalysis) -> tuple[set[str], set[str]]:
        explicit_sids: set[str] = set()
        project_sids: set[str] = set()
        for sid, doc in self._docs.items():
            fn = (doc.get("file_name") or "").lower()
            dn = (doc.get("display_name") or "").lower()
            ph = (doc.get("project_hint") or "").lower()
            for ef in analysis.explicit_files:
                ef_clean = re.sub(r"\.(docx|doc|pdf|pptx|xlsx|wps|md)$", "", ef.lower()).strip()
                if ef.lower() in fn or ef.lower() in dn or (len(ef_clean) >= 3 and (ef_clean in fn or ef_clean in dn)):
                    explicit_sids.add(sid)
            for pt in analysis.project_terms:
                pt_l = pt.lower()
                if len(pt_l) >= 2 and (pt_l in fn or pt_l in dn or pt_l in ph):
                    project_sids.add(sid)
        return explicit_sids, project_sids

    def _dense_top_k(self, query_vec: np.ndarray, k: int = 50, allowed_indices: np.ndarray | None = None) -> list[tuple[int, float]]:
        if self._vectors is None or len(self._vectors) == 0:
            return []
        if self._vectors.shape[1] != query_vec.shape[0]:
            raise ValueError(
                f"Vector dimension mismatch: index={self._vectors.shape[1]}, query={query_vec.shape[0]}"
            )
        n = len(self._vectors)
        q = query_vec.astype(np.float32)
        scores = np.full(n, -1e9, dtype=np.float32)
        block = 8192
        for start in range(0, n, block):
            end = min(n, start + block)
            chunk = np.asarray(self._vectors[start:end], dtype=np.float32)
            dots = chunk @ q
            if self._has_vec_mask is not None:
                valid = self._has_vec_mask[start:end]
                dots = np.where(valid, dots, -1e9)
            scores[start:end] = dots
        if allowed_indices is not None:
            mask = np.zeros(n, dtype=bool)
            mask[allowed_indices] = True
            scores = np.where(mask, scores, -1e9)
        top_k = min(k, n)
        if top_k <= 0:
            return []
        idx = np.argpartition(scores, -top_k)[-top_k:]
        idx = idx[np.argsort(scores[idx])[::-1]]
        return [(int(i), float(scores[i])) for i in idx if scores[i] > -1e8]

    def retrieve(
        self,
        question: str,
        *,
        blacklist_patterns: list[str] | None = None,
        top_k_context: int = 8,
    ) -> RetrievalResult:
        t0 = time.perf_counter()
        analysis = analyze_query(question)
        bl_patterns = blacklist_patterns or []
        timings: dict[str, float] = {}

        if not self._db_path.exists():
            return RetrievalResult(question=question, analysis=analysis, citations=[], timings_ms={"total_ms": 0.0})

        conn = self._connect()
        try:
            explicit_sids, project_sids = self._matching_source_ids(analysis)

            # 1. FTS5 Lexical Search
            t_fts = time.perf_counter()
            fts_query = _build_fts_or_query(analysis.tokens)
            fts_ranks: dict[int, int] = {}
            if fts_query:
                rows = conn.execute(
                    "SELECT row_idx, bm25(chunks_fts, 3.0, 2.0, 1.0) AS score "
                    "FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY score LIMIT 60",
                    (fts_query,),
                ).fetchall()
                for rank, r in enumerate(rows):
                    fts_ranks[int(r["row_idx"])] = rank
            timings["fts_ms"] = round((time.perf_counter() - t_fts) * 1000, 1)

            # 2. Dense Vector Search
            t_dense = time.perf_counter()
            q_vec = self.model_manager.embed_query(question)
            dense_hits = self._dense_top_k(q_vec, k=60)
            dense_ranks = {row_idx: rank for rank, (row_idx, _) in enumerate(dense_hits)}
            timings["dense_ms"] = round((time.perf_counter() - t_dense) * 1000, 1)

            # 3. Direct Target Document Boost Channel (Explicit file / project)
            direct_ranks: dict[int, int] = {}
            target_sids = explicit_sids | project_sids
            if target_sids:
                placeholders = ",".join("?" for _ in target_sids)
                target_rows = conn.execute(
                    f"SELECT row_idx FROM chunks WHERE source_id IN ({placeholders})",
                    tuple(target_sids),
                ).fetchall()
                allowed_arr = np.array([int(r["row_idx"]) for r in target_rows], dtype=np.int64)
                if len(allowed_arr) > 0:
                    in_doc_dense = self._dense_top_k(q_vec, k=25, allowed_indices=allowed_arr)
                    for rank, (ridx, _) in enumerate(in_doc_dense):
                        direct_ranks[ridx] = rank
                    if fts_query:
                        in_doc_fts = conn.execute(
                            f"SELECT f.row_idx, bm25(chunks_fts, 3.0, 2.0, 1.0) AS score "
                            f"FROM chunks_fts f JOIN chunks c ON c.row_idx = f.row_idx "
                            f"WHERE chunks_fts MATCH ? AND c.source_id IN ({placeholders}) "
                            f"ORDER BY score LIMIT 25",
                            (fts_query, *target_sids),
                        ).fetchall()
                        for rank, r in enumerate(in_doc_fts):
                            ridx = int(r["row_idx"])
                            if ridx not in direct_ranks:
                                direct_ranks[ridx] = rank + 5

            # 4. Merge candidates & fetch chunk rows
            all_ids = set(fts_ranks) | set(dense_ranks) | set(direct_ranks)
            if not all_ids:
                return RetrievalResult(question=question, analysis=analysis, citations=[], timings_ms=timings)

            id_list = sorted(all_ids)
            placeholders = ",".join("?" for _ in id_list)
            chunk_rows = conn.execute(
                f"SELECT row_idx, evidence_id, source_id, document_id, file_name, display_name, "
                f"heading_path, section_id, parent_id, table_id, chunk_kind, text, "
                f"display_location, page_num, ordinal "
                f"FROM chunks WHERE row_idx IN ({placeholders})",
                tuple(id_list),
            ).fetchall()

            # 5. RRF + Soft Metadata Scoring + Blacklist Filter
            scored: list[tuple[float, dict[str, Any]]] = []
            for r in chunk_rows:
                row_d = dict(r)
                sid = row_d["source_id"]
                doc = self._docs.get(sid, {})
                # Soft-deleted docs are absent from self._docs; skip their chunks
                # even if dense/FTS retrieval surfaced them.
                if not doc:
                    continue
                if doc.get("doc_type") == "REVOKED_CARD":
                    continue
                if _matches_blacklist(doc, bl_patterns):
                    continue
                ridx = row_d["row_idx"]
                rrf = 0.0
                if ridx in fts_ranks:
                    rrf += 1.0 / (60.0 + fts_ranks[ridx])
                if ridx in dense_ranks:
                    rrf += 1.0 / (60.0 + dense_ranks[ridx])
                if ridx in direct_ranks:
                    rrf += 1.2 / (40.0 + direct_ranks[ridx])

                # Soft metadata bonuses
                bonus = 0.0
                if doc.get("doc_type") == "对话知识卡":
                    bonus += 0.035
                if sid in explicit_sids:
                    bonus += 0.045
                elif sid in project_sids:
                    bonus += 0.022
                if analysis.years and doc.get("year_hint") in analysis.years:
                    bonus += 0.008
                if analysis.doc_type_hints and doc.get("doc_type") in analysis.doc_type_hints:
                    bonus += 0.006
                # Exact numeric token match in chunk text boosts factual/table precision
                num_hits = sum(1 for t in analysis.tokens if any(ch.isdigit() for ch in t) and t in row_d["text"].lower())
                if num_hits:
                    bonus += min(0.015, 0.005 * num_hits)

                row_d["_doc"] = doc
                row_d["_rrf"] = rrf + bonus
                scored.append((rrf + bonus, row_d))

            scored.sort(key=lambda x: x[0], reverse=True)

            # Cap per-doc in rerank pool (max 5 per doc, total 18)
            pool: list[dict[str, Any]] = []
            doc_counts: dict[str, int] = {}
            for _, row_d in scored:
                sid = row_d["source_id"]
                cap = 6 if sid in target_sids else 4
                if doc_counts.get(sid, 0) >= cap:
                    continue
                doc_counts[sid] = doc_counts.get(sid, 0) + 1
                pool.append(row_d)
                if len(pool) >= 18:
                    break

            # 6. Rerank
            t_rerank = time.perf_counter()
            if pool:
                passages = [
                    f"{c['display_name']} | {c['heading_path']}\n{c['text'][:420]}"
                    for c in pool
                ]
                rerank_scores = self.model_manager.rerank(question, passages)
                if rerank_scores is not None and len(rerank_scores) == len(pool):
                    for c, rs in zip(pool, rerank_scores):
                        sig = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, rs))))
                        sid = c["source_id"]
                        is_card = (c.get("_doc") or {}).get("doc_type") == "对话知识卡"
                        meta_boost = (0.22 if is_card else 0.0) + (0.25 if sid in explicit_sids else (0.12 if sid in project_sids else 0.0))
                        c["_final_score"] = sig + meta_boost + c["_rrf"] * 2.0
                    pool.sort(key=lambda c: c["_final_score"], reverse=True)
                else:
                    for c in pool:
                        c["_final_score"] = c["_rrf"]
            timings["rerank_ms"] = round((time.perf_counter() - t_rerank) * 1000, 1)

            # 7. Structure-Aware Context Assembly with Intent Quotas
            if analysis.intent in ("EXPERIENCE_ADVICE", "COMPARISON_AGGREGATION"):
                max_per_doc = 2
            elif explicit_sids:
                max_per_doc = 4
            else:
                max_per_doc = 3

            selected: list[dict[str, Any]] = []
            sel_counts: dict[str, int] = {}
            for c in pool:
                sid = c["source_id"]
                if sel_counts.get(sid, 0) >= max_per_doc:
                    continue
                sel_counts[sid] = sel_counts.get(sid, 0) + 1
                selected.append(c)
                if len(selected) >= top_k_context:
                    break

            citations: list[CitationItem] = []
            total_chars = 0
            max_total_chars = 9500

            has_stats_intent = bool(_STATS_INTENT_RE.search(question))
            for idx_c, c in enumerate(selected, 1):
                ctx_text = self._expand_context(conn, c)
                if has_stats_intent and "|" in ctx_text:
                    ctx_text = _annotate_table_stats(ctx_text)
                if total_chars + len(ctx_text) > max_total_chars and citations:
                    remain = max_total_chars - total_chars
                    if remain < 250:
                        break
                    ctx_text = ctx_text[:remain] + "…"
                total_chars += len(ctx_text)
                doc = c.get("_doc") or {}
                citations.append(
                    CitationItem(
                        citation_id=idx_c,
                        row_idx=c["row_idx"],
                        evidence_id=c["evidence_id"],
                        source_id=c["source_id"],
                        file_name=c["file_name"],
                        display_name=c["display_name"],
                        heading_path=c["heading_path"] or "",
                        display_location=c["display_location"] or c["heading_path"] or "正文",
                        page_num=c["page_num"],
                        rel_path=doc.get("rel_path") or c["file_name"],
                        doc_type=doc.get("doc_type") or "其他",
                        excerpt=c["text"],
                        context_text=ctx_text,
                        score=round(float(c.get("_final_score", 0.0)), 4),
                    )
                )

            dr_citation = self._build_drawing_review_evidence(conn, question)
            stats_citation = dr_citation or (
                self._build_doc_inventory_stats(conn, question) if has_stats_intent else None
            )
            if stats_citation is not None:
                citations = [stats_citation] + citations[: max(0, top_k_context - 1)]
                for new_idx, cit in enumerate(citations, 1):
                    cit.citation_id = new_idx

            timings["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            return RetrievalResult(
                question=question,
                analysis=analysis,
                citations=citations,
                timings_ms=timings,
            )
        finally:
            conn.close()

    def _build_drawing_review_evidence(
        self, conn: sqlite3.Connection, question: str
    ) -> CitationItem | None:
        """Query drawing_review_opinions (is_active=1 only) for exact statistical questions."""
        if not self._has_dr_table:
            return None
        q = (question or "").strip()
        trigger_kws = (
            "图审", "图纸审查", "审图", "审查意见", "图审意见",
            "多少条意见", "多少调意见", "提了多少", "提出了多少", "采纳率",
        )
        if not any(k in q for k in trigger_kws):
            return None

        def _norm(s: str) -> str:
            return re.sub(r"[（）()【】\[\]\s、,，。·\-—_]+", "", s).lower()

        q_norm = _norm(q)

        # 1. Match project_hint (longest core match)
        matched_project = ""
        best_len = 0
        for proj in self._dr_projects:
            p_norm = _norm(proj)
            if not p_norm:
                continue
            if p_norm in q_norm and len(p_norm) > best_len:
                matched_project = proj
                best_len = len(p_norm)
                continue
            core = re.split(r"(?:epc|项目|工程|一期|二期|三期|（|\()", proj, maxsplit=1, flags=re.IGNORECASE)[0]
            core_norm = _norm(core)
            if len(core_norm) >= 4 and core_norm in q_norm and len(core_norm) > best_len:
                matched_project = proj
                best_len = len(core_norm)

        # 2. Match year
        m_year = re.search(r"(202\d)", q)
        year_filter = m_year.group(1) if m_year else ""

        # 3. Match product line
        matched_pl = ""
        matched_local_pl = ""
        for pl in self._dr_product_lines:
            name_part = pl.split("_", 1)[-1]
            if pl in q or (len(name_part) >= 2 and name_part in q):
                matched_pl = pl
                break
        if not matched_pl:
            for lpl in self._dr_local_pls:
                name_part = lpl.split("_", 1)[-1]
                if lpl in q or (len(name_part) >= 2 and name_part in q):
                    matched_local_pl = lpl
                    break

        # 4. Match discipline & severity
        matched_dis = ""
        for dis in self._dr_disciplines:
            if dis in q:
                matched_dis = dis
                break
        matched_sev = ""
        for sev in ("高风险", "中风险", "低风险"):
            if sev in q:
                matched_sev = sev
                break

        # Require at least one concrete filter so generic queries don't trigger noise
        if not any([matched_project, year_filter, matched_pl, matched_local_pl, matched_dis, matched_sev]):
            return None

        # 5. Stage filter (default to 图纸审查 when user explicitly asks 图纸审查/图审/审图 without 设计策划/设计评估)
        stage_filter = ""
        if any(k in q for k in ("图纸审查", "图审", "审图")) and not any(k in q for k in ("设计策划", "设计评估")):
            stage_filter = "图纸审查"
        elif "设计策划" in q and "图纸审查" not in q:
            stage_filter = "设计策划"

        base_clauses = ["is_active = 1"]
        base_params: list[Any] = []
        if matched_project:
            base_clauses.append("project_hint = ?")
            base_params.append(matched_project)
        if year_filter:
            base_clauses.append("year_hint = ?")
            base_params.append(year_filter)
        if matched_pl:
            base_clauses.append("product_line = ?")
            base_params.append(matched_pl)
        if matched_local_pl:
            base_clauses.append("local_product_line = ?")
            base_params.append(matched_local_pl)
        if matched_dis:
            base_clauses.append("discipline = ?")
            base_params.append(matched_dis)
        if matched_sev:
            base_clauses.append("severity = ?")
            base_params.append(matched_sev)

        base_where = " AND ".join(base_clauses)
        stage_rows = conn.execute(
            f"SELECT year_hint, month_hint, stage, adopted, COUNT(*) AS cnt "
            f"FROM drawing_review_opinions WHERE {base_where} "
            f"GROUP BY year_hint, month_hint, stage, adopted "
            f"ORDER BY year_hint, month_hint, stage",
            tuple(base_params),
        ).fetchall()

        if not stage_rows:
            return None

        target_clauses = list(base_clauses)
        target_params = list(base_params)
        if stage_filter:
            target_clauses.append("stage = ?")
            target_params.append(stage_filter)
        target_where = " AND ".join(target_clauses)

        exact_total = conn.execute(
            f"SELECT COUNT(*) FROM drawing_review_opinions WHERE {target_where}",
            tuple(target_params),
        ).fetchone()[0]

        dis_rows = conn.execute(
            f"SELECT discipline, COUNT(*) AS cnt FROM drawing_review_opinions "
            f"WHERE {target_where} GROUP BY discipline ORDER BY cnt DESC LIMIT 8",
            tuple(target_params),
        ).fetchall()
        sev_rows = conn.execute(
            f"SELECT severity, COUNT(*) AS cnt FROM drawing_review_opinions "
            f"WHERE {target_where} GROUP BY severity ORDER BY cnt DESC",
            tuple(target_params),
        ).fetchall()
        sample_rows = conn.execute(
            f"SELECT month_hint, discipline, severity, adopted, content "
            f"FROM drawing_review_opinions WHERE {target_where} "
            f"ORDER BY month_hint ASC, record_id ASC LIMIT 8",
            tuple(target_params),
        ).fetchall()

        filter_desc = ", ".join(
            x for x in [
                f"项目={matched_project}" if matched_project else "",
                f"年份={year_filter}" if year_filter else "",
                f"阶段={stage_filter}" if stage_filter else "",
                f"产品线={matched_pl or matched_local_pl}" if (matched_pl or matched_local_pl) else "",
                f"专业={matched_dis}" if matched_dis else "",
                f"风险={matched_sev}" if matched_sev else "",
            ] if x
        )
        lines = [
            f"【图审意见标准化数据库精确SQL统计（已严格过滤涉密与无效记录）】",
            f"筛选条件：{filter_desc}",
            f"精确匹配总条数：{exact_total} 条",
            "分月/分阶段/采纳情况明细：",
        ]
        for r in stage_rows:
            lines.append(
                f"- {r['year_hint']}年 | 月份={r['month_hint'] or '-'} | 阶段={r['stage']} | 是否采纳={r['adopted'] or '未填报'}：{r['cnt']} 条"
            )
        if dis_rows:
            lines.append("按专业分布：" + "，".join(f"{r['discipline']}({r['cnt']}条)" for r in dis_rows))
        if sev_rows:
            lines.append("按风险等级：" + "，".join(f"{r['severity']}({r['cnt']}条)" for r in sev_rows))
        if sample_rows:
            lines.append("代表性意见摘录：")
            for idx_s, r in enumerate(sample_rows, 1):
                lines.append(f"  {idx_s}. [{r['month_hint']}|{r['discipline']}|{r['severity']}|采纳:{r['adopted']}] {r['content'][:160]}")

        summary_text = "\n".join(lines)
        return CitationItem(
            citation_id=1,
            row_idx=-1,
            evidence_id="SQL_DRAWING_REVIEW_STATS",
            source_id="SQL_DRAWING_REVIEW_STATS",
            file_name="图审意见标准化数据库_2025-2026_治理版.xlsx",
            display_name="图审意见标准化数据库_2025-2026（精确SQL统计）",
            heading_path=filter_desc,
            display_location=f"SQL精确统计 · {exact_total} 条",
            page_num=None,
            rel_path="01_设计管理/09_图纸审查风险库/图审意见标准化数据库_2025-2026_治理版.xlsx",
            doc_type="结构化台账精确统计",
            excerpt=summary_text[:320],
            context_text=summary_text,
            score=99.0,
        )

    def _build_doc_inventory_stats(
        self, conn: sqlite3.Connection, question: str
    ) -> CitationItem | None:
        """Query documents (is_active=1 only) when user asks how many files/docs match a category."""
        q = (question or "").strip()
        if not any(k in q for k in ("资料", "文档", "文件", "几份", "多少份", "知识库里", "全库")):
            return None

        clauses: list[str] = ["COALESCE(is_active, 1) = 1"] if self._has_active_col else ["1 = 1"]
        params: list[Any] = []
        matched_filters: list[str] = []

        # Product line match
        matched_pl = ""
        if "product_line" in self._doc_cols:
            for pl in self._doc_pls:
                name_part = pl.split("_", 1)[-1]
                if pl in q or (len(name_part) >= 2 and name_part in q):
                    matched_pl = pl
                    break
            if matched_pl:
                clauses.append("(product_line = ? OR COALESCE(product_lines_json, '') LIKE ?)")
                params.extend([matched_pl, f'%"{matched_pl}"%'])
                matched_filters.append(f"产品线={matched_pl}")

        # Management domain match
        if "management_domain" in self._doc_cols:
            for dom in ("设计管理", "技术管理", "科技管理"):
                if dom in q:
                    clauses.append("management_domain = ?")
                    params.append(dom)
                    matched_filters.append(f"管理域={dom}")
                    break

        # Doc type match
        for dt in self._doc_types:
            if dt and dt != "其他" and dt in q:
                clauses.append("doc_type = ?")
                params.append(dt)
                matched_filters.append(f"类型={dt}")
                break

        # Year match
        m_y = re.search(r"(202\d)", q)
        if m_y:
            clauses.append("year_hint = ?")
            params.append(m_y.group(1))
            matched_filters.append(f"年份={m_y.group(1)}")

        if not matched_filters and not any(k in q for k in ("知识库", "全库")):
            return None

        where_sql = " AND ".join(clauses)
        total = conn.execute(f"SELECT COUNT(*) FROM documents WHERE {where_sql}", tuple(params)).fetchone()[0]
        by_type = conn.execute(
            f"SELECT COALESCE(NULLIF(doc_type,''),'其他') AS dt, COUNT(*) AS cnt "
            f"FROM documents WHERE {where_sql} GROUP BY dt ORDER BY cnt DESC",
            tuple(params),
        ).fetchall()
        samples = conn.execute(
            f"SELECT display_name, year_hint, doc_type FROM documents WHERE {where_sql} "
            f"ORDER BY year_hint DESC, display_name ASC LIMIT 12",
            tuple(params),
        ).fetchall()

        filter_desc = ", ".join(matched_filters) if matched_filters else "全库有效资料"
        lines = [
            "【知识库精确SQL统计（仅统计有效在库文档 is_active=1）】",
            f"筛选条件：{filter_desc}",
            f"精确匹配文档总数：{total} 份",
        ]
        if by_type:
            lines.append("按文档类型分布：" + "，".join(f"{r['dt']}({r['cnt']}份)" for r in by_type))
        if samples:
            lines.append("代表性文档（最多列12份）：")
            for idx_s, r in enumerate(samples, 1):
                lines.append(f"  {idx_s}. {r['display_name']} [{r['doc_type'] or '其他'} | {r['year_hint'] or '年份待核'}]")

        summary_text = "\n".join(lines)
        return CitationItem(
            citation_id=1,
            row_idx=-1,
            evidence_id="SQL_DOC_INVENTORY_STATS",
            source_id="SQL_DOC_INVENTORY_STATS",
            file_name="corpus.sqlite",
            display_name="知识库文档目录（精确SQL统计）",
            heading_path=filter_desc,
            display_location=f"SQL精确统计 · {total} 份",
            page_num=None,
            rel_path="corpus.sqlite",
            doc_type="知识库精确SQL统计",
            excerpt=summary_text[:320],
            context_text=summary_text,
            score=98.0,
        )

    def _expand_context(self, conn: sqlite3.Connection, chunk: dict[str, Any]) -> str:
        """Expand chunk using full table parent, section parent, or adjacent sibling chunks."""
        sid = chunk["source_id"]
        tid = chunk.get("table_id")
        if tid:
            row = conn.execute(
                "SELECT text FROM parents WHERE parent_id = ?",
                (f"tbl:{sid}:{tid}",),
            ).fetchone()
            if row and len(row["text"]) <= 3000:
                return row["text"]

        pid = chunk.get("parent_id")
        if pid:
            row = conn.execute(
                "SELECT text FROM parents WHERE parent_id = ?",
                (pid,),
            ).fetchone()
            if row and len(row["text"]) <= 2400:
                return row["text"]

        # Neighboring chunks by ordinal within same source
        ordinal = chunk.get("ordinal")
        if ordinal is not None:
            neighbors = conn.execute(
                "SELECT ordinal, text FROM chunks "
                "WHERE source_id = ? AND ordinal BETWEEN ? AND ? "
                "ORDER BY ordinal",
                (sid, int(ordinal) - 1, int(ordinal) + 1),
            ).fetchall()
            if len(neighbors) > 1:
                joined = "\n".join(r["text"] for r in neighbors)
                if len(joined) <= 1800:
                    return joined

        return chunk["text"]


_STATS_INTENT_RE = re.compile(r"(?:多少|总数|合计|汇总|共计|几份|几个|几条|占比|比例|总和|求和|统计|平均|数量)")
_SKIP_SUM_COL_RE = re.compile(r"(?:序号|编号|年份|月份|日期|时间|页码|电话|手机|id)", re.IGNORECASE)


def _annotate_table_stats(text: str) -> str:
    """Detect Markdown tables in text and append exact Python row-count and numeric column sums."""
    lines = text.splitlines()
    blocks: list[list[str]] = []
    cur: list[str] = []
    for ln in lines:
        if ln.strip().startswith("|") and ln.strip().endswith("|"):
            cur.append(ln.strip())
        else:
            if len(cur) >= 4:
                blocks.append(cur)
            cur = []
    if len(cur) >= 4:
        blocks.append(cur)

    notes: list[str] = []
    for tbl in blocks:
        headers = [c.strip() for c in tbl[0].strip("|").split("|")]
        if len(headers) < 2 or not re.match(r"^[\|\s:\-]+$", tbl[1]):
            continue
        data_rows: list[list[str]] = []
        for row_ln in tbl[2:]:
            cells = [c.strip() for c in row_ln.strip("|").split("|")]
            if any(k in (cells[0] if cells else "") for k in ("合计", "总计", "小计", "汇总")):
                continue
            data_rows.append(cells)
        if len(data_rows) < 2:
            continue
        col_sums: list[str] = []
        for col_idx, h_name in enumerate(headers):
            if _SKIP_SUM_COL_RE.search(h_name):
                continue
            nums: list[float] = []
            for cells in data_rows:
                if col_idx >= len(cells):
                    continue
                raw_val = cells[col_idx].replace(",", "").replace("，", "").strip()
                if re.fullmatch(r"-?\d+(?:\.\d+)?", raw_val):
                    nums.append(float(raw_val))
            if len(nums) >= max(2, len(data_rows) // 2) and len(nums) == len(data_rows):
                total_v = sum(nums)
                fmt_v = str(int(total_v)) if total_v.is_integer() else f"{total_v:.2f}"
                col_sums.append(f"{h_name}={fmt_v}")
        note = f"[表格代码精确统计] 数据行数={len(data_rows)}"
        if col_sums:
            note += "；数值列合计：" + "，".join(col_sums)
        notes.append(note)

    if not notes:
        return text
    return text + "\n" + "\n".join(notes)
