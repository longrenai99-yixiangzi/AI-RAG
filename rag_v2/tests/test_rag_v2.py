"""Unit and integration tests for rag_v2."""
from __future__ import annotations
from app.private_project_markers import required_project_marker as _private_value

import dataclasses
import json
import os
import sqlite3
import tempfile
from pathlib import Path

os.environ["RAG_V2_SKIP_DEFAULT_APP"] = "1"

import numpy as np
from fastapi.testclient import TestClient

from rag_v2.config import Settings
from rag_v2.export_from_r25 import tokenize_for_fts
from rag_v2.llm_client import CompletionResult
from rag_v2.server import create_app


class FakeModelManager:
    def embed_query(self, text: str) -> np.ndarray:
        v = np.zeros(1024, dtype=np.float32)
        v[0] = 1.0
        return v

    def embed_documents(self, texts, max_length=1024):
        return [self.embed_query(t) for t in texts]

    def rerank(self, query: str, passages):
        return [1.0 - 0.1 * i for i in range(len(passages))]


class FakeLLMClient:
    def rewrite_followup(self, question: str, history):
        return question

    def complete(self, question: str, citations, *, history=None, temperature=0.1, max_tokens=1800):
        return CompletionResult(
            content=f"{_private_value('m0171')}{question} [1]",
            prompt_tokens=100,
            completion_tokens=20,
            total_tokens=120,
            cost_cny=0.0003,
            elapsed_ms=50,
        )

    async def stream(self, question: str, citations, *, history=None, temperature=0.1, max_tokens=1800):
        yield {"type": "delta", "text": f"{_private_value('m0172')}{question} "}
        yield {"type": "delta", "text": "[1]"}
        yield {"type": "usage", "prompt_tokens": 100, "completion_tokens": 20, "cost_cny": 0.0003}


