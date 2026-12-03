"""Administrative workflow using approved local inputs."""
from __future__ import annotations

import hashlib
import sqlite3
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.private_project_markers import required_project_marker as _private_value
from rag_v2.private_inputs import configured_path
from rag_v2.config import Settings  # noqa: E402

RAW = configured_path('RAG_V2_REVIEW_RAW_DIR')
BAC = configured_path('RAG_V2_REVIEW_BACKUP_DIR')

results: list[tuple[str, bool, str]] = []


def chk(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}\n        {detail}")


def md5(p: Path) -> str:
    h = hashlib.md5()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main() -> None:
    s = Settings.load()
    db = s.corpus_db_path
    npy = s.embeddings_path

    # ---------- 1. 备份完整 ----------
    baks = sorted(BAC.glob("corpus_*_pre_drawing_review.sqlite"))
    ok1 = False
    d1 = "未找到增量入库前备份"
    if baks:
        b = baks[-1]
        bc = sqlite3.connect(str(b))
        n = bc.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        nd = bc.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        bc.close()
        ok1 = n == int(_private_value('m0080')) and nd == int(_private_value('m0081'))
        d1 = f"{b.name} ({b.stat().st_size/1024/1024:.1f} MB) chunks={n} documents={nd}"
    chk("1. 备份完整（入库前 corpus 备份存在且为基线状态）", ok1, d1)
    base_bak = baks[-1] if baks else None

    conn = sqlite3.connect(str(db))
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    n_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    n_fts = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
    n_emb = np.load(npy, mmap_mode="r").shape[0]

    # ---------- 2. 向量对齐零破坏（含旧行号逐条比对） ----------
    detail2 = f"chunks={n_chunks} fts={n_fts} embeddings={n_emb}"
    ok2 = n_chunks == n_fts == n_emb
    if base_bak is not None and ok2:
        bc = sqlite3.connect(str(base_bak))
        old_pairs = bc.execute("SELECT row_idx, source_id FROM chunks ORDER BY row_idx").fetchall()
        bc.close()
        new_pairs = conn.execute(
            _private_value('m0082')
        ).fetchall()
        same = old_pairs == new_pairs
        ok2 = same and len(new_pairs) == int(_private_value('m0080'))
        detail2 += f" | 旧 39,591 行 row_idx→source_id 逐条一致={same}"
    chk("2. 向量对齐零破坏（三方行数相等 + 旧行号映射不变）", ok2, detail2)

    # ---------- 3. 原件零误删 ----------
    exp = {
        _private_value('m0070'): _private_value('m0072'),
        _private_value('m0071'): _private_value('m0073'),
    }
    ok3 = True
    parts = []
    for fn, h in exp.items():
        p = RAW / fn
        if not p.exists():
            ok3 = False
            parts.append(f"{fn} 缺失")
            continue
        cur = md5(p)
        good = cur == h
        ok3 = ok3 and good
        parts.append(f"{fn} {p.stat().st_size/1024/1024:.2f}MB md5{'一致' if good else '不一致'}")
    chk("3. 原件零误删（两份原始 Excel 完整存档且哈希一致）", ok3, " | ".join(parts))

    # ---------- 4. 隐私与涉密零泄露 ----------

    # 「项目设计总监」为表格列名/岗位名词（如 EPC 项目清单原生合并格 T2:T3=项目设计总监），
    # 不属个人姓名，不计入泄露；图审意见正文中「设计总工的姓名」为意见内容本身，无具体人名。
    leak_terms = ["设计师姓名", "人员汇总"]
    leaks = {}
    for t in leak_terms:
        c = conn.execute("SELECT COUNT(*) FROM chunks WHERE text LIKE ?", (f"%{t}%",)).fetchone()[0]
        if c:
            leaks[t] = c
    # 图审域：非知识统计表不得入库
    dro_leaks = {}
    for t in ["人员汇总", "设计师姓名", "入图率统计", "风险统计台账"]:
        c = conn.execute(
            "SELECT COUNT(*) FROM drawing_review_opinions WHERE content LIKE ? OR project_hint LIKE ?",
            (f"%{t}%", f"%{t}%"),
        ).fetchone()[0]
        if c:
            dro_leaks[t] = c
    tj_chunks = conn.execute(_private_value('m0083')).fetchone()[0]
    tj_in_doc = conn.execute(_private_value('m0084')).fetchone()[0]
    tj_total = conn.execute(_private_value('m0085')).fetchone()[0]
    tj_active = conn.execute(
        _private_value('m0086')
    ).fetchone()[0]
    ok4 = not leaks and not dro_leaks and tj_chunks == 0 and tj_in_doc == 0 and tj_total == int(_private_value('m0074')) and tj_active == 0
    chk(
        "4. 隐私与涉密零泄露",
        ok4,
        f"正文隐私词={leaks or '无'} | 图审域非知识表={dro_leaks or '无'}{_private_value('m0075')}{tj_chunks} | 图审表天津={tj_total}条/可召回={tj_active}",
    )

    # ---------- 5. 产品线与年份达标 ----------
    dro_total = conn.execute("SELECT COUNT(*) FROM drawing_review_opinions").fetchone()[0]
    dro_no_year = conn.execute(
        "SELECT COUNT(*) FROM drawing_review_opinions WHERE year_hint IS NULL OR TRIM(year_hint)=''"
    ).fetchone()[0]
    card_no_year = conn.execute(
        "SELECT COUNT(*) FROM documents WHERE source_id LIKE 'SRC_DRW%' "
        "AND (year_hint IS NULL OR TRIM(year_hint)='')"
    ).fetchone()[0]
    n_cards = conn.execute("SELECT COUNT(*) FROM documents WHERE source_id LIKE 'SRC_DRW%'").fetchone()[0]
    dro_pending = conn.execute(
        "SELECT COUNT(DISTINCT project_hint) FROM drawing_review_opinions "
        "WHERE is_active=1 AND (product_line LIKE '待核归属%' OR product_line='')"
    ).fetchone()[0]
    dro_projects = conn.execute(
        "SELECT COUNT(DISTINCT project_hint) FROM drawing_review_opinions WHERE is_active=1"
    ).fetchone()[0]
    ok5 = dro_no_year == 0 and card_no_year == 0 and dro_pending == 0 and n_cards == 10
    chk(
        "5. 产品线与年份达标（图审域 year_hint 100% + 待核归属 0）",
        ok5,
        f"图审明细 {dro_total} 条缺年份={dro_no_year} | 知识卡 {n_cards} 份缺年份={card_no_year} | "
        f"活跃项目={dro_projects} 待核归属={dro_pending}",
    )

    # ---------- 5b. 软剔除与双层数据一致性 ----------
    dro_active = conn.execute("SELECT COUNT(*) FROM drawing_review_opinions WHERE is_active=1").fetchone()[0]
    dro_inact = dro_total - dro_active
    pl_cnt = conn.execute(
        "SELECT COUNT(DISTINCT product_line) FROM drawing_review_opinions WHERE is_active=1"
    ).fetchone()[0]
    ok5b = dro_active == int(_private_value('m0076')) and dro_inact == int(_private_value('m0077')) and pl_cnt == int(_private_value('m0078'))
    chk(
        "5b. 有效记录与软剔除口径一致",
        ok5b,
        f"有效={dro_active} 软剔除={dro_inact} 活跃产品线={pl_cnt}{_private_value('m0079')}",
    )

    # ---------- 附：全库 year_hint 与 is_active 基线 ----------
    tot_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    miss_year = conn.execute(
        "SELECT COUNT(*) FROM documents WHERE year_hint IS NULL OR TRIM(year_hint)=''"
    ).fetchone()[0]
    act_docs = conn.execute("SELECT COUNT(*) FROM documents WHERE COALESCE(is_active,1)=1").fetchone()[0]
    print(
        f"\n[基线] 全库 documents={tot_docs} 启用={act_docs} 软剔除={tot_docs-act_docs} "
        f"year_hint缺失={miss_year} ({miss_year/tot_docs:.2%})"
    )

    conn.close()

    print("\n" + "=" * 60)
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"自检结果：{passed}/{len(results)} 项通过")
    for n, ok, _ in results:
        print(f"  {'✓' if ok else '✗'} {n}")
    if passed != len(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
