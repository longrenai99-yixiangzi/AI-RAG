"""Self-growing knowledge cards: dialogue extraction, instant vector activation, revocation & Obsidian export."""
from __future__ import annotations

import io
import json
import re
import sqlite3
import threading
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import numpy as np

from rag_v2.config import Settings
from rag_v2.export_from_r25 import tokenize_for_fts

TZ_CN = timezone(timedelta(hours=8))
_CARD_LOCK = threading.Lock()

MANAGEMENT_DOMAINS = [
    "设计管理",
    "技术管理",
    "科技管理",
]

PRODUCT_LINES = [
    "不适用(非产品线)",
    "跨产品线公共",
    "商业办公",
    "医疗",
    "学校",
    "体育场馆",
    "数据中心",
    "厂房",
    "住宅",
    "铁路",
    "公路",
    "市政",
    "水务环保",
    "地铁",
    "新能源—光伏",
    "风电/储能(单列)",
]

ACTIONS_13 = [
    "通用",
    "需求管理-设计输入与交底",
    "需求管理-交付标准确定",
    "需求管理-设计任务书编制",
    "任务管理-设计计划管理",
    "任务管理-设计资源配置",
    "过程管理-设计策划与价值创造",
    "过程管理-限额设计与概算控制",
    "过程管理-设计方案比选",
    "过程管理-图纸审查与质量管理",
    "过程管理-设计接口与提资管理",
    "过程管理-报批报建与合规管理",
    "成果管理-设计成果交付与归档",
    "成果管理-设计复盘与经验总结",
]

LEARNING_SIGNAL_RE = re.compile(
    r"(?:不对|错了|有误|改成|改为|更新为|最新是|实际上是|更正一下|纠正一下|补充一下|记住|记下来|最新进展|最新口径)"
)

GAP_SIGNAL_RE = re.compile(
    r"(?:未提及|未在现有知识库中检索到|没有收录|暂无记录|现有检索资料中未|未查到|未找到相关)"
)


def detect_learning_intent(question: str) -> str | None:
    q = (question or "").strip()
    if not LEARNING_SIGNAL_RE.search(q):
        return None
    if any(k in q for k in ("不对", "错了", "有误", "改成", "改为", "更新为", "更正", "纠正", "实际上是")):
        return "CORRECTION"
    return "SUPPLEMENT"


def detect_knowledge_gap(question: str, answer: str, citations_count: int) -> bool:
    if len((question or "").strip()) < 4:
        return False
    if detect_learning_intent(question):
        return False
    if citations_count == 0:
        return True
    return bool(GAP_SIGNAL_RE.search(answer or ""))


def _today_str() -> str:
    return datetime.now(TZ_CN).strftime("%Y-%m-%d")


def extract_card_draft(
    settings: Settings,
    *,
    question: str,
    answer: str,
    history: list[dict[str, str]] | None = None,
    mode: str = "SUPPLEMENT",
) -> dict[str, Any]:
    """Extract a structured knowledge card draft via LLM with safe fallback."""
    fallback = {
        "title": (question or "对话沉淀知识")[:40].strip(),
        "content": (answer if mode == "CURATED_QA" else question).strip()[:1200],
        "card_kind": mode,
        "management_domain": "设计管理",
        "project_name": "",
        "product_line": "跨产品线公共",
        "action_13": "通用",
        "effective_date": _today_str(),
        "replaces_hint": "",
    }
    if not settings.api_ready:
        return fallback

    hist_snippet = "\n".join(
        f"{m['role']}: {m['content'][:300]}" for m in (history or [])[-4:]
    )
    prompt = (
        "你是企业知识库知识治理助手。请根据以下对话内容，提炼一张标准、可直接检索复用的中文【知识卡】JSON。\n"
        f"可选管理域：{json.dumps(MANAGEMENT_DOMAINS, ensure_ascii=False)}\n"
        f"可选产品线：{json.dumps(PRODUCT_LINES, ensure_ascii=False)}\n"
        f"可选设计管理动作：{json.dumps(ACTIONS_13, ensure_ascii=False)}\n"
        "严格只输出一个 JSON 对象，字段如下：\n"
        '{"title":"简洁标题(<=30字)","content":"完整、准确、可独立理解的事实/结论/方法正文",'
        '"management_domain":"从可选管理域选一项(施工方案/深化设计选技术管理,课题/工法/专利选科技管理,其余选设计管理)",'
        '"project_name":"关联项目名称(无则空字符串)","product_line":"从可选产品线选一项",'
        '"action_13":"从可选设计管理动作选一项","effective_date":"YYYY-MM-DD",'
        '"replaces_hint":"若为纠错更新，简述替代了哪项旧口径或旧文件(无则空字符串)"}\n\n'
        f"模式：{mode}\n"
        f"近期对话：\n{hist_snippet}\n\n"
        f"最新用户消息：{question}\n"
        f"AI回复：\n{answer[:1200]}"
    )
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(25.0, connect=10.0)}
    if settings.http_proxy:
        kwargs["proxy"] = settings.http_proxy
    try:
        with httpx.Client(**kwargs) as client:
            resp = client.post(
                f"{settings.api_base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": settings.chat_model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.1,
                    "max_tokens": 1024,
                },
            )
            resp.raise_for_status()
            raw = (resp.json()["choices"][0]["message"]["content"] or "").strip()
        m = re.search(r"\{[\s\S]*\}", raw)
        if not m:
            return fallback
        parsed = json.loads(m.group(0))
        dom = parsed.get("management_domain")
        pl = parsed.get("product_line")
        act = parsed.get("action_13")
        return {
            "title": str(parsed.get("title") or fallback["title"])[:60],
            "content": str(parsed.get("content") or fallback["content"])[:4000],
            "card_kind": mode,
            "management_domain": dom if dom in MANAGEMENT_DOMAINS else "设计管理",
            "project_name": str(parsed.get("project_name") or "")[:80],
            "product_line": pl if pl in PRODUCT_LINES else "跨产品线公共",
            "action_13": act if act in ACTIONS_13 else "通用",
            "effective_date": str(parsed.get("effective_date") or _today_str())[:20],
            "replaces_hint": str(parsed.get("replaces_hint") or "")[:200],
        }
    except Exception:
        return fallback


