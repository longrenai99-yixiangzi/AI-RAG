"""同制度多版本时优先正本，非正本降为背景并标注，不再冒充现行版。

背景：同一制度在库内常有多份正文（不同代命名、不同导出、发文前后稿）。
检索能同时召回它们，但最终只有排第 1 的卡拿到 ``answer_usage='MODEL_CONTEXT'``
（见 ``focused_candidate.rank``），于是「谁排第一」直接决定用户看到哪一版。
未经审核的排序可能把历史稿排在已确认版本之前，导致引用错误版本。

本模块只做两件事，且在清单缺席时完全不介入（``MANIFEST_PATH is None``）：

1. **排序**：把清单里的正本卡提到最前，非正本卡移到后面；
2. **改判**：把 ``MODEL_CONTEXT`` 这一「答案位」从非正本卡转给正本卡，
   非正本卡降为 ``BACKGROUND`` 并写入 ``version_note``，让用户看得出这是历史稿。

不改正文、不删卡、不改检索打分，随时可通过去掉清单回退。
"""
from __future__ import annotations

import json
from pathlib import Path

MANIFEST_PATH = None

# 只有拿到这个 usage 的卡才会被当作「回答依据」呈现，故称答案位。
ANSWER_SLOT = "MODEL_CONTEXT"


def _manifest():
    if MANIFEST_PATH is None:
        return None
    path = Path(MANIFEST_PATH)
    if not path.is_file():
        raise ValueError(f"制度正本清单不存在：{path}")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema") != "institution_canonical.v1":
        raise ValueError("制度正本清单格式不正确")
    families = manifest.get("families") or []
    if not families:
        raise ValueError("制度正本清单为空")
    for family in families:
        canonical = family["canonical"]["source_id"]
        historical = {row["source_id"] for row in family.get("historical") or []}
        if canonical in historical:
            raise ValueError(f"正本与历史稿重复登记：{canonical}")
    return manifest


def _index(manifest):
    """source_id → (family, role, note)"""
    table = {}
    for family in manifest["families"]:
        canonical = family["canonical"]
        table[canonical["source_id"]] = (family, "CANONICAL", canonical.get("version_note") or "正本")
        for row in family.get("historical") or []:
            table[row["source_id"]] = (family, "HISTORICAL", row.get("version_note") or "历史稿")
    return table


def apply(cards):
    """就地把正本提到第一位并接管答案位。返回审计字典，清单缺席时返回 None。"""
    manifest = _manifest()
    if manifest is None or not cards:
        return None
    table = _index(manifest)

    touched = []
    for family in manifest["families"]:
        members = [(i, c) for i, c in enumerate(cards) if c.get("source_id") in table
                   and table[c["source_id"]][0] is family]
        canon = [(i, c) for i, c in members if table[c["source_id"]][1] == "CANONICAL"]
        hist = [(i, c) for i, c in members if table[c["source_id"]][1] == "HISTORICAL"]
        if not canon:
            # 正本没被召回时不动任何卡，避免把唯一线索也降级掉。
            continue

        # 1) 答案位：从非正本卡转到正本卡（保持「有资格」语义一致）
        inherited_eligible = any(c.get("model_context_eligible") for _, c in hist)
        for _, c in hist:
            if c.get("answer_usage") == ANSWER_SLOT:
                c["answer_usage"] = "BACKGROUND"
            c.pop("model_context_eligible", None)
            c["version_note"] = table[c["source_id"]][2]
            c["canonical_family"] = family["family_id"]
        lead = canon[0][1]
        lead["answer_usage"] = ANSWER_SLOT
        if inherited_eligible or lead.get("model_context_eligible"):
            lead["model_context_eligible"] = True
        lead["version_note"] = table[lead["source_id"]][2]
        lead["canonical_family"] = family["family_id"]
        for _, c in canon[1:]:
            c["version_note"] = table[c["source_id"]][2]
            c["canonical_family"] = family["family_id"]

        # 2) 排序：正本整体前置，非正本整体后移，其余卡（含其他家族）相对次序不变
        member_idx = {i for i, _ in members}
        order = ([c for _, c in canon]
                 + [c for i, c in enumerate(cards) if i not in member_idx]
                 + [c for _, c in hist])
        if len(order) != len(cards) or {id(c) for c in order} != {id(c) for c in cards}:
            raise ValueError(f"制度正本重排后卡数不一致：{family['family_id']}")
        cards[:] = order
        touched.append({
            "family_id": family["family_id"],
            "canonical": lead["source_id"],
            "demoted": sorted({c["source_id"] for _, c in hist}),
            "answer_slot_moved": True,
        })
    return {"families_applied": touched} if touched else {"families_applied": []}
