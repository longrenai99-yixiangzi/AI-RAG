"""Administrative workflow using approved local inputs."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.private_project_markers import required_project_marker as _private_value
from rag_v2.private_inputs import configured_path
from rag_v2.config import Settings  # noqa: E402


# 图审口径 -> 本地 rag_v2 通用产品线口径（PL14/PL15 为本轮新增受控值，见 tag_product_lines.py）
PL_MAP: dict[str, str] = {
    "PL01_商业办公": "PL01_商业办公",
    "PL02_医疗卫生": "PL02_医疗",
    "PL03_学校教育": "PL03_学校",
    "PL04_工业厂房与产业园": "PL06_厂房",
    "PL05_新能源与电力能源": "PL15_新能源与电力能源",
    "PL06_文体文旅与公建": "PL14_文体文旅与公建",
    "PL07_住宅与城市更新": "PL07_住宅",
    "PL08_物流仓储与供应链": "PL06_厂房",
    "PL10_市政与交通基础设施": "PL10_市政",
    "待核归属(涉密)": "",
}

DDL = """
CREATE TABLE IF NOT EXISTS drawing_review_opinions (
    record_id           TEXT PRIMARY KEY,
    chapter             TEXT,
    doc_type            TEXT,
    year_hint           TEXT,
    month_hint          TEXT,
    effective_status    TEXT,
    product_line        TEXT,              -- 图审口径编号（PL01..PL10 / 待核归属(涉密)）
    local_product_line  TEXT DEFAULT '',   -- 映射后的本地 rag_v2 通用口径，跨体系联查用
    discipline          TEXT,
    stage               TEXT,
    risk_type           TEXT,
    severity            TEXT,
    project_hint        TEXT,
    branch              TEXT,
    adopted             TEXT,
    is_active           INTEGER DEFAULT 1, -- 默认查询强制过滤 = 1
    exclude_reason      TEXT DEFAULT '',
    source_ref          TEXT,
    content             TEXT
)
"""

IDX = [
    ("idx_dro_active", "CREATE INDEX IF NOT EXISTS idx_dro_active ON drawing_review_opinions(is_active)"),
    ("idx_dro_pl", "CREATE INDEX IF NOT EXISTS idx_dro_pl ON drawing_review_opinions(product_line, is_active)"),
    ("idx_dro_pl_dis", "CREATE INDEX IF NOT EXISTS idx_dro_pl_dis ON drawing_review_opinions(product_line, discipline, is_active)"),
    ("idx_dro_local_pl", "CREATE INDEX IF NOT EXISTS idx_dro_local_pl ON drawing_review_opinions(local_product_line, is_active)"),
    ("idx_dro_project", "CREATE INDEX IF NOT EXISTS idx_dro_project ON drawing_review_opinions(project_hint)"),
    ("idx_dro_sev", "CREATE INDEX IF NOT EXISTS idx_dro_sev ON drawing_review_opinions(severity, is_active)"),
    ("idx_dro_year", "CREATE INDEX IF NOT EXISTS idx_dro_year ON drawing_review_opinions(year_hint, month_hint)"),
]

SENSITIVE = ["设计师姓名", "设计总监", "设计经理姓名", "责任人", "联系电话", "手机号", "身份证"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Import drawing review opinions JSONL.")
    parser.add_argument("--jsonl", type=Path)
    args = parser.parse_args()
    if args.jsonl is None:
        args.jsonl = configured_path('RAG_V2_REVIEW_JSONL')

    settings = Settings.load()
    db_path = settings.corpus_db_path
    rows = [json.loads(l) for l in args.jsonl.open(encoding="utf-8") if l.strip()]
    print(f"[读取] JSONL {len(rows)} 条")

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(DDL)
        for _, sql in IDX:
            conn.execute(sql)

        before = conn.execute("SELECT COUNT(*) FROM drawing_review_opinions").fetchone()[0]
        if before:
            print(f"[注意] 表内已有 {before} 条，将按 record_id 幂等覆盖")

        payload = []
        miss_pl = Counter()
        for r in rows:
            pl = (r.get("product_line") or "").strip()
            local = PL_MAP.get(pl)
            if local is None:
                miss_pl[pl] += 1
                local = ""
            payload.append(
                (
                    r["record_id"], r.get("chapter", ""), r.get("doc_type", ""),
                    str(r.get("year_hint", "")), r.get("month_hint", ""), r.get("effective_status", ""),
                    pl, local, r.get("discipline", ""), r.get("stage", ""), r.get("risk_type", ""),
                    r.get("severity", ""), r.get("project_hint", ""), r.get("branch", ""),
                    r.get("adopted", ""), int(r.get("is_active", 1)), r.get("exclude_reason", "") or "",
                    r.get("source_ref", ""), r.get("content", ""),
                )
            )
        if miss_pl:
            raise SystemExit(f"[中止] 存在未映射产品线：{dict(miss_pl)}")

        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "INSERT OR REPLACE INTO drawing_review_opinions (record_id, chapter, doc_type, year_hint, "
            "month_hint, effective_status, product_line, local_product_line, discipline, stage, risk_type, "
            "severity, project_hint, branch, adopted, is_active, exclude_reason, source_ref, content) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            payload,
        )
        conn.commit()

        # ---------- 校验 ----------
        total = conn.execute("SELECT COUNT(*) FROM drawing_review_opinions").fetchone()[0]
        active = conn.execute("SELECT COUNT(*) FROM drawing_review_opinions WHERE is_active=1").fetchone()[0]
        inactive = total - active
        tj = conn.execute(
            _private_value('m0105')
        ).fetchone()[0]
        tj_all = conn.execute(
            _private_value('m0085')
        ).fetchone()[0]
        projects = conn.execute(
            "SELECT COUNT(DISTINCT project_hint) FROM drawing_review_opinions WHERE is_active=1"
        ).fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(DISTINCT project_hint) FROM drawing_review_opinions "
            "WHERE is_active=1 AND (product_line='待核归属' OR product_line='待核归属(涉密)')"
        ).fetchone()[0]
        unmapped = conn.execute(
            "SELECT COUNT(*) FROM drawing_review_opinions WHERE is_active=1 AND local_product_line=''"
        ).fetchone()[0]

        print("\n===== drawing_review_opinions 校验 =====")
        print(f"总条数        : {total}")
        print(f"is_active=1   : {active}")
        print(f"is_active=0   : {inactive}")
        print(f"{_private_value('m0106')}{tj_all}  | 其中可召回(is_active=1): {tj}  <- 必须为 0")
        print(f"活跃项目数    : {projects}")
        print(f"待核归属项目  : {pending}  <- 必须为 0")
        print(f"未映射本地口径: {unmapped}  <- 必须为 0")
        print("\n--- 活跃记录产品线分布（图审口径 -> 本地口径）---")
        for r in conn.execute(
            "SELECT product_line, local_product_line, COUNT(*) n, COUNT(DISTINCT project_hint) p "
            "FROM drawing_review_opinions WHERE is_active=1 GROUP BY product_line, local_product_line "
            "ORDER BY n DESC"
        ):
            print(f"  {r[0]:26s} -> {r[1]:24s} {r[2]:5d} 条 / {r[3]:3d} 项目")

        # 隐私字段扫描
        hits = []
        for kw in SENSITIVE:
            c = conn.execute(
                "SELECT COUNT(*) FROM drawing_review_opinions WHERE content LIKE ? OR project_hint LIKE ?",
                (f"%{kw}%", f"%{kw}%"),
            ).fetchone()[0]
            if c:
                hits.append((kw, c))
        print(f"\n隐私字段命中: {hits if hits else '无'}")

        ok = (total == int(_private_value('m0107')) and active == int(_private_value('m0076')) and inactive == int(_private_value('m0077')) and tj == 0
              and projects == int(_private_value('m0108')) and pending == 0 and unmapped == 0 and not hits)
        print(f"\n结果: {'全部通过' if ok else '存在异常，请核查'}")
        if not ok:
            raise SystemExit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
