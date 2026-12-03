"""FastAPI server for rag_v2 with intranet auth, multi-turn SSE streaming, and admin controls."""
from __future__ import annotations

import base64
import ipaddress
import json
import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from rag_v2.config import Settings
from rag_v2.ingest import ingest_uploaded_file
from rag_v2.knowledge_growth import (
    ACTIONS_13,
    MANAGEMENT_DOMAINS,
    PRODUCT_LINES,
    activate_card_in_corpus,
    detect_knowledge_gap,
    detect_learning_intent,
    export_cards_markdown_zip,
    extract_card_draft,
    revoke_card_from_corpus,
)
from rag_v2.llm_client import LLMClient
from rag_v2.models_local import LocalModelManager
from rag_v2.retriever import HybridRetriever
from rag_v2.store import AppStore

SESSION_COOKIE = "rag_v2_token"


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ConversationCreate(BaseModel):
    title: str = Field(default="新对话", max_length=100)


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None


class UserCreate(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=6, max_length=128)
    display_name: str = Field(min_length=1, max_length=80)
    role: str = Field(default="user", pattern="^(user|admin)$")
    daily_limit: int = Field(default=100, ge=1, le=5000)


class UserUpdate(BaseModel):
    is_active: bool | None = None
    daily_limit: int | None = Field(default=None, ge=1, le=5000)
    password: str | None = Field(default=None, min_length=6, max_length=128)
    role: str | None = Field(default=None, pattern="^(user|admin)$")


class BlacklistCreate(BaseModel):
    pattern: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=300)


class UploadFileRequest(BaseModel):
    file_name: str = Field(min_length=1, max_length=200)
    content_base64: str = Field(min_length=1, max_length=50_000_000)
    management_domain: str = Field(default="设计管理", max_length=40)
    asset_scope: str = Field(default="", max_length=40)
    product_line: str = Field(default="", max_length=60)
    effective_status: str = Field(default="现行有效", max_length=30)


class CardExtractRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(default="", max_length=20000)
    conversation_id: str | None = None
    mode: str = Field(default="SUPPLEMENT", pattern="^(CORRECTION|SUPPLEMENT|CURATED_QA|GAP_FILL)$")


class CardCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=10000)
    card_kind: str = Field(default="SUPPLEMENT", pattern="^(CORRECTION|SUPPLEMENT|CURATED_QA|GAP_FILL)$")
    management_domain: str = Field(default="设计管理", max_length=40)
    project_name: str = Field(default="", max_length=100)
    product_line: str = Field(default="跨产品线公共", max_length=60)
    action_13: str = Field(default="通用", max_length=80)
    effective_date: str = Field(default="", max_length=20)
    replaces_hint: str = Field(default="", max_length=300)
    source_question: str = Field(default="", max_length=2000)
    source_conversation_id: str | None = None
    publish_now: bool = False


class CardUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=100)
    content: str | None = Field(default=None, min_length=1, max_length=10000)
    management_domain: str | None = Field(default=None, max_length=40)
    project_name: str | None = Field(default=None, max_length=100)
    product_line: str | None = Field(default=None, max_length=60)
    action_13: str | None = Field(default=None, max_length=80)
    effective_date: str | None = Field(default=None, max_length=20)
    replaces_hint: str | None = Field(default=None, max_length=300)
    status: str | None = Field(default=None, pattern="^(PENDING|ACTIVE|REVOKED)$")


class GapResolveRequest(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=10000)
    management_domain: str = Field(default="设计管理", max_length=40)
    project_name: str = Field(default="", max_length=100)
    product_line: str = Field(default="跨产品线公共", max_length=60)
    action_13: str = Field(default="通用", max_length=80)
    effective_date: str = Field(default="", max_length=20)


class GapStatusRequest(BaseModel):
    status: str = Field(pattern="^(OPEN|IGNORED)$")