def _format_card_text(card: dict[str, Any]) -> str:
    parts = [f"【最新已审核知识卡】{card['title']}"]
    meta_bits = []
    if card.get("management_domain"):
        meta_bits.append(f"管理域：{card['management_domain']}")
    if card.get("project_name"):
        meta_bits.append(f"关联项目：{card['project_name']}")
    if card.get("product_line"):
        meta_bits.append(f"产品线：{card['product_line']}")
    if card.get("action_13"):
        meta_bits.append(f"业务动作：{card['action_13']}")
    if card.get("effective_date"):
        meta_bits.append(f"生效日期：{card['effective_date']}")
    if meta_bits:
        parts.append(" | ".join(meta_bits))
    if card.get("replaces_hint"):
        parts.append(f"口径更新说明：{card['replaces_hint']}")
    parts.append(card["content"])
    return "\n".join(parts)


def activate_card_in_corpus(
    card: dict[str, Any],
    *,
    settings: Settings,
    model_manager: Any,
    retriever: Any,
) -> dict[str, Any]:
    """Embed and upsert an approved knowledge card into corpus.sqlite + embeddings.f16.npy."""
    formatted = _format_card_text(card)
    vec = model_manager.embed_documents([formatted], max_length=1024)[0].astype(np.float16)
    src_id = f"KB_CARD_{card['id']}"
    doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, src_id))
    fname = f"知识卡-{card['title']}.md"
    dname = f"【最新已审核知识卡】{card['title']}"
    heading = f"{card.get('product_line', '')} > {card.get('action_13', '')}".strip(" >")

    with _CARD_LOCK:
        conn = sqlite3.connect(str(settings.corpus_db_path), check_same_thread=False)
        try:
            existing = conn.execute(
                "SELECT row_idx FROM chunks WHERE source_id = ?", (src_id,)
            ).fetchone()
            doc_cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
            dom = card.get("management_domain") or "设计管理"
            pl_val = card.get("product_line") or ""
            cols = [
                "source_id", "document_id", "file_name", "display_name", "file_type", "rel_path",
                "original_path_hint", "source_version", "doc_type", "project_hint", "year_hint", "chunk_count",
            ]
            vals: list[Any] = [
                src_id, doc_id, fname, dname, ".md", f"cards/{fname}", f"cards/{fname}",
                card["updated_at"], "对话知识卡", card.get("project_name") or "",
                (card.get("effective_date") or "")[:4], 1,
            ]
            for c_name, c_val in {
                "management_domain": dom,
                "product_line": pl_val,
                "asset_scope": "非产品线(制度/报告/通用)" if pl_val in ("", "不适用(非产品线)", "跨产品线公共") else "产品线资料",
                "effective_status": "现行有效",
                "is_active": 1,
            }.items():
                if c_name in doc_cols:
                    cols.append(c_name)
                    vals.append(c_val)
            conn.execute(
                f"INSERT OR REPLACE INTO documents ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                tuple(vals),
            )
            if existing:
                ridx = int(existing[0])
                conn.execute(
                    "UPDATE chunks SET file_name=?, display_name=?, heading_path=?, text=?, "
                    "display_location=?, has_vec=1 WHERE row_idx=?",
                    (fname, dname, heading, formatted, f"知识卡 · {card.get('effective_date', '')}", ridx),
                )
                conn.execute("DELETE FROM chunks_fts WHERE row_idx=?", (ridx,))
                conn.execute(
                    "INSERT INTO chunks_fts (row_idx, title_tokens, heading_tokens, body_tokens) VALUES (?, ?, ?, ?)",
                    (
                        ridx,
                        tokenize_for_fts(f"{fname} {card.get('project_name', '')}"),
                        tokenize_for_fts(heading),
                        tokenize_for_fts(formatted),
                    ),
                )
                conn.commit()
                if settings.embeddings_path.exists():
                    mat = np.array(np.load(settings.embeddings_path))
                    if ridx < mat.shape[0] and mat.shape[1] == vec.shape[0]:
                        mat[ridx] = vec
                        tmp_npy = settings.embeddings_path.with_suffix(".npy.tmp")
                        with tmp_npy.open("wb") as f:
                            np.save(f, mat)
                        retriever.close()
                        tmp_npy.replace(settings.embeddings_path)
            else:
                max_row = conn.execute("SELECT COALESCE(MAX(row_idx), -1) FROM chunks").fetchone()[0]
                ridx = int(max_row) + 1
                eid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{src_id}:0"))
                conn.execute(
                    "INSERT INTO chunks (row_idx, evidence_id, source_id, document_id, file_name, display_name, "
                    "heading_path, section_id, parent_id, table_id, chunk_kind, text, display_location, "
                    "page_num, location_json, ordinal, has_vec) VALUES (?, ?, ?, ?, ?, ?, ?, '', NULL, NULL, 'card', ?, ?, NULL, '{}', 0, 1)",
                    (ridx, eid, src_id, doc_id, fname, dname, heading, formatted, f"知识卡 · {card.get('effective_date', '')}"),
                )
                conn.execute(
                    "INSERT INTO chunks_fts (row_idx, title_tokens, heading_tokens, body_tokens) VALUES (?, ?, ?, ?)",
                    (
                        ridx,
                        tokenize_for_fts(f"{fname} {card.get('project_name', '')}"),
                        tokenize_for_fts(heading),
                        tokenize_for_fts(formatted),
                    ),
                )
                conn.commit()
                new_row = vec.reshape(1, -1)
                if settings.embeddings_path.exists():
                    old_mat = np.array(np.load(settings.embeddings_path))
                    if old_mat.shape[1] != new_row.shape[1]:
                        raise ValueError(f"Vector dim mismatch: index={old_mat.shape[1]}, card={new_row.shape[1]}")
                    combined = np.concatenate([old_mat, new_row], axis=0)
                else:
                    combined = new_row
                tmp_npy = settings.embeddings_path.with_suffix(".npy.tmp")
                with tmp_npy.open("wb") as f:
                    np.save(f, combined)
                retriever.close()
                tmp_npy.replace(settings.embeddings_path)
        finally:
            conn.close()
        retriever.reload()
    return {"source_id": src_id, "row_idx": ridx}


