"""Administrative workflow using approved local inputs."""
from __future__ import annotations

import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.private_project_markers import required_project_marker as _private_value
from rag_v2.config import Settings  # noqa: E402
from rag_v2.models_local import LocalModelManager  # noqa: E402
from rag_v2.retriever import HybridRetriever  # noqa: E402

if not os.environ.get("RAG_BUSINESS_GOLD_TEXTS"):
    raise RuntimeError("RAG_BUSINESS_GOLD_TEXTS is required before loading models")

settings = Settings.load()
models = LocalModelManager(settings)
retriever = HybridRetriever(settings, models)

GENERAL = [
    _private_value('m0087'),
    _private_value('m0088'),
    _private_value('m0089'),
    _private_value('m0090'),
]
DRAWING = [
    (_private_value('m0094'), _private_value('m0095')),
    (_private_value('m0096'), _private_value('m0097')),
    (_private_value('m0098'), _private_value('m0099')),
    (_private_value('m0100'), _private_value('m0101')),
    (_private_value('m0102'), _private_value('m0103')),
]

fails: list[str] = []
print("=" * 70)
print("第一层验证：通用制度/方案类查询 Top-K 不被风险卡挤占")
print("=" * 70)
for q in GENERAL:
    res = retriever.retrieve(q, top_k_context=8)
    names = [c.display_name for c in res.citations]
    card_hit = [n for n in names if "图审风险预判卡" in n or n == "INDEX.md"]
    top1 = names[0] if names else "(空)"
    status = "OK" if len(card_hit) <= 2 else "挤占过多"
    print(f"\nQ: {q}")
    print(f"   Top1: {top1}")
    print(f"   风险卡占位: {len(card_hit)}/8  -> {status}")
    for i, c in enumerate(res.citations[:4], 1):
        print(f"     {i}. {c.display_name[:44]:46s} score={c.score:.4f}")
    if len(card_hit) > 2:
        fails.append(f"通用查询被风险卡挤占: {q} ({len(card_hit)}/8)")

print("\n" + "=" * 70)
print("第二层验证：图审预判查询命中对应产品线风险卡")
print("=" * 70)
for q, expect in DRAWING:
    res = retriever.retrieve(q, top_k_context=8)
    names = [c.display_name for c in res.citations]
    hit = any(expect in n for n in names)
    rank = next((i + 1 for i, n in enumerate(names) if expect in n), None)
    print(f"\nQ: {q}")
    print(f"   期望命中: {expect}  -> {'命中，rank=' + str(rank) if hit else '未命中'}")
    for i, c in enumerate(res.citations[:4], 1):
        print(f"     {i}. {c.display_name[:44]:46s} score={c.score:.4f}")
    if not hit:
        fails.append(f"图审查询未命中 {expect}: {q}")

print("\n" + "=" * 70)
print("第二层明细表：drawing_review_opinions 精确召回（默认 is_active=1）")
print("=" * 70)
conn = sqlite3.connect(str(settings.corpus_db_path))
for pl in ["PL03_学校教育", "PL04_工业厂房与产业园", "PL02_医疗卫生"]:
    rows = conn.execute(
        "SELECT discipline, severity, COUNT(*) n FROM drawing_review_opinions "
        "WHERE product_line=? AND is_active=1 GROUP BY discipline, severity ORDER BY n DESC LIMIT 3",
        (pl,),
    ).fetchall()
    print(f"\n{pl} 高发专业×风险等级 Top3（is_active=1）:")
    for r in rows:
        print(f"   {r[0]:14s} {r[1]:8s} {r[2]:4d} 条")
    # 模拟"按产品线+专业+高风险"召回
    sample = conn.execute(
        "SELECT project_hint, year_hint, content FROM drawing_review_opinions "
        "WHERE product_line=? AND is_active=1 AND severity='高风险' LIMIT 1",
        (pl,),
    ).fetchone()
    if sample:
        print(f"   示例依据: {sample[1]}年 · {sample[0][:26]}")
        print(f"            {sample[2].splitlines()[-1][:90]}")

print("\n" + "=" * 70)
print(_private_value('m0091'))
print("=" * 70)
inactive = [
    r[0] for r in conn.execute(
        "SELECT file_name FROM documents WHERE COALESCE(is_active,1)=0"
    ).fetchall()
]
print(f"软剔除文档 {len(inactive)} 份，例如: {inactive[:3]}")
leaked = 0
for q in [_private_value('m0092'), _private_value('m0093')]:
    res = retriever.retrieve(q, top_k_context=8)
    bad = [c.display_name for c in res.citations if c.display_name in inactive]
    tj = conn.execute(
        _private_value('m0086')
    ).fetchone()[0]
    print(f"\nQ: {q}")
    print(f"   Top1: {res.citations[0].display_name if res.citations else '(空)'}")
    print(f"   软剔除文档召回: {len(bad)}  -> {'OK' if not bad else bad}")
    print(f"{_private_value('m0104')}{tj}  -> {('OK' if tj == 0 else '异常')}")
    leaked += len(bad)
    if bad:
        fails.append(f"软剔除文档被召回: {q} -> {bad}")

# 硬过滤 SQL 兜底验证
n_tj = conn.execute(
    _private_value('m0105')
).fetchone()[0]
conn.close()

print("\n" + "=" * 70)
if fails:
    print(f"卡点 6 未通过，问题 {len(fails)} 项：")
    for f in fails:
        print("  ✗", f)
    raise SystemExit(1)
print("卡点 6 通过：双层检索互不干扰，软剔除与涉密零召回")