def create_app(
    settings: Settings | None = None,
    *,
    model_manager: Any | None = None,
    llm_client: Any | None = None,
) -> FastAPI:
    cfg = settings or Settings.load()
    store = AppStore(cfg)
    models = model_manager or LocalModelManager(cfg)
    retriever = HybridRetriever(cfg, models)
    llm = llm_client or LLMClient(cfg)

    app = FastAPI(title="设计管理企业知识库 RAG v2", version="2.0.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if cfg.allowed_cidrs.strip():
        networks = [ipaddress.ip_network("127.0.0.1/32"), ipaddress.ip_network("::1/128")]
        networks.extend(ipaddress.ip_network(value.strip(), strict=False) for value in cfg.allowed_cidrs.split(",") if value.strip())
        trusted_proxies = [ipaddress.ip_network(value.strip(), strict=False) for value in cfg.trusted_proxy_cidrs.split(",") if value.strip()]

        @app.middleware("http")
        async def intranet_cidr_guard(request: Request, call_next):
            peer = request.client.host if request.client else ""
            try:
                remote = ipaddress.ip_address(peer)
                forwarded = request.headers.get("X-Forwarded-For", "").strip()
                if forwarded and any(remote in network for network in trusted_proxies):
                    chain = [ipaddress.ip_address(value.strip()) for value in forwarded.split(",")] + [remote]
                    remote = next((value for value in reversed(chain) if not any(value in network for network in trusted_proxies)), chain[0])
                if not any(remote in network for network in networks):
                    return JSONResponse({"detail": "仅限内网网段访问"}, status_code=403)
            except ValueError:
                return JSONResponse({"detail": "仅限内网网段访问"}, status_code=403)
            return await call_next(request)
    app.state.settings = cfg
    app.state.store = store
    app.state.models = models
    app.state.retriever = retriever
    app.state.llm = llm

    static_dir = Path(__file__).resolve().parent / "static"
    dist_dir = static_dir / "dist"
    static_index = dist_dir / "index.html" if (dist_dir / "index.html").is_file() else (static_dir / "index.html")
    if (dist_dir / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=str(dist_dir / "assets")), name="ui_assets")

    def _extract_token(
        authorization: str | None = Header(default=None),
        cookie_token: str | None = Cookie(default=None, alias=SESSION_COOKIE),
    ) -> str | None:
        if authorization and authorization.lower().startswith("bearer "):
            return authorization[7:].strip()
        return cookie_token

    def get_current_user(token: str | None = Depends(_extract_token)) -> dict[str, Any]:
        user = store.get_user_by_token(token or "")
        if not user:
            raise HTTPException(status_code=401, detail="请先登录内网知识库账号")
        return user

    def require_admin(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        if user.get("role") != "admin":
            raise HTTPException(status_code=403, detail="仅管理员可执行此操作")
        return user

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "documents": len(retriever._docs),
            "vectors_loaded": retriever._vectors is not None,
            "api_ready": cfg.api_ready,
            "model": cfg.chat_model,
        }

    @app.get("/")
    @app.get("/ai")
    @app.get("/knowledge-os")
    @app.get("/framework")
    @app.get("/catalog")
    @app.get("/materials")
    @app.get("/sources")
    @app.get("/manage")
    @app.get("/search")
    @app.get("/projects")
    @app.get("/favorites")
    @app.get("/recent")
    @app.get("/knowledge/{item_id:path}")
    @app.get("/node/{item_id:path}")
    def serve_ui(item_id: str = "") -> FileResponse:
        if not static_index.exists():
            raise HTTPException(status_code=404, detail="UI file missing")
        return FileResponse(static_index)

    # ---------------- Knowledge OS Platform Compatibility ----------------

    @app.get("/api/platform/state")
    def platform_state(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        total_chunks = sum(int(d.get("chunk_count") or 0) for d in retriever._docs.values())
        return {
            "runtime": {
                "sources": len(retriever._docs),
                "records": total_chunks,
                "content_revision": "RAG-V2-QWEN3-GPU",
                "ready": True,
            },
            "knowledge": [],
            "candidates": [],
            "runs": [],
            "feedback": [],
            "capabilities": {
                "incremental_index": user.get("role") == "admin",
                "administrator_operations_enabled": user.get("role") == "admin",
            },
            "notice": "内网统一知识库（Knowledge OS 知识体系框架 + RAG v2 流式问答）",
        }

    @app.get("/api/platform/library")
    @app.get("/api/platform/library-progress")
    def platform_library(
        q: str = "",
        stage: str = "",
        product_line: str = "",
        management_domain: str = "",
        topic: str = "",
        offset: int = 0,
        limit: int = 30,
        _: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        if not cfg.corpus_db_path.exists():
            return {"available": False, "items": [], "total": 0, "summary": {}, "notice": "语料库尚未加载"}
        conn = retriever._connect()
        try:
            doc_cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
            has_pl_cols = {"product_line", "product_lines_json", "management_domain"}.issubset(doc_cols)
            has_scope_col = "asset_scope" in doc_cols
            # Soft-delete support: hide is_active=0 docs when column exists.
            has_active = "is_active" in doc_cols
            active_pred = "COALESCE(is_active, 1) = 1" if has_active else "1 = 1"

            total_docs = conn.execute(f"SELECT COUNT(*) FROM documents WHERE {active_pred}").fetchone()[0]
            total_chunks = conn.execute(f"SELECT COALESCE(SUM(chunk_count), 0) FROM documents WHERE {active_pred}").fetchone()[0]
            q_clean = q.strip()
            pl_clean = product_line.strip()
            dom_clean = management_domain.strip()
            topic_clean = topic.strip()
            clauses: list[str] = []
            params: list[Any] = []
            if has_active:
                clauses.append(active_pred)
            if q_clean:
                like = f"%{q_clean}%"
                if has_pl_cols:
                    clauses.append("(file_name LIKE ? OR display_name LIKE ? OR rel_path LIKE ? OR doc_type LIKE ? OR product_line LIKE ? OR management_domain LIKE ? OR project_hint LIKE ?)")
                    params.extend([like, like, like, like, like, like, like])
                else:
                    clauses.append("(file_name LIKE ? OR display_name LIKE ? OR rel_path LIKE ? OR doc_type LIKE ? OR project_hint LIKE ?)")
                    params.extend([like, like, like, like, like])
            if pl_clean and has_pl_cols:
                clauses.append("(product_line = ? OR product_lines_json LIKE ?)")
                params.extend([pl_clean, f'%"{pl_clean}"%'])
            if dom_clean and has_pl_cols:
                clauses.append("management_domain = ?")
                params.append(dom_clean)
            if topic_clean:
                clauses.append("(project_hint = ? OR rel_path LIKE ?)")
                params.extend([topic_clean, f"%{topic_clean}%"])
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            total = conn.execute(f"SELECT COUNT(*) FROM documents {where}", tuple(params)).fetchone()[0]
            scope_expr = "COALESCE(asset_scope, '') AS asset_scope" if has_scope_col else "'' AS asset_scope"
            extra_select = (
                f", {scope_expr}, COALESCE(product_line, '') AS product_line, "
                "COALESCE(product_lines_json, '[]') AS product_lines_json, "
                "COALESCE(management_domain, '设计管理') AS management_domain"
                if has_pl_cols
                else ", '' AS asset_scope, '' AS product_line, '[]' AS product_lines_json, '设计管理' AS management_domain"
            )
            rows = conn.execute(
                f"SELECT source_id, file_name, display_name, rel_path, source_version, doc_type, chunk_count{extra_select} "
                f"FROM documents {where} ORDER BY file_name ASC LIMIT ? OFFSET ?",
                (*params, max(1, min(limit, 1000)), max(0, offset)),
            ).fetchall()

            scope_counts: dict[str, int] = {}
            if has_scope_col:
                for sr in conn.execute(
                    f"SELECT COALESCE(NULLIF(asset_scope, ''), '未分类') AS sc, COUNT(*) AS cnt FROM documents WHERE {active_pred} GROUP BY sc ORDER BY cnt DESC"
                ).fetchall():
                    scope_counts[str(sr["sc"])] = int(sr["cnt"])

            pl_counts: dict[str, int] = {}
            if has_pl_cols:
                for pr in conn.execute(
                    f"SELECT product_line AS pl, COUNT(*) AS cnt FROM documents WHERE {active_pred} AND product_line != '' GROUP BY pl ORDER BY cnt DESC"
                ).fetchall():
                    pl_counts[str(pr["pl"])] = int(pr["cnt"])

            items = []
            for r in rows:
                dtype = r["doc_type"] or "其他"
                cnt = int(r["chunk_count"] or 0)
                ver = r["source_version"] or ""
                scope = r["asset_scope"] or ""
                pl = r["product_line"] or ""
                domain = r["management_domain"] or "设计管理"
                try:
                    pls = json.loads(r["product_lines_json"] or "[]")
                    if not isinstance(pls, list):
                        pls = [pl] if pl else []
                except Exception:
                    pls = [pl] if pl else []
                scope_or_pl = pl if pl else (scope or "非产品线")
                tags = [t for t in (scope_or_pl, dtype, domain) if t]
                version_note = f"{scope_or_pl} · {dtype} · {cnt} 条片段"
                items.append(
                    {
                        "source_id": r["source_id"],
                        "file_name": r["file_name"],
                        "display_name": r["display_name"],
                        "source_path": r["rel_path"] or r["file_name"],
                        "current_hash": ver,
                        "chunk_count": cnt,
                        "asset_scope": scope,
                        "product_line": pl,
                        "product_lines": pls,
                        "management_domain": domain,
                        "body_status": "已入库索引",
                        "version_note": version_note,
                        "processing": {
                            "version": ver,
                            "body_status": "已入库",
                            "indexed": True,
                            "screened": True,
                            "screening_status": dtype,
                            "structured_units": cnt,
                            "excluded_units": 0,
                            "processing_tags": tags,
                            "screening_counts": {"chunks": cnt},
                            "confirmed_answers": 0,
                            "whole_source_business_approved": False,
                            "notice": "由 RAG v2 统一检索（Qwen3-8B + GPU 重排）",
                        },
                    }
                )
            return {
                "available": True,
                "as_of": "2026-12-01",
                "total": int(total),
                "items": items,
                "summary": {
                    "registered_screening_sources": int(total_docs),
                    "body_sources": int(total_docs),
                    "structured_sources": int(total_docs),
                    "structured_units": int(total_chunks),
                    "matched_screening_sources": int(total_docs),
                    "confirmed_answers": 0,
                    "reference_cards": 0,
                    "whole_source_business_approved": 0,
                    "scope_counts": scope_counts,
                    "product_line_counts": pl_counts,
                },
                "notice": f"当前全库共 {total_docs} 份有效资料、{total_chunks} 条切片已接入 Qwen3-8B 向量与 GPU 重排检索。",
            }
        finally:
            conn.close()

    @app.get("/api/platform/drawing-review/opinions")
    def platform_drawing_review_opinions(
        product_line: str = "",
        local_product_line: str = "",
        discipline: str = "",
        stage: str = "",
        severity: str = "",
        keyword: str = "",
        offset: int = 0,
        limit: int = 20,
        _: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        """图审明细只读查询（drawing_review_opinions 第二层）。

        红线：服务端强制 `is_active = 1`，写死在 SQL 中，不接受任何入参覆盖，
        确保已确认隔离的记录不返回。
        返回同时包含 `product_line`（图审口径）与 `local_product_line`（知识库通用口径），
        便于跨编号体系联查。
        """
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        if not cfg.corpus_db_path.exists():
            return {
                "available": False, "total": 0, "items": [], "facets": {},
                "notice": "语料库尚未加载",
            }
        conn = retriever._connect()
        try:
            tables = {
                r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "drawing_review_opinions" not in tables:
                return {
                    "available": False, "total": 0, "items": [], "facets": {},
                    "notice": "图审明细表尚未导入，请先执行 rag_v2/import_drawing_review_opinions.py",
                }
            cols = {
                r[1] for r in conn.execute(
                    "PRAGMA table_info(drawing_review_opinions)"
                ).fetchall()
            }
            if "is_active" not in cols:
                return {
                    "available": False, "total": 0, "items": [], "facets": {},
                    "notice": "图审明细表缺少 is_active 列，已拒绝查询以保护涉密记录",
                }

            # 强制软剔除过滤：写死在 SQL 中，不暴露为查询参数
            where = ["is_active = 1"]
            params: list[Any] = []
            if product_line:
                where.append("product_line = ?")
                params.append(product_line)
            if local_product_line:
                where.append("local_product_line = ?")
                params.append(local_product_line)
            if discipline:
                where.append("discipline = ?")
                params.append(discipline)
            if stage:
                where.append("stage = ?")
                params.append(stage)
            if severity:
                where.append("severity = ?")
                params.append(severity)
            kw = (keyword or "").strip()
            if kw:
                escaped = kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                where.append("(content LIKE ? ESCAPE '\\' OR project_hint LIKE ? ESCAPE '\\')")
                params.extend([f"%{escaped}%", f"%{escaped}%"])
            where_sql = " AND ".join(where)

            total = conn.execute(
                f"SELECT COUNT(*) FROM drawing_review_opinions WHERE {where_sql}", params
            ).fetchone()[0]

            rows = conn.execute(
                "SELECT record_id, year_hint, month_hint, product_line, local_product_line, "
                "discipline, stage, risk_type, severity, project_hint, branch, adopted, "
                "content, source_ref FROM drawing_review_opinions "
                f"WHERE {where_sql} "
                "ORDER BY year_hint DESC, month_hint DESC, record_id LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()

            facets = {
                "product_line": [
                    {"product_line": r[0], "local_product_line": r[1], "count": int(r[2])}
                    for r in conn.execute(
                        "SELECT product_line, local_product_line, COUNT(*) FROM drawing_review_opinions "
                        f"WHERE {where_sql} GROUP BY product_line, local_product_line ORDER BY 3 DESC",
                        params,
                    ).fetchall()
                ],
                "discipline": [
                    {"discipline": r[0], "count": int(r[1])}
                    for r in conn.execute(
                        "SELECT discipline, COUNT(*) FROM drawing_review_opinions "
                        f"WHERE {where_sql} GROUP BY discipline ORDER BY 2 DESC",
                        params,
                    ).fetchall()
                ],
                "severity": [
                    {"severity": r[0], "count": int(r[1])}
                    for r in conn.execute(
                        "SELECT severity, COUNT(*) FROM drawing_review_opinions "
                        f"WHERE {where_sql} GROUP BY severity ORDER BY 2 DESC",
                        params,
                    ).fetchall()
                ],
            }

            items = [dict(r) for r in rows]
            return {
                "available": True,
                "total": int(total),
                "offset": offset,
                "limit": limit,
                "returned": len(items),
                "items": items,
                "facets": facets,
                "notice": "已强制过滤 is_active = 1（涉密项目不参与召回）；"
                          "product_line 为图审口径编号，local_product_line 为知识库通用口径编号。",
            }
        finally:
            conn.close()

    @app.get("/api/platform/framework/live")
    def platform_framework_live(_: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        if not cfg.corpus_db_path.exists():
            return {"design_total": 0, "technical_total": 0, "science_total": 0, "drawing_review_opinions": 0, "technical_topics": []}
        conn = retriever._connect()
        try:
            doc_cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
            active_pred = "COALESCE(is_active, 1) = 1" if "is_active" in doc_cols else "1 = 1"
            has_dom = "management_domain" in doc_cols
            if has_dom:
                dom_rows = conn.execute(
                    f"SELECT COALESCE(NULLIF(management_domain, ''), '设计管理') AS dom, COUNT(*) AS cnt "
                    f"FROM documents WHERE {active_pred} GROUP BY dom"
                ).fetchall()
                dom_map = {str(r["dom"]): int(r["cnt"]) for r in dom_rows}
                topic_rows = conn.execute(
                    f"SELECT project_hint AS topic, COUNT(*) AS cnt "
                    f"FROM documents WHERE {active_pred} AND management_domain = '技术管理' AND COALESCE(project_hint, '') != '' "
                    f"GROUP BY project_hint"
                ).fetchall()
            else:
                total_d = conn.execute(f"SELECT COUNT(*) FROM documents WHERE {active_pred}").fetchone()[0]
                dom_map = {"设计管理": int(total_d)}
                topic_rows = []

            def _topic_sort_key(item: dict[str, Any]) -> tuple[int, str]:
                t = item["topic"]
                num_str = t.split("_", 1)[0]
                return (int(num_str) if num_str.isdigit() else 999, t)

            tech_topics = sorted(
                [{"topic": str(r["topic"]), "count": int(r["cnt"])} for r in topic_rows],
                key=_topic_sort_key,
            )
            dr_cnt = 0
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drawing_review_opinions'").fetchone():
                dr_cnt = int(conn.execute("SELECT COUNT(*) FROM drawing_review_opinions WHERE is_active = 1").fetchone()[0])
            return {
                "design_total": dom_map.get("设计管理", 0),
                "technical_total": dom_map.get("技术管理", 0),
                "science_total": dom_map.get("科技管理", 0),
                "drawing_review_opinions": dr_cnt,
                "technical_topics": tech_topics,
            }
        finally:
            conn.close()

    @app.get("/api/platform/library/{source_id}/evidence")
    def platform_library_evidence(
        source_id: str,
        _: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        if not cfg.corpus_db_path.exists():
            return {"items": []}
        conn = retriever._connect()
        try:
            # Respect soft-delete: refuse evidence for inactive documents.
            doc_cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
            if "is_active" in doc_cols:
                st = conn.execute(
                    "SELECT COALESCE(is_active, 1) FROM documents WHERE source_id = ?", (source_id,)
                ).fetchone()
                if st is not None and int(st[0]) == 0:
                    raise HTTPException(status_code=404, detail="该资料已软剔除")
            rows = conn.execute(
                "SELECT evidence_id, text, heading_path, location_json "
                "FROM chunks WHERE source_id = ? ORDER BY ordinal ASC LIMIT 100",
                (source_id,),
            ).fetchall()
            if not rows:
                raise HTTPException(status_code=404, detail="未找到该资料的片段")
            items = []
            for r in rows:
                try:
                    loc = json.loads(r["location_json"] or "{}")
                except Exception:
                    loc = {}
                items.append(
                    {
                        "evidence_id": r["evidence_id"],
                        "excerpt": r["text"],
                        "heading_path": r["heading_path"] or "",
                        "location": loc,
                    }
                )
            return {"items": items}
        finally:
            conn.close()

    @app.get("/api/platform/search")
    def platform_search(_: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        return {"items": [], "notice": "请前往「业务问答 (/ai)」使用全库智能检索与问答。"}

    # ---------------- Auth ----------------

    @app.post("/api/v2/auth/login")
    def login(body: LoginRequest, response: Response) -> dict[str, Any]:
        auth = store.authenticate(body.username, body.password)
        if not auth:
            raise HTTPException(status_code=401, detail="用户名或密码错误，或账号已停用")
        token, user = auth
        response.set_cookie(
            key=SESSION_COOKIE,
            value=token,
            httponly=True,
            samesite="lax",
            max_age=7 * 86400,
        )
        return {"token": token, "user": user}

    @app.post("/api/v2/auth/logout")
    def logout(response: Response, token: str | None = Depends(_extract_token)) -> dict[str, str]:
        if token:
            store.logout(token)
        response.delete_cookie(SESSION_COOKIE)
        return {"status": "ok"}

    @app.get("/api/v2/auth/me")
    def me(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        return {"user": user}

    # ---------------- Conversations ----------------

    @app.get("/api/v2/conversations")
    def list_conversations(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        return {"items": store.list_conversations(user["id"])}

    @app.post("/api/v2/conversations")
    def create_conversation(body: ConversationCreate, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        return store.create_conversation(user["id"], body.title)

    @app.get("/api/v2/conversations/{cid}")
    def get_conversation(cid: str, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        conv = store.get_conversation(user["id"], cid)
        if not conv:
            raise HTTPException(status_code=404, detail="会话不存在")
        return conv

    @app.delete("/api/v2/conversations/{cid}")
    def delete_conversation(cid: str, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, str]:
        if not store.delete_conversation(user["id"], cid):
            raise HTTPException(status_code=404, detail="会话不存在")
        return {"status": "deleted"}

    # ---------------- Chat (Sync & SSE Stream) ----------------

    def _prepare_turn(user: dict[str, Any], body: ChatRequest):
        allowed, reason = store.check_quota(user)
        if not allowed:
            raise HTTPException(status_code=429, detail=reason)

        cid = body.conversation_id
        history: list[dict[str, str]] = []
        is_first = False
        if cid:
            conv = store.get_conversation(user["id"], cid)
            if not conv:
                raise HTTPException(status_code=404, detail="会话不存在")
            history = [{"role": m["role"], "content": m["content"]} for m in conv["messages"]]
            is_first = len(history) == 0
        else:
            conv = store.create_conversation(user["id"], body.question[:28])
            cid = conv["id"]
            is_first = True

        store.add_message(
            user["id"],
            cid,
            "user",
            body.question,
            update_title=body.question[:28] if is_first else None,
        )

        rewritten = llm.rewrite_followup(body.question, history)
        blacklist = [r["pattern"] for r in store.list_blacklist()]
        retrieval = retriever.retrieve(rewritten, blacklist_patterns=blacklist, top_k_context=8)

        citations_pub = [
            {
                "citation_id": c.citation_id,
                "source_id": c.source_id,
                "file_name": c.file_name,
                "display_name": c.display_name,
                "heading_path": c.heading_path,
                "display_location": c.display_location,
                "page_num": c.page_num,
                "doc_type": c.doc_type,
                "excerpt": c.excerpt,
                "context_text": c.context_text,
                "score": c.score,
            }
            for c in retrieval.citations
        ]
        return cid, history, rewritten, retrieval, citations_pub

    @app.post("/api/v2/chat")
    def chat_sync(body: ChatRequest, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        t0 = time.perf_counter()
        cid, history, rewritten, retrieval, citations_pub = _prepare_turn(user, body)
        comp = llm.complete(body.question, retrieval.citations, history=history)
        total_ms = round((time.perf_counter() - t0) * 1000)

        meta = {
            "intent": retrieval.analysis.intent,
            "rewritten_question": rewritten,
            "timings_ms": {**retrieval.timings_ms, "llm_ms": comp.elapsed_ms, "total_ms": total_ms},
            "cost_cny": comp.cost_cny,
        }
        store.add_message(user["id"], cid, "assistant", comp.content, citations=citations_pub, meta=meta)
        store.record_usage(
            user_id=user["id"],
            conversation_id=cid,
            question=body.question,
            rewritten_question=rewritten,
            intent=retrieval.analysis.intent,
            cited_files=[c["display_name"] for c in citations_pub],
            prompt_tokens=comp.prompt_tokens,
            completion_tokens=comp.completion_tokens,
            cost_cny=comp.cost_cny,
            ttft_ms=total_ms,
            total_ms=total_ms,
        )
        return {
            "conversation_id": cid,
            "answer": comp.content,
            "citations": citations_pub,
            "meta": meta,
        }

    @app.post("/api/v2/chat/stream")
    async def chat_stream(body: ChatRequest, user: dict[str, Any] = Depends(get_current_user)) -> StreamingResponse:
        t0 = time.perf_counter()
        cid, history, rewritten, retrieval, citations_pub = _prepare_turn(user, body)

        def _sse(event: str, data: Any) -> str:
            return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        async def event_gen():
            yield _sse(
                "meta",
                {
                    "conversation_id": cid,
                    "intent": retrieval.analysis.intent,
                    "rewritten_question": rewritten,
                    "citations": citations_pub,
                    "retrieval_ms": retrieval.timings_ms.get("total_ms", 0),
                },
            )
            chunks_out: list[str] = []
            ttft_ms = 0
            pt = ct = 0
            cost = 0.0
            try:
                async for item in llm.stream(body.question, retrieval.citations, history=history):
                    if item["type"] == "delta":
                        if not chunks_out:
                            ttft_ms = round((time.perf_counter() - t0) * 1000)
                        chunks_out.append(item["text"])
                        yield _sse("delta", {"text": item["text"]})
                    elif item["type"] == "usage":
                        pt = item["prompt_tokens"]
                        ct = item["completion_tokens"]
                        cost = item["cost_cny"]

                full_answer = "".join(chunks_out).strip()
                total_ms = round((time.perf_counter() - t0) * 1000)
                if ttft_ms == 0:
                    ttft_ms = total_ms
                meta = {
                    "intent": retrieval.analysis.intent,
                    "rewritten_question": rewritten,
                    "timings_ms": {**retrieval.timings_ms, "ttft_ms": ttft_ms, "total_ms": total_ms},
                    "cost_cny": cost,
                }
                store.add_message(user["id"], cid, "assistant", full_answer, citations=citations_pub, meta=meta)
                store.record_usage(
                    user_id=user["id"],
                    conversation_id=cid,
                    question=body.question,
                    rewritten_question=rewritten,
                    intent=retrieval.analysis.intent,
                    cited_files=[c["display_name"] for c in citations_pub],
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    cost_cny=cost,
                    ttft_ms=ttft_ms,
                    total_ms=total_ms,
                    status="OK",
                )
                learn_mode = detect_learning_intent(body.question)
                if learn_mode:
                    draft = extract_card_draft(
                        cfg,
                        question=body.question,
                        answer=full_answer,
                        history=history,
                        mode=learn_mode,
                    )
                    yield _sse("growth_draft", {"draft": draft, "source_question": body.question})
                elif detect_knowledge_gap(body.question, full_answer, len(citations_pub)):
                    store.record_gap(body.question, user["id"], full_answer[:300])
                yield _sse("done", {"conversation_id": cid, "meta": meta})
            except Exception as exc:
                total_ms = round((time.perf_counter() - t0) * 1000)
                store.record_usage(
                    user_id=user["id"],
                    conversation_id=cid,
                    question=body.question,
                    rewritten_question=rewritten,
                    intent=retrieval.analysis.intent,
                    cited_files=[c["display_name"] for c in citations_pub],
                    prompt_tokens=0,
                    completion_tokens=0,
                    cost_cny=0.0,
                    ttft_ms=total_ms,
                    total_ms=total_ms,
                    status=f"ERROR:{type(exc).__name__}",
                )
                yield _sse("error", {"detail": f"生成失败：{exc}"})

        return StreamingResponse(event_gen(), media_type="text/event-stream")

    # ---------------- Admin ----------------

    @app.get("/api/v2/admin/users")
    def admin_list_users(_: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        return {"items": store.list_users()}

    @app.post("/api/v2/admin/users")
    def admin_create_user(body: UserCreate, _: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        try:
            return store.create_user(
                body.username, body.password, body.display_name, body.role, body.daily_limit
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"创建用户失败：{exc}")

    @app.patch("/api/v2/admin/users/{user_id}")
    def admin_update_user(user_id: str, body: UserUpdate, _: dict[str, Any] = Depends(require_admin)) -> dict[str, str]:
        store.update_user(
            user_id,
            is_active=body.is_active,
            daily_limit=body.daily_limit,
            password=body.password,
            role=body.role,
        )
        return {"status": "updated"}

    @app.get("/api/v2/admin/blacklist")
    def admin_list_blacklist(_: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        return {"items": store.list_blacklist()}

    @app.post("/api/v2/admin/blacklist")
    def admin_add_blacklist(body: BlacklistCreate, admin: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        try:
            return store.add_blacklist(body.pattern, body.note, admin["username"])
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"添加规则失败：{exc}")

    @app.delete("/api/v2/admin/blacklist/{rule_id}")
    def admin_del_blacklist(rule_id: str, _: dict[str, Any] = Depends(require_admin)) -> dict[str, str]:
        if not store.delete_blacklist(rule_id):
            raise HTTPException(status_code=404, detail="规则不存在")
        return {"status": "deleted"}

    @app.get("/api/v2/admin/usage")
    def admin_usage(_: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        return store.get_usage_summary()

    @app.post("/api/v2/admin/upload")
    def admin_upload(
        body: UploadFileRequest,
        _: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        cfg.ensure_dirs()
        safe_name = Path(body.file_name or "upload.txt").name
        dest = cfg.uploads_dir / safe_name
        try:
            content = base64.b64decode(body.content_base64, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"文件内容解码失败：{exc}")
        dest.write_bytes(content)
        try:
            return ingest_uploaded_file(
                dest,
                settings=cfg,
                model_manager=models,
                retriever=retriever,
                management_domain=body.management_domain,
                asset_scope=body.asset_scope,
                product_line=body.product_line,
                effective_status=body.effective_status,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # ---------------- Self-Growing Knowledge Cards & Gaps ----------------

    @app.get("/api/v2/cards/meta")
    def cards_meta(_: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        return {"management_domains": MANAGEMENT_DOMAINS, "product_lines": PRODUCT_LINES, "actions_13": ACTIONS_13}

    @app.post("/api/v2/cards/extract")
    def cards_extract(body: CardExtractRequest, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        history: list[dict[str, str]] = []
        if body.conversation_id:
            conv = store.get_conversation(user["id"], body.conversation_id)
            if conv:
                history = [{"role": m["role"], "content": m["content"]} for m in conv["messages"]]
        draft = extract_card_draft(
            cfg,
            question=body.question,
            answer=body.answer,
            history=history,
            mode=body.mode,
        )
        return {"draft": draft}

    @app.get("/api/v2/cards")
    def list_cards_endpoint(
        status: str | None = None,
        management_domain: str | None = None,
        product_line: str | None = None,
        action_13: str | None = None,
        user: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        if user.get("role") == "admin":
            items = store.list_cards(
                status=status or None,
                management_domain=management_domain or None,
                product_line=product_line or None,
                action_13=action_13 or None,
            )
        else:
            active = store.list_cards(
                status="ACTIVE",
                management_domain=management_domain or None,
                product_line=product_line or None,
                action_13=action_13 or None,
            )
            mine = store.list_cards(
                status="PENDING",
                management_domain=management_domain or None,
                product_line=product_line or None,
                action_13=action_13 or None,
                created_by=user["username"],
            )
            items = mine + active
        return {"items": items}

    @app.post("/api/v2/cards")
    def create_card_endpoint(body: CardCreateRequest, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        is_admin = user.get("role") == "admin"
        target_status = "ACTIVE" if (is_admin and body.publish_now) else "PENDING"
        card = store.create_card(
            title=body.title,
            content=body.content,
            card_kind=body.card_kind,
            management_domain=body.management_domain,
            project_name=body.project_name,
            product_line=body.product_line,
            action_13=body.action_13,
            effective_date=body.effective_date,
            replaces_hint=body.replaces_hint,
            status=target_status,
            source_question=body.source_question,
            source_conversation_id=body.source_conversation_id,
            created_by=user["username"],
            approved_by=user["username"] if target_status == "ACTIVE" else None,
        )
        if target_status == "ACTIVE":
            activate_card_in_corpus(card, settings=cfg, model_manager=models, retriever=retriever)
        return {"card": card, "activated": target_status == "ACTIVE"}

    @app.patch("/api/v2/admin/cards/{card_id}")
    def admin_update_card(
        card_id: str,
        body: CardUpdateRequest,
        admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        existing = store.get_card(card_id)
        if not existing:
            raise HTTPException(status_code=404, detail="知识卡不存在")
        updates = body.model_dump(exclude_none=True)
        if updates.get("status") == "ACTIVE":
            updates["approved_by"] = admin["username"]
        updated = store.update_card(card_id, **updates)
        assert updated is not None
        if updated["status"] == "ACTIVE":
            activate_card_in_corpus(updated, settings=cfg, model_manager=models, retriever=retriever)
        elif updated["status"] == "REVOKED" and existing["status"] == "ACTIVE":
            revoke_card_from_corpus(card_id, settings=cfg, retriever=retriever)
        return {"card": updated}

    @app.get("/api/v2/admin/cards/export.zip")
    def admin_export_cards(_: dict[str, Any] = Depends(require_admin)) -> Response:
        cards = store.list_cards(status="ACTIVE")
        zip_bytes = export_cards_markdown_zip(cards)
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="rag_v2_knowledge_cards.zip"'},
        )

    @app.get("/api/v2/admin/gaps")
    def admin_list_gaps(status: str = "OPEN", _: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        return {"items": store.list_gaps(status=status)}

    @app.post("/api/v2/admin/gaps/{gap_id}/resolve")
    def admin_resolve_gap(
        gap_id: str,
        body: GapResolveRequest,
        admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        gap = store.get_gap(gap_id)
        if not gap:
            raise HTTPException(status_code=404, detail="缺口记录不存在")
        card = store.create_card(
            title=body.title,
            content=body.content,
            card_kind="GAP_FILL",
            project_name=body.project_name,
            product_line=body.product_line,
            action_13=body.action_13,
            effective_date=body.effective_date,
            status="ACTIVE",
            source_question=gap["question"],
            created_by=admin["username"],
            approved_by=admin["username"],
        )
        activate_card_in_corpus(card, settings=cfg, model_manager=models, retriever=retriever)
        updated_gap = store.update_gap(gap_id, "RESOLVED", resolved_card_id=card["id"])
        return {"card": card, "gap": updated_gap}

    @app.patch("/api/v2/admin/gaps/{gap_id}")
    def admin_update_gap(
        gap_id: str,
        body: GapStatusRequest,
        _: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        gap = store.update_gap(gap_id, body.status)
        if not gap:
            raise HTTPException(status_code=404, detail="缺口记录不存在")
        return {"gap": gap}

    return app


app = None if os.getenv("RAG_V2_SKIP_DEFAULT_APP") == "1" else create_app()