def revoke_card_from_corpus(
    card_id: str,
    *,
    settings: Settings,
    retriever: Any,
) -> None:
    """Immediately remove a knowledge card from FTS5 & dense retrieval without rewriting .npy."""
    src_id = f"KB_CARD_{card_id}"
    with _CARD_LOCK:
        if settings.corpus_db_path.exists():
            conn = sqlite3.connect(str(settings.corpus_db_path), check_same_thread=False)
            try:
                rows = conn.execute("SELECT row_idx FROM chunks WHERE source_id = ?", (src_id,)).fetchall()
                for (ridx,) in rows:
                    conn.execute("DELETE FROM chunks_fts WHERE row_idx = ?", (int(ridx),))
                conn.execute("UPDATE chunks SET has_vec = 0 WHERE source_id = ?", (src_id,))
                conn.execute("UPDATE documents SET doc_type = 'REVOKED_CARD' WHERE source_id = ?", (src_id,))
                conn.commit()
            finally:
                conn.close()
        retriever.reload()


def export_cards_markdown_zip(cards: list[dict[str, Any]]) -> bytes:
    """Build an in-memory ZIP archive of Obsidian-compatible Markdown files."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for c in cards:
            safe_title = re.sub(r'[\\/:*?"<>|\s]+', "_", c["title"]).strip("_")[:40] or c["id"]
            fname = f"{c.get('effective_date') or 'undated'}_{safe_title}_{c['id'][-6:]}.md"
            yaml_title = c["title"].replace('"', "")
            md = (
                "---\n"
                f"id: {c['id']}\n"
                f"title: \"{yaml_title}\"\n"
                f"card_kind: {c.get('card_kind', '')}\n"
                f"management_domain: \"{c.get('management_domain', '设计管理')}\"\n"
                f"product_line: \"{c.get('product_line', '')}\"\n"
                f"action_13: \"{c.get('action_13', '')}\"\n"
                f"project_name: \"{c.get('project_name', '')}\"\n"
                f"effective_date: \"{c.get('effective_date', '')}\"\n"
                f"replaces_hint: \"{c.get('replaces_hint', '')}\"\n"
                f"status: {c.get('status', '')}\n"
                f"created_by: {c.get('created_by', '')}\n"
                f"approved_by: {c.get('approved_by') or ''}\n"
                f"updated_at: {c.get('updated_at', '')}\n"
                "---\n\n"
                f"# {c['title']}\n\n"
                f"{c['content']}\n"
            )
            if c.get("source_question"):
                md += f"\n> 来源提问：{c['source_question']}\n"
            zf.writestr(fname, md.encode("utf-8"))
    return buf.getvalue()
