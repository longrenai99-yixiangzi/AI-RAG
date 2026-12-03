"""SQLite store for intranet auth, multi-turn conversations, blacklist rules, and budget ledger."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from rag_v2.config import Settings

TZ_CN = timezone(timedelta(hours=8))


def _now_iso() -> str:
    return datetime.now(TZ_CN).isoformat(timespec="seconds")


def _today_prefix() -> str:
    return datetime.now(TZ_CN).strftime("%Y-%m-%d")


def _month_prefix() -> str:
    return datetime.now(TZ_CN).strftime("%Y-%m")


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt_b = salt or os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt_b, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt_b.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, dk_hex = stored.split("$", 2)
        if scheme != "scrypt":
            return False
        calc = hash_password(password, bytes.fromhex(salt_hex))
        return hmac.compare_digest(calc, stored)
    except Exception:
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AppStore:
    """Thread-safe SQLite store for users, sessions, conversations, blacklist, and usage."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db_path = settings.app_db_path
        settings.ensure_dirs()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    display_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    daily_limit INTEGER NOT NULL DEFAULT 100,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    citations_json TEXT NOT NULL DEFAULT '[]',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS blacklist_rules (
                    id TEXT PRIMARY KEY,
                    pattern TEXT UNIQUE NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    created_by TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS usage_ledger (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    conversation_id TEXT,
                    question TEXT NOT NULL,
                    rewritten_question TEXT,
                    intent TEXT,
                    cited_files_json TEXT NOT NULL DEFAULT '[]',
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    cost_cny REAL NOT NULL DEFAULT 0.0,
                    ttft_ms INTEGER DEFAULT 0,
                    total_ms INTEGER DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'OK',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_conv_user ON conversations(user_id, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, created_at ASC);
                CREATE INDEX IF NOT EXISTS idx_usage_day ON usage_ledger(created_at);
                CREATE TABLE IF NOT EXISTS knowledge_cards (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    card_kind TEXT NOT NULL DEFAULT 'SUPPLEMENT',
                    management_domain TEXT NOT NULL DEFAULT '设计管理',
                    project_name TEXT NOT NULL DEFAULT '',
                    product_line TEXT NOT NULL DEFAULT '跨产品线公共',
                    action_13 TEXT NOT NULL DEFAULT '通用',
                    effective_date TEXT NOT NULL DEFAULT '',
                    replaces_hint TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    source_question TEXT NOT NULL DEFAULT '',
                    source_conversation_id TEXT,
                    created_by TEXT NOT NULL,
                    approved_by TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS knowledge_gaps (
                    id TEXT PRIMARY KEY,
                    question TEXT UNIQUE NOT NULL,
                    ask_count INTEGER NOT NULL DEFAULT 1,
                    last_user_id TEXT NOT NULL,
                    last_answer_preview TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    resolved_card_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cards_status ON knowledge_cards(status, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_gaps_status ON knowledge_gaps(status, ask_count DESC);
                """
            )
            kc_cols = {r[1] for r in conn.execute("PRAGMA table_info(knowledge_cards)").fetchall()}
            if "management_domain" not in kc_cols:
                conn.execute("ALTER TABLE knowledge_cards ADD COLUMN management_domain TEXT NOT NULL DEFAULT '设计管理'")
            count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if count == 0:
                if not self.settings.admin_default_password or not self.settings.user_default_password:
                    raise RuntimeError("Initial admin and user passwords must be configured before creating accounts")
                now = _now_iso()
                conn.execute(
                    "INSERT INTO users (id, username, display_name, password_hash, role, daily_limit, is_active, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "usr_admin",
                        "admin",
                        "知识库管理员",
                        hash_password(self.settings.admin_default_password),
                        "admin",
                        500,
                        1,
                        now,
                    ),
                )
                conn.execute(
                    "INSERT INTO users (id, username, display_name, password_hash, role, daily_limit, is_active, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "usr_user",
                        "user",
                        "内网同事",
                        hash_password(self.settings.user_default_password),
                        "user",
                        self.settings.user_daily_limit,
                        1,
                        now,
                    ),
                )
            conn.commit()
        finally:
            conn.close()

    # ---------------- Auth & Users ----------------

    def authenticate(self, username: str, password: str, ttl_days: int = 7) -> tuple[str, dict[str, Any]] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, username, display_name, password_hash, role, daily_limit, is_active "
                "FROM users WHERE username = ?",
                (username.strip(),),
            ).fetchone()
            if not row or not row["is_active"] or not verify_password(password, row["password_hash"]):
                return None
            token = secrets.token_urlsafe(32)
            now = datetime.now(TZ_CN)
            exp = (now + timedelta(days=ttl_days)).isoformat(timespec="seconds")
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (hash_token(token), row["id"], exp, now.isoformat(timespec="seconds")),
            )
            conn.commit()
            user = {
                "id": row["id"],
                "username": row["username"],
                "display_name": row["display_name"],
                "role": row["role"],
                "daily_limit": row["daily_limit"],
            }
            return token, user
        finally:
            conn.close()

    def get_user_by_token(self, token: str) -> dict[str, Any] | None:
        if not token:
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT u.id, u.username, u.display_name, u.role, u.daily_limit, u.is_active, s.expires_at "
                "FROM sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.token_hash = ?",
                (hash_token(token),),
            ).fetchone()
            if not row or not row["is_active"]:
                return None
            if datetime.fromisoformat(row["expires_at"]) <= datetime.now(TZ_CN):
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
                conn.commit()
                return None
            return {
                "id": row["id"],
                "username": row["username"],
                "display_name": row["display_name"],
                "role": row["role"],
                "daily_limit": row["daily_limit"],
            }
        finally:
            conn.close()

    def logout(self, token: str) -> None:
        if not token:
            return
        conn = self._connect()
        try:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
            conn.commit()
        finally:
            conn.close()

    def list_users(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, username, display_name, role, daily_limit, is_active, created_at "
                "FROM users ORDER BY created_at ASC"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def create_user(
        self,
        username: str,
        password: str,
        display_name: str,
        role: str = "user",
        daily_limit: int = 100,
    ) -> dict[str, Any]:
        uid = "usr_" + uuid.uuid4().hex[:12]
        now = _now_iso()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO users (id, username, display_name, password_hash, role, daily_limit, is_active, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                (uid, username.strip(), display_name.strip(), hash_password(password), role, daily_limit, now),
            )
            conn.commit()
            return {
                "id": uid,
                "username": username.strip(),
                "display_name": display_name.strip(),
                "role": role,
                "daily_limit": daily_limit,
                "is_active": 1,
                "created_at": now,
            }
        finally:
            conn.close()

    def update_user(
        self,
        user_id: str,
        *,
        is_active: bool | None = None,
        daily_limit: int | None = None,
        password: str | None = None,
        role: str | None = None,
    ) -> None:
        fields: list[str] = []
        vals: list[Any] = []
        if is_active is not None:
            fields.append("is_active = ?")
            vals.append(1 if is_active else 0)
        if daily_limit is not None:
            fields.append("daily_limit = ?")
            vals.append(int(daily_limit))
        if password:
            fields.append("password_hash = ?")
            vals.append(hash_password(password))
        if role in ("user", "admin"):
            fields.append("role = ?")
            vals.append(role)
        if not fields:
            return
        vals.append(user_id)
        conn = self._connect()
        try:
            conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", tuple(vals))
            conn.commit()
        finally:
            conn.close()

    # ---------------- Conversations ----------------

    def list_conversations(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, title, created_at, updated_at FROM conversations "
                "WHERE user_id = ? ORDER BY updated_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def create_conversation(self, user_id: str, title: str = "新对话") -> dict[str, Any]:
        cid = "conv_" + uuid.uuid4().hex[:12]
        now = _now_iso()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO conversations (id, user_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (cid, user_id, title[:100], now, now),
            )
            conn.commit()
            return {"id": cid, "title": title[:100], "created_at": now, "updated_at": now, "messages": []}
        finally:
            conn.close()

    def get_conversation(self, user_id: str, conversation_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            conv = conn.execute(
                "SELECT id, user_id, title, created_at, updated_at FROM conversations WHERE id = ? AND user_id = ?",
                (conversation_id, user_id),
            ).fetchone()
            if not conv:
                return None
            msgs = conn.execute(
                "SELECT id, role, content, citations_json, meta_json, created_at "
                "FROM messages WHERE conversation_id = ? ORDER BY created_at ASC",
                (conversation_id,),
            ).fetchall()
            return {
                "id": conv["id"],
                "title": conv["title"],
                "created_at": conv["created_at"],
                "updated_at": conv["updated_at"],
                "messages": [
                    {
                        "id": m["id"],
                        "role": m["role"],
                        "content": m["content"],
                        "citations": json.loads(m["citations_json"] or "[]"),
                        "meta": json.loads(m["meta_json"] or "{}"),
                        "created_at": m["created_at"],
                    }
                    for m in msgs
                ],
            }
        finally:
            conn.close()

    def delete_conversation(self, user_id: str, conversation_id: str) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute(
                "DELETE FROM conversations WHERE id = ? AND user_id = ?",
                (conversation_id, user_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def add_message(
        self,
        user_id: str,
        conversation_id: str,
        role: str,
        content: str,
        *,
        citations: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
        update_title: str | None = None,
    ) -> dict[str, Any]:
        mid = "msg_" + uuid.uuid4().hex[:12]
        now = _now_iso()
        conn = self._connect()
        try:
            own = conn.execute(
                "SELECT id FROM conversations WHERE id = ? AND user_id = ?",
                (conversation_id, user_id),
            ).fetchone()
            if not own:
                raise PermissionError("会话不存在或无权访问")
            conn.execute(
                "INSERT INTO messages (id, conversation_id, role, content, citations_json, meta_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    mid,
                    conversation_id,
                    role,
                    content,
                    json.dumps(citations or [], ensure_ascii=False),
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                ),
            )
            if update_title:
                conn.execute(
                    "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                    (update_title[:60], now, conversation_id),
                )
            else:
                conn.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ?",
                    (now, conversation_id),
                )
            conn.commit()
            return {"id": mid, "role": role, "content": content, "created_at": now}
        finally:
            conn.close()

    # ---------------- Blacklist ----------------

    def list_blacklist(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, pattern, note, created_at, created_by FROM blacklist_rules ORDER BY created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def add_blacklist(self, pattern: str, note: str, created_by: str) -> dict[str, Any]:
        rid = "bl_" + uuid.uuid4().hex[:10]
        now = _now_iso()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO blacklist_rules (id, pattern, note, created_at, created_by) VALUES (?, ?, ?, ?, ?)",
                (rid, pattern.strip(), note.strip(), now, created_by),
            )
            conn.commit()
            return {"id": rid, "pattern": pattern.strip(), "note": note.strip(), "created_at": now, "created_by": created_by}
        finally:
            conn.close()

    def delete_blacklist(self, rule_id: str) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute("DELETE FROM blacklist_rules WHERE id = ?", (rule_id,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    # ---------------- Quota & Ledger ----------------

    def check_quota(self, user: dict[str, Any]) -> tuple[bool, str]:
        day = _today_prefix()
        month = _month_prefix()
        conn = self._connect()
        try:
            user_calls = conn.execute(
                "SELECT COUNT(*) FROM usage_ledger WHERE user_id = ? AND created_at LIKE ? AND status = 'OK'",
                (user["id"], f"{day}%"),
            ).fetchone()[0]
            if user_calls >= int(user.get("daily_limit") or self.settings.user_daily_limit):
                return False, f"您今日提问次数已达上限（{user['daily_limit']}次）。"

            day_cost = conn.execute(
                "SELECT COALESCE(SUM(cost_cny), 0.0) FROM usage_ledger WHERE created_at LIKE ?",
                (f"{day}%",),
            ).fetchone()[0]
            if float(day_cost) >= self.settings.daily_budget_cny:
                return False, f"今日全库公网调用预算已达上限（¥{self.settings.daily_budget_cny:.2f}）。"

            month_cost = conn.execute(
                "SELECT COALESCE(SUM(cost_cny), 0.0) FROM usage_ledger WHERE created_at LIKE ?",
                (f"{month}%",),
            ).fetchone()[0]
            if float(month_cost) >= self.settings.monthly_budget_cny:
                return False, f"本月全库公网调用预算已达上限（¥{self.settings.monthly_budget_cny:.2f}）。"
            return True, ""
        finally:
            conn.close()

    def record_usage(
        self,
        *,
        user_id: str,
        conversation_id: str | None,
        question: str,
        rewritten_question: str,
        intent: str,
        cited_files: list[str],
        prompt_tokens: int,
        completion_tokens: int,
        cost_cny: float,
        ttft_ms: int,
        total_ms: int,
        status: str = "OK",
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO usage_ledger (id, user_id, conversation_id, question, rewritten_question, intent, "
                "cited_files_json, prompt_tokens, completion_tokens, cost_cny, ttft_ms, total_ms, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "use_" + uuid.uuid4().hex[:12],
                    user_id,
                    conversation_id,
                    question[:1000],
                    rewritten_question[:1000],
                    intent,
                    json.dumps(cited_files, ensure_ascii=False),
                    prompt_tokens,
                    completion_tokens,
                    cost_cny,
                    ttft_ms,
                    total_ms,
                    status,
                    _now_iso(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def get_usage_summary(self, limit: int = 50) -> dict[str, Any]:
        day = _today_prefix()
        month = _month_prefix()
        conn = self._connect()
        try:
            day_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(cost_cny), 0.0) AS cost FROM usage_ledger WHERE created_at LIKE ?",
                (f"{day}%",),
            ).fetchone()
            month_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(cost_cny), 0.0) AS cost FROM usage_ledger WHERE created_at LIKE ?",
                (f"{month}%",),
            ).fetchone()
            recent = conn.execute(
                "SELECT l.id, l.user_id, u.username, l.question, l.intent, l.cost_cny, "
                "l.prompt_tokens, l.completion_tokens, l.ttft_ms, l.total_ms, l.status, l.created_at "
                "FROM usage_ledger l LEFT JOIN users u ON u.id = l.user_id "
                "ORDER BY l.created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return {
                "today_requests": int(day_row["cnt"]),
                "today_cost_cny": round(float(day_row["cost"]), 4),
                "daily_budget_cny": self.settings.daily_budget_cny,
                "month_requests": int(month_row["cnt"]),
                "month_cost_cny": round(float(month_row["cost"]), 4),
                "monthly_budget_cny": self.settings.monthly_budget_cny,
                "recent": [dict(r) for r in recent],
            }
        finally:
            conn.close()

    # ---------------- Knowledge Cards & Gaps ----------------

    def create_card(
        self,
        *,
        title: str,
        content: str,
        card_kind: str = "SUPPLEMENT",
        management_domain: str = "设计管理",
        project_name: str = "",
        product_line: str = "跨产品线公共",
        action_13: str = "通用",
        effective_date: str = "",
        replaces_hint: str = "",
        status: str = "PENDING",
        source_question: str = "",
        source_conversation_id: str | None = None,
        created_by: str,
        approved_by: str | None = None,
    ) -> dict[str, Any]:
        cid = "card_" + uuid.uuid4().hex[:12]
        now = _now_iso()
        eff = effective_date.strip() or _today_prefix()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO knowledge_cards (id, title, content, card_kind, management_domain, project_name, product_line, action_13, "
                "effective_date, replaces_hint, status, source_question, source_conversation_id, created_by, approved_by, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    cid, title.strip(), content.strip(), card_kind, management_domain.strip() or "设计管理",
                    project_name.strip(), product_line.strip() or "跨产品线公共", action_13.strip() or "通用",
                    eff, replaces_hint.strip(), status, source_question[:1000],
                    source_conversation_id, created_by, approved_by, now, now,
                ),
            )
            conn.commit()
            return self.get_card(cid)  # type: ignore[return-value]
        finally:
            conn.close()

    def get_card(self, card_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM knowledge_cards WHERE id = ?", (card_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def list_cards(
        self,
        *,
        status: str | None = None,
        management_domain: str | None = None,
        product_line: str | None = None,
        action_13: str | None = None,
        created_by: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        vals: list[Any] = []
        if status:
            clauses.append("status = ?")
            vals.append(status)
        if management_domain:
            clauses.append("management_domain = ?")
            vals.append(management_domain)
        if product_line:
            clauses.append("product_line = ?")
            vals.append(product_line)
        if action_13:
            clauses.append("action_13 = ?")
            vals.append(action_13)
        if created_by:
            clauses.append("created_by = ?")
            vals.append(created_by)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM knowledge_cards {where} ORDER BY updated_at DESC",
                tuple(vals),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def update_card(self, card_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "title", "content", "card_kind", "management_domain", "project_name", "product_line",
            "action_13", "effective_date", "replaces_hint", "status", "approved_by",
        }
        sets: list[str] = []
        vals: list[Any] = []
        for k, v in fields.items():
            if k in allowed and v is not None:
                sets.append(f"{k} = ?")
                vals.append(v.strip() if isinstance(v, str) else v)
        if not sets:
            return self.get_card(card_id)
        sets.append("updated_at = ?")
        vals.append(_now_iso())
        vals.append(card_id)
        conn = self._connect()
        try:
            conn.execute(f"UPDATE knowledge_cards SET {', '.join(sets)} WHERE id = ?", tuple(vals))
            conn.commit()
            return self.get_card(card_id)
        finally:
            conn.close()

    def record_gap(self, question: str, user_id: str, answer_preview: str = "") -> None:
        q = question.strip()[:400]
        if not q:
            return
        now = _now_iso()
        conn = self._connect()
        try:
            existing = conn.execute("SELECT id, status FROM knowledge_gaps WHERE question = ?", (q,)).fetchone()
            if existing:
                if existing["status"] == "OPEN":
                    conn.execute(
                        "UPDATE knowledge_gaps SET ask_count = ask_count + 1, last_user_id = ?, "
                        "last_answer_preview = ?, updated_at = ? WHERE id = ?",
                        (user_id, answer_preview[:400], now, existing["id"]),
                    )
            else:
                gid = "gap_" + uuid.uuid4().hex[:12]
                conn.execute(
                    "INSERT INTO knowledge_gaps (id, question, ask_count, last_user_id, last_answer_preview, status, created_at, updated_at) "
                    "VALUES (?, ?, 1, ?, ?, 'OPEN', ?, ?)",
                    (gid, q, user_id, answer_preview[:400], now, now),
                )
            conn.commit()
        finally:
            conn.close()

    def list_gaps(self, status: str = "OPEN", limit: int = 100) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM knowledge_gaps WHERE status = ? ORDER BY ask_count DESC, updated_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_gap(self, gap_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM knowledge_gaps WHERE id = ?", (gap_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def update_gap(self, gap_id: str, status: str, resolved_card_id: str | None = None) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE knowledge_gaps SET status = ?, resolved_card_id = COALESCE(?, resolved_card_id), updated_at = ? WHERE id = ?",
                (status, resolved_card_id, _now_iso(), gap_id),
            )
            conn.commit()
            return self.get_gap(gap_id)
        finally:
            conn.close()