def _build_fixture_corpus(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "corpus.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE documents (
            source_id TEXT PRIMARY KEY, document_id TEXT, file_name TEXT NOT NULL,
            display_name TEXT NOT NULL, file_type TEXT, rel_path TEXT,
            original_path_hint TEXT, source_version TEXT, doc_type TEXT,
            project_hint TEXT, year_hint TEXT, chunk_count INTEGER DEFAULT 0
        );
        CREATE TABLE chunks (
            row_idx INTEGER PRIMARY KEY, evidence_id TEXT UNIQUE NOT NULL, source_id TEXT NOT NULL,
            document_id TEXT, file_name TEXT NOT NULL, display_name TEXT NOT NULL,
            heading_path TEXT, section_id TEXT, parent_id TEXT, table_id TEXT,
            chunk_kind TEXT, text TEXT NOT NULL, display_location TEXT, page_num INTEGER,
            location_json TEXT, ordinal INTEGER, has_vec INTEGER DEFAULT 1
        );
        CREATE TABLE parents (
            parent_id TEXT PRIMARY KEY, source_id TEXT, heading_path TEXT, text TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            row_idx UNINDEXED, title_tokens, heading_tokens, body_tokens, tokenize='unicode61'
        );
        CREATE TABLE drawing_review_opinions (
            record_id TEXT PRIMARY KEY, chapter TEXT, doc_type TEXT, year_hint TEXT,
            month_hint TEXT, effective_status TEXT, product_line TEXT,
            local_product_line TEXT DEFAULT '', discipline TEXT, stage TEXT, risk_type TEXT,
            severity TEXT, project_hint TEXT, branch TEXT, adopted TEXT,
            is_active INTEGER DEFAULT 1, exclude_reason TEXT DEFAULT '', source_ref TEXT, content TEXT
        );
        """
    )
    conn.execute(
        _private_value('m0116')
    )
    conn.execute(
        _private_value('m0117')
    )
    conn.execute(
        _private_value('m0118')
    )
    conn.execute(
        _private_value('m0119')
    )
    conn.execute(
        _private_value('m0120')
    )
    conn.execute(
        "INSERT INTO chunks_fts VALUES (0, ?, ?, ?)",
        (tokenize_for_fts(_private_value('m0153')), tokenize_for_fts(_private_value('m0154')), tokenize_for_fts(_private_value('m0155'))),
    )
    conn.execute(
        "INSERT INTO chunks_fts VALUES (1, ?, ?, ?)",
        (tokenize_for_fts(_private_value('m0156')), tokenize_for_fts(_private_value('m0157')), tokenize_for_fts(_private_value('m0158'))),
    )

    # 图审明细夹具：3 条活跃 + 1 条涉密隔离（is_active=0，模拟保密项目）
    dre_rows = [
        ("DR-001", _private_value('m0095'), _private_value('m0125'), _private_value('m0126'), _private_value('m0127'), _private_value('m0128'),
         _private_value('m0129'), _private_value('m0130'), _private_value('m0131'), _private_value('m0132'), 1, "",
         _private_value('m0133')),
        ("DR-002", _private_value('m0095'), _private_value('m0125'), _private_value('m0134'), _private_value('m0127'), _private_value('m0135'),
         _private_value('m0136'), _private_value('m0137'), _private_value('m0131'), _private_value('m0138'), 1, "",
         _private_value('m0139')),
        ("DR-003", _private_value('m0097'), _private_value('m0140'), _private_value('m0141'), _private_value('m0142'),
         _private_value('m0143'), _private_value('m0144'), _private_value('m0145'), _private_value('m0146'), _private_value('m0132'), 1, "",
         _private_value('m0147')),
        ("DR-900", _private_value('m0148'), "", _private_value('m0126'), _private_value('m0127'), _private_value('m0149'),
         _private_value('m0129'), _private_value('m0093'), _private_value('m0150'), _private_value('m0138'), 0, _private_value('m0151'),
         _private_value('m0152')),
    ]
    conn.executemany(
        "INSERT INTO drawing_review_opinions (record_id, product_line, local_product_line, discipline, "
        "stage, risk_type, severity, project_hint, branch, adopted, is_active, exclude_reason, content) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        dre_rows,
    )
    conn.commit()
    conn.close()

    vecs = np.zeros((2, 1024), dtype=np.float16)
    vecs[0, 0] = 1.0
    vecs[1, 0] = 0.8
    with (data_dir / "embeddings.f16.npy").open("wb") as f:
        np.save(f, vecs)


def test_portable_config_and_auth_isolation():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings.load(data_dir=Path(tmp))
        assert cfg.data_dir == Path(tmp)
        _build_fixture_corpus(cfg.data_dir)
        app = create_app(cfg, model_manager=FakeModelManager(), llm_client=FakeLLMClient())
        try:
            with TestClient(app, client=('127.0.0.1', 50000)) as client:
                assert client.get("/health").json()["documents"] == 2
                assert client.get("/api/v2/conversations").status_code == 401

                # User login & role boundary
                r_user = client.post("/api/v2/auth/login", json={"username": "user", "password": cfg.user_default_password})
                assert r_user.status_code == 200
                assert client.get("/api/v2/admin/users").status_code == 403

                # User creates conversation & chats
                r_chat = client.post("/api/v2/chat", json={"question": _private_value('m0173')})
                assert r_chat.status_code == 200
                body = r_chat.json()
                assert body["citations"][0]["file_name"] == _private_value('m0164')
                assert _private_value('m0165') in body["citations"][0]["context_text"]  # table parent expanded!
                cid = body["conversation_id"]

                # Admin login & cross-user isolation
                r_admin = client.post("/api/v2/auth/login", json={"username": "admin", "password": cfg.admin_default_password})
                assert r_admin.status_code == 200
                assert client.get(f"/api/v2/conversations/{cid}").status_code == 404
                assert client.get("/api/v2/admin/usage").status_code == 200

                # Blacklist filtering
                r_bl = client.post("/api/v2/admin/blacklist", json={"pattern": _private_value('m0174'), "note": "test"})
                assert r_bl.status_code == 200
                r_chat2 = client.post("/api/v2/chat", json={"question": _private_value('m0175')})
                assert r_chat2.status_code == 200
                assert all(_private_value('m0176') not in c["file_name"] for c in r_chat2.json()["citations"])

                # Knowledge OS /api/platform/* compatibility & SPA routes
                st = client.get("/api/platform/state")
                assert st.status_code == 200 and st.json()["runtime"]["sources"] == 2
                lib = client.get("/api/platform/library?limit=5")
                assert lib.status_code == 200 and lib.json()["total"] == 2
                ev = client.get("/api/platform/library/SRC_1/evidence")
                assert ev.status_code == 200 and len(ev.json()["items"]) == 1
                fw = client.get("/framework")
                assert fw.status_code == 200 and "<!doctype html>" in fw.text.lower()
        finally:
            app.state.retriever.close()


def test_sse_streaming_and_quota():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings.load(data_dir=Path(tmp))
        _build_fixture_corpus(cfg.data_dir)
        app = create_app(cfg, model_manager=FakeModelManager(), llm_client=FakeLLMClient())
        try:
            with TestClient(app, client=('127.0.0.1', 50000)) as client:
                client.post("/api/v2/auth/login", json={"username": "user", "password": cfg.user_default_password})

                with client.stream("POST", "/api/v2/chat/stream", json={"question": _private_value('m0190')}) as resp:
                    assert resp.status_code == 200
                    raw = resp.read().decode("utf-8")
                    assert "event: meta" in raw
                    assert "event: delta" in raw
                    assert "event: done" in raw
        finally:
            app.state.retriever.close()


def test_intranet_cidr_guard():
    with tempfile.TemporaryDirectory() as tmp:
        base_cfg = Settings.load(data_dir=Path(tmp))
        cfg = dataclasses.replace(base_cfg, allowed_cidrs="10.0.0.0/8,192.168.0.0/16", trusted_proxy_cidrs="127.0.0.1/32")
        _build_fixture_corpus(cfg.data_dir)
        app = create_app(cfg, model_manager=FakeModelManager(), llm_client=FakeLLMClient())
        try:
            with TestClient(app, client=('127.0.0.1', 50000)) as client:
                r_priv = client.get("/health", headers={"X-Forwarded-For": "192.168.1.50"})
                assert r_priv.status_code == 200
                r_pub = client.get("/health", headers={"X-Forwarded-For": "8.8.8.8"})
                assert r_pub.status_code == 403
        finally:
            app.state.retriever.close()


def test_self_growth_lifecycle():
    import io, zipfile
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings.load(data_dir=Path(tmp))
        _build_fixture_corpus(cfg.data_dir)
        app = create_app(cfg, model_manager=FakeModelManager(), llm_client=FakeLLMClient())
        try:
            with TestClient(app, client=('127.0.0.1', 50000)) as client:
                # Regular user submits card -> PENDING (not retrieved yet)
                client.post("/api/v2/auth/login", json={"username": "user", "password": cfg.user_default_password})
                r_sub = client.post("/api/v2/cards", json={
                    "title": _private_value('m0177'),
                    "content": _private_value('m0178'),
                    "product_line": _private_value('m0179'),
                    "action_13": _private_value('m0180'),
                    "publish_now": True,
                })
                assert r_sub.status_code == 200 and r_sub.json()["activated"] is False
                card_id = r_sub.json()["card"]["id"]

                # Admin approves -> ACTIVE & searchable immediately
                client.post("/api/v2/auth/login", json={"username": "admin", "password": cfg.admin_default_password})
                r_app = client.patch(f"/api/v2/admin/cards/{card_id}", json={"status": "ACTIVE"})
                assert r_app.status_code == 200 and r_app.json()["card"]["status"] == "ACTIVE"
                r_q1 = client.post("/api/v2/chat", json={"question": _private_value('m0181')})
                assert any(_private_value('m0182') in c["display_name"] for c in r_q1.json()["citations"])

                # Export Obsidian ZIP
                r_zip = client.get("/api/v2/admin/cards/export.zip")
                assert r_zip.status_code == 200
                with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
                    assert len(zf.namelist()) == 1

                # Revoke card -> immediately gone from retrieval
                r_rev = client.patch(f"/api/v2/admin/cards/{card_id}", json={"status": "REVOKED"})
                assert r_rev.status_code == 200
                r_q2 = client.post("/api/v2/chat", json={"question": _private_value('m0181')})
                assert all(_private_value('m0182') not in c["display_name"] for c in r_q2.json()["citations"])

                # Knowledge gap record + admin resolve
                app.state.store.record_gap(_private_value('m0166'), "usr_user", _private_value('m0167'))
                gaps = client.get("/api/v2/admin/gaps").json()["items"]
                assert len(gaps) == 1
                r_res = client.post(f"/api/v2/admin/gaps/{gaps[0]['id']}/resolve", json={
                    "title": _private_value('m0183'),
                    "content": _private_value('m0184'),
                    "product_line": _private_value('m0185'),
                    "action_13": _private_value('m0186'),
                })
                assert r_res.status_code == 200 and r_res.json()["gap"]["status"] == "RESOLVED"
        finally:
            app.state.retriever.close()


def test_drawing_review_readonly_api():
    _private_value('m0109')
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings.load(data_dir=Path(tmp))
        _build_fixture_corpus(cfg.data_dir)
        app = create_app(cfg, model_manager=FakeModelManager(), llm_client=FakeLLMClient())
        try:
            with TestClient(app, client=('127.0.0.1', 50000)) as client:
                # 未登录必须 401
                assert client.get("/api/platform/drawing-review/opinions").status_code == 401

                client.post("/api/v2/auth/login", json={"username": "user", "password": cfg.user_default_password})

                # 默认查询：只返回 3 条活跃记录，涉密 DR-900 被强制过滤
                r = client.get("/api/platform/drawing-review/opinions")
                assert r.status_code == 200
                body = r.json()
                assert body["available"] is True
                assert body["total"] == 3, body
                assert body["returned"] == 3
                ids = {it["record_id"] for it in body["items"]}
                assert ids == {"DR-001", "DR-002", "DR-003"}
                assert "DR-900" not in ids

                # 每条结果同时包含图审口径与通用口径
                for it in body["items"]:
                    assert it["product_line"] and "local_product_line" in it
                d3 = next(it for it in body["items"] if it["record_id"] == "DR-003")
                assert d3["product_line"] == _private_value('m0097')
                assert d3["local_product_line"] == _private_value('m0140')

                # 按图审口径 product_line 筛选
                r_pl = client.get("/api/platform/drawing-review/opinions", params={"product_line": _private_value('m0095')})
                assert r_pl.json()["total"] == 2

                # 按通用口径 local_product_line 筛选（PL06_厂房 对应图审 PL04）
                r_lpl = client.get("/api/platform/drawing-review/opinions", params={"local_product_line": _private_value('m0140')})
                assert r_lpl.json()["total"] == 1
                assert r_lpl.json()["items"][0]["record_id"] == "DR-003"

                # 专业筛选：结构有 1 条活跃（涉密那条不得计入）
                r_dis = client.get("/api/platform/drawing-review/opinions", params={"discipline": _private_value('m0126')})
                assert r_dis.json()["total"] == 1

                # 风险等级筛选：高风险有 1 条活跃（涉密那条同为高风险，必须被排除）
                r_sev = client.get("/api/platform/drawing-review/opinions", params={"severity": _private_value('m0129')})
                assert r_sev.json()["total"] == 1
                assert r_sev.json()["items"][0]["record_id"] == "DR-001"

                # 阶段筛选
                r_stage = client.get("/api/platform/drawing-review/opinions", params={"stage": _private_value('m0142')})
                assert r_stage.json()["total"] == 1

                # 关键词命中 / 涉密关键词零命中
                r_kw = client.get("/api/platform/drawing-review/opinions", params={"keyword": _private_value('m0187')})
                assert r_kw.json()["total"] == 1
                r_secret = client.get("/api/platform/drawing-review/opinions", params={"keyword": _private_value('m0161')})
                assert r_secret.json()["total"] == 0
                assert r_secret.json()["items"] == []
                r_secret2 = client.get("/api/platform/drawing-review/opinions", params={"keyword": _private_value('m0176')})
                assert r_secret2.json()["total"] == 0

                # 组合筛选
                r_combo = client.get("/api/platform/drawing-review/opinions", params={
                    "product_line": _private_value('m0095'), "discipline": _private_value('m0134'), "severity": _private_value('m0136'),
                })
                assert r_combo.json()["total"] == 1
                assert r_combo.json()["items"][0]["record_id"] == "DR-002"

                # limit 边界：超上限截断到 200，下限 1
                assert client.get("/api/platform/drawing-review/opinions", params={"limit": 1000}).json()["limit"] == 200
                assert client.get("/api/platform/drawing-review/opinions", params={"limit": 0}).json()["limit"] == 1
                r_page = client.get("/api/platform/drawing-review/opinions", params={"limit": 2, "offset": 2})
                assert r_page.json()["returned"] == 1 and r_page.json()["total"] == 3

                # facets 同步反映筛选结果
                facets = client.get("/api/platform/drawing-review/opinions").json()["facets"]
                pl_facet = {f["product_line"]: f["count"] for f in facets["product_line"]}
                assert pl_facet == {_private_value('m0095'): 2, _private_value('m0097'): 1}
                assert {f["discipline"] for f in facets["discipline"]} == {_private_value('m0126'), _private_value('m0134'), _private_value('m0141')}
        finally:
            app.state.retriever.close()


def test_drawing_review_api_degrades_without_table():
    _private_value('m0110')
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings.load(data_dir=Path(tmp))
        _build_fixture_corpus(cfg.data_dir)
        conn = sqlite3.connect(str(cfg.corpus_db_path))
        conn.execute("DROP TABLE drawing_review_opinions")
        conn.commit()
        conn.close()
        app = create_app(cfg, model_manager=FakeModelManager(), llm_client=FakeLLMClient())
        try:
            with TestClient(app, client=('127.0.0.1', 50000)) as client:
                client.post("/api/v2/auth/login", json={"username": "user", "password": cfg.user_default_password})
                r = client.get("/api/platform/drawing-review/opinions")
                assert r.status_code == 200
                assert r.json()["available"] is False
                assert r.json()["items"] == []
        finally:
            app.state.retriever.close()


def test_three_management_domains_cards_meta():
    _private_value('m0111')
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings.load(data_dir=Path(tmp))
        _build_fixture_corpus(cfg.data_dir)
        app = create_app(cfg, model_manager=FakeModelManager(), llm_client=FakeLLMClient())
        try:
            with TestClient(app, client=('127.0.0.1', 50000)) as client:
                client.post("/api/v2/auth/login", json={"username": "admin", "password": cfg.admin_default_password})
                meta = client.get("/api/v2/cards/meta").json()
                assert _private_value('m0168') in meta["management_domains"]
                assert _private_value('m0169') in meta["management_domains"]
                r_create = client.post(
                    "/api/v2/cards",
                    json={
                        "title": _private_value('m0170'),
                        "content": _private_value('m0188'),
                        "management_domain": _private_value('m0168'),
                        "product_line": _private_value('m0189'),
                        "publish_now": True,
                    },
                )
                assert r_create.status_code == 200
                assert r_create.json()["card"]["management_domain"] == _private_value('m0168')
                r_list = client.get("/api/v2/cards", params={"management_domain": _private_value('m0168')})
                assert len(r_list.json()["items"]) == 1
                assert r_list.json()["items"][0]["title"] == _private_value('m0170')
        finally:
            app.state.retriever.close()


def test_drawing_review_sql_aggregation_in_chat():
    _private_value('m0112')
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings.load(data_dir=Path(tmp))
        _build_fixture_corpus(cfg.data_dir)
        app = create_app(cfg, model_manager=FakeModelManager(), llm_client=FakeLLMClient())
        try:
            res = app.state.retriever.retrieve(_private_value('m0159'))
            assert res.citations
            first = res.citations[0]
            assert first.source_id == "SQL_DRAWING_REVIEW_STATS"
            assert _private_value('m0160') in first.context_text
            assert _private_value('m0161') not in first.context_text
        finally:
            app.state.retriever.close()


def test_doc_inventory_sql_stats():
    _private_value('m0113')
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings.load(data_dir=Path(tmp))
        _build_fixture_corpus(cfg.data_dir)
        app = create_app(cfg, model_manager=FakeModelManager(), llm_client=FakeLLMClient())
        try:
            res = app.state.retriever.retrieve(_private_value('m0162'))
            assert res.citations
            first = res.citations[0]
            assert first.source_id == "SQL_DOC_INVENTORY_STATS"
            assert _private_value('m0163') in first.context_text
        finally:
            app.state.retriever.close()


def test_table_stats_annotation():
    _private_value('m0114')
    from rag_v2.retriever import _annotate_table_stats

    md = (
        _private_value('m0115')
    )
    out = _annotate_table_stats(md)
    assert _private_value('m0121') in out
    assert _private_value('m0122') in out
    assert _private_value('m0123') in out
    assert _private_value('m0124') not in out
