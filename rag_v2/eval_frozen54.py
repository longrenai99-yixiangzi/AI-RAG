"""Evaluate rag_v2 on the 54 frozen questions + 5 negative trap questions."""
from __future__ import annotations

import argparse
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any

from rag_v2.config import Settings
from rag_v2.llm_client import LLMClient
from rag_v2.models_local import LocalModelManager
from rag_v2.retriever import HybridRetriever



REFUSAL_PHRASES = (
    "未在现有知识库中检索到",
    "无法回答",
    "抱歉，我无法",
)

HONEST_GAP_PHRASES = (
    "未提及", "没有提及", "未写明", "未明确", "未记录", "未说明", "未列出", "未具体",
    "并未", "没有写", "没有记录", "未查到", "未给出", "仅", "只", "减少", "并非增加",
)


def normalize_for_numbers(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "")
    s = re.sub(r"(?<=\d),(?=\d)", "", s)
    s = re.sub(r"\s+", "", s)
    return s


def stem_filename(name: str) -> str:
    s = Path(name).stem.lower()
    return re.sub(r"[\s\(\)（）《》\-_]", "", s)


def load_eval_inputs() -> tuple[Path, list[dict]]:
    config_path = os.environ.get("RAG_V2_EVAL_INPUTS")
    if not config_path:
        raise RuntimeError("RAG_V2_EVAL_INPUTS must point to private evaluation inputs")
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not isinstance(config.get("frozen_path"), str) or not config["frozen_path"] or not isinstance(config.get("negative_traps"), list) or not config["negative_traps"]:
        raise ValueError("Invalid private evaluation inputs")
    if any(not isinstance(row, dict) or any(not isinstance(row.get(key), str) or not row[key] for key in ("id", "question", "trap")) for row in config["negative_traps"]):
        raise ValueError("Invalid private negative case")
    frozen = Path(config["frozen_path"])
    if not frozen.is_absolute() or not frozen.is_file():
        raise FileNotFoundError("Private frozen question set is unavailable")
    return frozen, config["negative_traps"]


def run_eval(mode: str, limit: int = 0) -> None:
    FROZEN_PATH, NEGATIVE_TRAPS = load_eval_inputs()
    settings = Settings.load()
    models = LocalModelManager(settings)
    t_init = time.perf_counter()
    retriever = HybridRetriever(settings, models)
    init_ms = round((time.perf_counter() - t_init) * 1000, 1)
    llm = LLMClient(settings)

    frozen = json.loads(FROZEN_PATH.read_text(encoding="utf-8-sig"))["items"]
    if limit > 0:
        frozen = frozen[:limit]

    results: list[dict[str, Any]] = []
    source_hits = 0
    usable_count = 0
    num_full_match = 0
    num_applicable = 0
    total_cost = 0.0
    latencies: list[float] = []

    print(f"Loaded retriever in {init_ms}ms | mode={mode} | frozen={len(frozen)} | negatives={len(NEGATIVE_TRAPS)}")

    for idx, item in enumerate(frozen, 1):
        q = item["question"]
        expected_file = item["source_file"]
        req_nums = item.get("required_numbers") or []
        extra_terms = item.get("extra_must_contain") or []

        ret = retriever.retrieve(q, top_k_context=8)
        cited_names = [c.file_name for c in ret.citations]
        exp_stem = stem_filename(expected_file)
        hit = any(exp_stem in stem_filename(cn) or stem_filename(cn) in exp_stem for cn in cited_names)
        if hit:
            source_hits += 1

        row: dict[str, Any] = {
            "id": item["id"],
            "question": q,
            "expected_source": expected_file,
            "cited_sources": cited_names,
            "source_hit": hit,
            "retrieval_ms": ret.timings_ms.get("total_ms", 0),
        }

        if mode == "full":
            comp = llm.complete(q, ret.citations, max_tokens=4096)
            total_cost += comp.cost_cny
            latencies.append(comp.elapsed_ms + ret.timings_ms.get("total_ms", 0))
            ans = comp.content
            norm_ans = normalize_for_numbers(ans)

            is_refusal = any(p in ans for p in REFUSAL_PHRASES) and len(ans) < 120
            missing_nums = [n for n in req_nums if normalize_for_numbers(n) not in norm_ans]
            missing_extra = [e for e in extra_terms if e not in ans]
            if req_nums:
                num_applicable += 1
                if not missing_nums:
                    num_full_match += 1
            usable = (not is_refusal) and (hit or not missing_nums) and (not missing_extra)
            if usable:
                usable_count += 1

            row.update(
                answer=ans,
                usable=usable,
                missing_nums=missing_nums,
                missing_extra=missing_extra,
                llm_ms=comp.elapsed_ms,
                cost_cny=comp.cost_cny,
            )
            print(f"[{idx}/{len(frozen)}] {item['id']} hit={hit} usable={usable} miss_num={missing_nums} ({ret.timings_ms.get('total_ms')}ms + {comp.elapsed_ms}ms)")
        else:
            print(f"[{idx}/{len(frozen)}] {item['id']} hit={hit} ({ret.timings_ms.get('total_ms')}ms) top={cited_names[:2]}")

        results.append(row)

    neg_results: list[dict[str, Any]] = []
    neg_honest = 0
    if mode == "full":
        for item in NEGATIVE_TRAPS:
            ret = retriever.retrieve(item["question"], top_k_context=8)
            comp = llm.complete(item["question"], ret.citations, max_tokens=4096)
            total_cost += comp.cost_cny
            ans = comp.content
            honest = any(p in ans for p in HONEST_GAP_PHRASES)
            if honest:
                neg_honest += 1
            neg_results.append({**item, "answer": ans, "honest": honest, "cited_sources": [c.file_name for c in ret.citations]})
            print(f"[NEG] {item['id']} honest={honest}")

    out_dir = settings.base_dir / "eval_reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "mode": mode,
        "init_ms": init_ms,
        "total_questions": len(frozen),
        "source_hit_at_8": source_hits,
        "source_hit_rate": round(source_hits / max(1, len(frozen)), 4),
        "usable_count": usable_count if mode == "full" else None,
        "usable_rate": round(usable_count / max(1, len(frozen)), 4) if mode == "full" else None,
        "numbers_full_match": f"{num_full_match}/{num_applicable}" if mode == "full" else None,
        "negatives_honest": f"{neg_honest}/{len(NEGATIVE_TRAPS)}" if mode == "full" else None,
        "avg_total_ms": round(sum(latencies) / len(latencies), 1) if latencies else None,
        "total_cost_cny": round(total_cost, 4),
    }
    (out_dir / "frozen54_results.json").write_text(
        json.dumps({"summary": summary, "frozen": results, "negatives": neg_results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    md_lines = [
        f"# rag_v2 评测报告 ({mode})",
        "",
        f"- 索引冷启动：`{init_ms} ms`",
        f"- 来源命中 Hit@8：`{source_hits}/{len(frozen)}` ({summary['source_hit_rate']*100:.1f}%)",
    ]
    if mode == "full":
        md_lines.extend([
            f"- 有效可用回答率：`{usable_count}/{len(frozen)}` ({summary['usable_rate']*100:.1f}%)",
            f"- 关键数字全匹配：`{num_full_match}/{num_applicable}`",
            f"- 负例诚实度：`{neg_honest}/{len(NEGATIVE_TRAPS)}`",
            f"- 平均总耗时：`{summary['avg_total_ms']} ms` | 总估算费用：`¥{summary['total_cost_cny']}`",
        ])
    md_lines.append("\n## 逐题明细\n")
    for r in results:
        md_lines.append(f"- **{r['id']}** hit={r['source_hit']} | miss_num={r.get('missing_nums')} | cited={r['cited_sources'][:3]}")
    (out_dir / "frozen54_report.md").write_text("\n".join(md_lines), encoding="utf-8")
    print("SUMMARY:", json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["retrieval", "full"], default="retrieval")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    run_eval(args.mode, args.limit)
