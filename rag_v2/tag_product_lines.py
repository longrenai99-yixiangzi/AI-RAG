"""Tag existing Design Management documents in corpus.sqlite cleanly:
- Non-product-line documents (制度/工作报告/通用管理/培训/汇总台账) -> asset_scope='非产品线(制度/报告/通用)', product_line=''
- Product-line documents (具体业态标准/具体项目资料) -> asset_scope='产品线资料', product_line in PL01..PL15 / 风电/储能(单列) / 待核归属

两套产品线编号体系并存（20261202 图审风险库纳入后）：
1. 通用文档口径 PL01..PL13 + 风电/储能(单列)：面向知识库存量制度、方案和项目资料
2. 图审风险库口径 PL01..PL10（PL01商业办公/PL02医疗卫生/PL03学校教育/PL04工业厂房与产业园/
   PL05新能源与电力能源/PL06文体文旅与公建/PL07住宅与城市更新/PL08物流仓储与供应链/
   PL10市政与交通基础设施）：面向图纸审查意见与风险预判卡
两套编号数字相同但业态指向不同，跨体系联查以 drawing_review_opinions.local_product_line 为准。
"""

from __future__ import annotations

import argparse
import json
import os
from functools import lru_cache
import sqlite3
from collections import Counter
from pathlib import Path

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "corpus.sqlite"

# Ordered rules: 风电/储能(单列) MUST be checked before PL13_新能源-光伏
PRODUCT_LINE_RULES: list[tuple[str, list[str]]] = [
    # PL14/PL15 为本轮（20261202 图审风险库）新增受控值：承接通用口径无法表达的
    # 图审口径「文体文旅与公建」「新能源与电力能源」两大类。
    # 关键词刻意避开「风电/储能/光伏」，避免抢占既有 PL13 与 风电/储能(单列) 的命中。
    ("PL15_新能源与电力能源", ["新能源与电力能源", "电力能源", "垃圾焚烧发电", "生物质发电", "核电", "核电站",
                          "分布式能源", "煤制天然气", "输变电", "综合能源", "智能电网", ]),
    ("PL14_文体文旅与公建", ["文体文旅", "文旅", "演艺中心", "档案馆", "文化区", "历史文化街区", "文化中心",
                        "美术馆", "博物馆", "会展中心", ]),
    ("风电/储能(单列)", ["风电", "风机", "储能", "抽水蓄能", "风储一体化", ]),
    ("PL13_新能源-光伏", ["光伏", "太阳能发电"]),
    ("PL05_数据中心", ["数据中心", "算力中心", "AIDC", "智算中心", "云基地", "机房中心", "IDC"]),
    ("PL04_体育场馆", ["体育场馆", "体育馆", "体育场", "奥体", "运动中心", "游泳馆", "健身中心", "冰上中心", "网球中心", ]),
    ("PL02_医疗", ["医疗", "医院", "卫生院", "疾控", "康养", "门诊", "病房", "医技", "妇幼保健"]),
    ("PL03_学校", ["学校", "学院", "大学", "校园", "中学", "小学", "幼儿园", "科学教育", "教学楼", "实训", "职教", "附中", ]),
    ("PL12_地铁", ["地铁", "轨道交通", "地下铁", "轻轨", "车辆段"]),
    ("PL08_铁路", ["铁路", "高铁", "动车", "站房", "客运站"]),
    ("PL09_公路", ["公路", "高速公路", "国道", "省道", "互通立交"]),
    ("PL11_水务环保", ["水务", "环保", "水厂", "污水", "供水", "净水", "再生水", "垃圾焚烧", "固废", "水环境", "河道治理", "生态修复", "EOD", ]),
    ("PL10_市政", ["市政", "综合管廊", "市政道路", "城市道路", "桥梁", "隧道", "管网", "排水防涝", "基础设施", "城市更新", "地下通道", "停车场", ]),
    ("PL06_厂房", ["厂房", "产业园", "工业园", "生产车间", "工业厂房", "物流园", "仓储", "半导体", "洁净厂房", "制造基地", "孵化园", ]),
    ("PL07_住宅", ["住宅", "公寓", "保障房", "安置房", "人才房", "好房子", "房建", "小区", "居住区", "棚改", "回迁房", "完整社区", "旧村改造", "安置区", ]),
    ("PL01_商业办公", ["商业办公", "商业", "办公楼", "写字楼", "商务中心", "综合体", "购物中心", "酒店", "总部大楼", "商业综合体", "产业大楼", ]),
]

NON_PL_STRONG_PATH_SIGNALS = [
    "局制度文件", "公司制度文件", "设计管理体系", "raw/工作总结",
    "中心督导巡查", "设计能力提升培训", "报名表", "题库", "培训课件",
    "设计指标库/公司", "创效案例库", "局优秀管理经验",
]

NON_PL_DOC_TYPES = {"制度手册", "工作总结", "会议纪要"}

NON_PL_KEYWORDS = [
    "制度", "手册", "周报", "述职", "培训", "报名表", "题库", "课件",
    "设计管理体系", "督导巡查", "创效案例库", "设计指标库", "优秀管理经验",
    "设计管理工作", "汇总", "台账", "清单", "办法", "指引", "指南",
    "通病", "标准", "规范", "考核", "职责", "工作总结", "半年总结",
    "年度总结", "交底", "评审要点", "限额设计", "设计优化",
]

PRODUCT_LINE_ONLY_OPTIONS = [
    "不适用(非产品线)",
    "PL01_商业办公",
    "PL02_医疗",
    "PL03_学校",
    "PL04_体育场馆",
    "PL05_数据中心",
    "PL06_厂房",
    "PL07_住宅",
    "PL08_铁路",
    "PL09_公路",
    "PL10_市政",
    "PL11_水务环保",
    "PL12_地铁",
    "PL13_新能源-光伏",
    "PL14_文体文旅与公建",
    "PL15_新能源与电力能源",
    "风电/储能(单列)",
    "待核归属",
]

# ---------------------------------------------------------------------------
# 图审风险库口径（wiki/09_图纸审查风险库 的 9 份产品线风险预判卡 + INDEX.md）
# 这些文档的 product_line 由卡片 YAML frontmatter 直接给定，不参与关键词推断，
# 否则会被通用规则误标（如 PL04_工业厂房与产业园 被判成 PL06_厂房）。
# 同时给出到通用口径的映射，供 drawing_review_opinions.local_product_line 联查。
# ---------------------------------------------------------------------------
DRAWING_REVIEW_DOC_TYPES = {"图审风险预判卡", "图审风险索引"}
DRAWING_REVIEW_REL_PREFIX = "wiki/09_图纸审查风险库/"

DRAWING_REVIEW_PRODUCT_LINES: list[str] = [
    "PL01_商业办公",
    "PL02_医疗卫生",
    "PL03_学校教育",
    "PL04_工业厂房与产业园",
    "PL05_新能源与电力能源",
    "PL06_文体文旅与公建",
    "PL07_住宅与城市更新",
    "PL08_物流仓储与供应链",
    "PL10_市政与交通基础设施",
]

# 图审口径 -> 通用口径（与 rag_v2/import_drawing_review_opinions.py 的 PL_MAP 保持一致）
DRAWING_REVIEW_TO_LOCAL: dict[str, str] = {
    "PL01_商业办公": "PL01_商业办公",
    "PL02_医疗卫生": "PL02_医疗",
    "PL03_学校教育": "PL03_学校",
    "PL04_工业厂房与产业园": "PL06_厂房",
    "PL05_新能源与电力能源": "PL15_新能源与电力能源",
    "PL06_文体文旅与公建": "PL14_文体文旅与公建",
    "PL07_住宅与城市更新": "PL07_住宅",
    "PL08_物流仓储与供应链": "PL06_厂房",
    "PL10_市政与交通基础设施": "PL10_市政",
}


def ensure_columns(conn: sqlite3.Connection) -> None:
    existing = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
    needed = [
        ("asset_scope", "TEXT DEFAULT ''"),
        ("product_line", "TEXT DEFAULT ''"),
        ("product_lines_json", "TEXT DEFAULT '[]'"),
        ("management_domain", "TEXT DEFAULT '设计管理'"),
        ("tag_confidence", "TEXT DEFAULT ''"),
        ("tag_reason", "TEXT DEFAULT ''"),
    ]
    for col, col_def in needed:
        if col not in existing:
            conn.execute(f"ALTER TABLE documents ADD COLUMN {col} {col_def}")
    conn.commit()


@lru_cache(maxsize=4)
def _load_private_aliases(path: str) -> dict[str, list[str]]:
    values = json.loads(Path(path).read_text(encoding="utf-8"))
    allowed = {code for code, _ in PRODUCT_LINE_RULES}
    if not isinstance(values, dict) or any(
        key not in allowed or not isinstance(items, list) or any(not isinstance(item, str) or not item for item in items)
        for key, items in values.items()
    ):
        raise ValueError("Invalid private product-line aliases")
    return values


def _match_product_lines(text: str) -> list[tuple[str, list[str]]]:
    alias_path = os.environ.get("RAG_V2_PRODUCT_LINE_ALIASES")
    private_aliases = _load_private_aliases(alias_path) if alias_path else {}
    upper_text = text.upper()
    hits: list[tuple[str, list[str]]] = []
    for pl, keywords in PRODUCT_LINE_RULES:
        matched_kw = []
        for kw in (*keywords, *private_aliases.get(pl, ())):
            if kw.isascii():
                if kw.upper() in upper_text:
                    matched_kw.append(kw)
            else:
                if kw in text:
                    matched_kw.append(kw)
        if matched_kw:
            hits.append((pl, matched_kw))
    return hits


def classify_document(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
) -> tuple[str, str, list[str], str, str, str]:
    rel_path = row["rel_path"] or ""
    display_name = row["display_name"] or ""
    file_name = row["file_name"] or ""
    project_hint = row["project_hint"] or ""
    doc_type = row["doc_type"] or ""

    meta_text = f"{rel_path} | {display_name} | {file_name} | {project_hint}"

    if "深化设计" in meta_text:
        management_domain = "跨设计技术域(含深化设计)"
    else:
        management_domain = "设计管理"

    # Rule -1: 图审风险库产品线卡/索引 -> 直接采信 frontmatter 口径，不参与关键词推断。
    # 这些文档的产品线由卡片 YAML 给定（图审口径 PL01..PL10），若走通用规则会被误标
    # （如 PL04_工业厂房与产业园 会被"厂房"判成 PL06_厂房）。
    if doc_type in DRAWING_REVIEW_DOC_TYPES or rel_path.startswith(DRAWING_REVIEW_REL_PREFIX):
        cur_pl = (row["product_line"] or "").strip()
        if cur_pl in DRAWING_REVIEW_PRODUCT_LINES:
            return (
                "产品线资料",
                cur_pl,
                [cur_pl],
                management_domain,
                "高",
                f"图审风险库产品线卡，产品线取自卡片 frontmatter（图审口径编号 {cur_pl}）",
            )
        # INDEX.md 等上位索引：不主归属任何单条产品线，但挂全部 9 条便于召回
        return (
            "产品线资料",
            "",
            list(DRAWING_REVIEW_PRODUCT_LINES),
            management_domain,
            "高",
            "图审风险库索引卡，覆盖 9 大图审口径产品线，不主归属单条产品线",
        )

    # Rule 0: Company/bureau-level regulations, work summaries, training, supervision -> Non-product-line
    if any(sig in rel_path or sig in file_name for sig in NON_PL_STRONG_PATH_SIGNALS):
        return (
            "非产品线(制度/报告/通用)",
            "",
            [],
            management_domain,
            "高",
            "公司/局级制度、工作报告、培训或综合库，不归属具体产品线",
        )

    # Rule A: Explicit product-line match in path/title -> 产品线资料
    meta_hits = _match_product_lines(meta_text)
    if meta_hits:
        matched_pls = [pl for pl, _ in meta_hits]
        kw_desc = "; ".join(f"{pl}({','.join(kws[:3])})" for pl, kws in meta_hits[:3])
        return (
            "产品线资料",
            matched_pls[0],
            matched_pls,
            management_domain,
            "高",
            f"路径/标题命中: {kw_desc}",
        )

    # Rule B: General regulations, work summaries, meeting minutes, templates without a product line -> Non-product-line
    if doc_type in NON_PL_DOC_TYPES:
        return (
            "非产品线(制度/报告/通用)",
            "",
            [],
            management_domain,
            "高",
            f"文档类型({doc_type})属制度/报告/会议类公共资料，不算产品线",
        )
    cp_kws = [kw for kw in NON_PL_KEYWORDS if kw in meta_text]
    if cp_kws:
        return (
            "非产品线(制度/报告/通用)",
            "",
            [],
            management_domain,
            "高",
            f"通用管理关键词命中: {','.join(cp_kws[:4])}",
        )

    # Rule C: Opening text fallback (first 3 chunks, up to 1800 chars)
    chunk_rows = conn.execute(
        "SELECT text FROM chunks WHERE source_id = ? ORDER BY ordinal ASC LIMIT 3",
        (row["source_id"],),
    ).fetchall()
    opening_text = "\n".join((r["text"] or "") for r in chunk_rows)[:1800]
    if opening_text.strip():
        body_hits = _match_product_lines(opening_text)
        strong_hits = [(pl, kws) for pl, kws in body_hits if len(kws) >= 2 or len(kws[0]) >= 3]
        if strong_hits:
            matched_pls = [pl for pl, _ in strong_hits]
            kw_desc = "; ".join(f"{pl}({','.join(kws[:3])})" for pl, kws in strong_hits[:3])
            return (
                "产品线资料",
                matched_pls[0],
                matched_pls,
                management_domain,
                "中",
                f"正文首段命中: {kw_desc}",
            )

        cp_body = [kw for kw in NON_PL_KEYWORDS if kw in opening_text]
        if len(cp_body) >= 2:
            return (
                "非产品线(制度/报告/通用)",
                "",
                [],
                management_domain,
                "中",
                f"正文首段属通用制度/报告特征: {','.join(cp_body[:4])}",
            )

    # Rule D: Fallback -> 待核归属
    return (
        "产品线资料",
        "待核归属",
        ["待核归属"],
        management_domain,
        "待人工复核",
        "路径/标题及正文首段均无明确产品线或公共制度线索",
    )


def export_excel(rows_data: list[dict], out_path: Path) -> None:
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = openpyxl.Workbook()
    ws_sum = wb.active
    ws_sum.title = "分类分布汇总"
    ws_det = wb.create_sheet("444份资料标注明细")
    ws_cfg = wb.create_sheet("下拉选项配置")

    thin = Side(style="thin", color="D0D7DE")
    border_all = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr_fill = PatternFill("solid", fgColor="1F4E78")
    hdr_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="Microsoft YaHei", size=10, color="1F2328")
    warn_fill = PatternFill("solid", fgColor="FFF3CD")
    non_pl_fill = PatternFill("solid", fgColor="F2F4F7")

    ws_cfg.cell(row=1, column=1, value="产品线选项").font = hdr_font
    ws_cfg.cell(row=1, column=1).fill = hdr_fill
    for idx, opt in enumerate(PRODUCT_LINE_ONLY_OPTIONS, start=2):
        ws_cfg.cell(row=idx, column=1, value=opt).font = body_font
    ws_cfg.column_dimensions["A"].width = 24
    dv_formula = f"=下拉选项配置!$A$2:$A${len(PRODUCT_LINE_ONLY_OPTIONS) + 1}"

    scope_counter = Counter(r["asset_scope"] for r in rows_data)
    pl_only_rows = [r for r in rows_data if r["asset_scope"] == "产品线资料"]
    pl_counter = Counter(r["product_line"] for r in pl_only_rows)
    conf_counter = Counter(r["tag_confidence"] for r in rows_data)
    total = len(rows_data) or 1

    # Part 1: Scope summary
    ws_sum.cell(row=1, column=1, value="一、总体构成（非产品线 vs 产品线资料）").font = hdr_font
    ws_sum.cell(row=1, column=1).fill = hdr_fill
    ws_sum.cell(row=1, column=2, value="文档数量").font = hdr_font
    ws_sum.cell(row=1, column=2).fill = hdr_fill
    ws_sum.cell(row=1, column=3, value="占全库比").font = hdr_font
    ws_sum.cell(row=1, column=3).fill = hdr_fill
    r_idx = 2
    for scope_name in ["非产品线(制度/报告/通用)", "产品线资料"]:
        cnt = scope_counter.get(scope_name, 0)
        ws_sum.cell(row=r_idx, column=1, value=scope_name).font = body_font
        ws_sum.cell(row=r_idx, column=2, value=cnt).font = body_font
        ws_sum.cell(row=r_idx, column=3, value=f"{cnt / total:.1%}").font = body_font
        for c in range(1, 4):
            ws_sum.cell(row=r_idx, column=c).border = border_all
        r_idx += 1

    r_idx += 1
    ws_sum.cell(row=r_idx, column=1, value="二、产品线资料分布（仅统计产品线资料）").font = hdr_font
    ws_sum.cell(row=r_idx, column=1).fill = hdr_fill
    ws_sum.cell(row=r_idx, column=2, value="文档数量").font = hdr_font
    ws_sum.cell(row=r_idx, column=2).fill = hdr_fill
    ws_sum.cell(row=r_idx, column=3, value="占产品线比").font = hdr_font
    ws_sum.cell(row=r_idx, column=3).fill = hdr_fill
    r_idx += 1
    pl_total = len(pl_only_rows) or 1
    for pl in [p for p in PRODUCT_LINE_ONLY_OPTIONS if p != "不适用(非产品线)"]:
        cnt = pl_counter.get(pl, 0)
        ws_sum.cell(row=r_idx, column=1, value=pl).font = body_font
        ws_sum.cell(row=r_idx, column=2, value=cnt).font = body_font
        ws_sum.cell(row=r_idx, column=3, value=f"{cnt / pl_total:.1%}").font = body_font
        for c in range(1, 4):
            ws_sum.cell(row=r_idx, column=c).border = border_all
        r_idx += 1

    r_idx += 1
    ws_sum.cell(row=r_idx, column=1, value="三、置信度分布（全库）").font = hdr_font
    ws_sum.cell(row=r_idx, column=1).fill = hdr_fill
    ws_sum.cell(row=r_idx, column=2, value="数量").font = hdr_font
    ws_sum.cell(row=r_idx, column=2).fill = hdr_fill
    r_idx += 1
    for conf_k in ["高", "中", "待人工复核"]:
        ws_sum.cell(row=r_idx, column=1, value=conf_k).font = body_font
        ws_sum.cell(row=r_idx, column=2, value=conf_counter.get(conf_k, 0)).font = body_font
        ws_sum.cell(row=r_idx, column=1).border = border_all
        ws_sum.cell(row=r_idx, column=2).border = border_all
        r_idx += 1

    ws_sum.column_dimensions["A"].width = 34
    ws_sum.column_dimensions["B"].width = 14
    ws_sum.column_dimensions["C"].width = 14

    # Detail sheet
    det_headers = [
        ("序号", 8),
        ("归属层级", 26),
        ("主归属产品线", 20),
        ("关联产品线(多值)", 24),
        ("管理域", 22),
        ("置信度", 14),
        ("人工复核修正(产品线)", 22),
        ("文档类型", 14),
        ("文件名称", 40),
        ("相对路径", 44),
        ("年份", 10),
        ("命中依据", 44),
        ("source_id", 28),
    ]
    ws_det.row_dimensions[1].height = 26
    for col_idx, (title, w) in enumerate(det_headers, start=1):
        c = ws_det.cell(row=1, column=col_idx, value=title)
        c.font = hdr_font
        c.fill = hdr_fill
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = border_all
        ws_det.column_dimensions[get_column_letter(col_idx)].width = w

    sorted_rows = sorted(
        rows_data,
        key=lambda x: (
            0 if x["tag_confidence"] == "待人工复核" else (1 if x["asset_scope"] == "非产品线(制度/报告/通用)" else 2),
            x["product_line"],
            x["file_name"],
        ),
    )
    for idx, item in enumerate(sorted_rows, start=1):
        r = idx + 1
        pl_disp = item["product_line"] if item["product_line"] else "—"
        pls_disp = "、".join(item["product_lines"]) if item["product_lines"] else "—"
        vals = [
            idx,
            item["asset_scope"],
            pl_disp,
            pls_disp,
            item["management_domain"],
            item["tag_confidence"],
            "",
            item["doc_type"],
            item["file_name"],
            item["rel_path"],
            item["year_hint"],
            item["tag_reason"],
            item["source_id"],
        ]
        for col_idx, val in enumerate(vals, start=1):
            c = ws_det.cell(row=r, column=col_idx, value=val)
            c.font = body_font
            c.border = border_all
            if item["tag_confidence"] == "待人工复核":
                c.fill = warn_fill
            elif item["asset_scope"] == "非产品线(制度/报告/通用)":
                c.fill = non_pl_fill

    dv = DataValidation(type="list", formula1=dv_formula, allow_blank=True, showDropDown=False)
    ws_det.add_data_validation(dv)
    dv.add(f"G2:G{len(sorted_rows) + 1}")
    ws_det.freeze_panes = "A2"
    ws_det.auto_filter.ref = f"A1:M{len(sorted_rows) + 1}"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)


def run_tagging(db_path: Path, export_xlsx: Path | None = None) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        ensure_columns(conn)
        rows = conn.execute(
            "SELECT source_id, file_name, display_name, rel_path, doc_type, project_hint, year_hint, "
            "product_line FROM documents"
        ).fetchall()

        results: list[dict] = []
        scope_counter: Counter[str] = Counter()
        pl_counter: Counter[str] = Counter()
        conf_counter: Counter[str] = Counter()

        for row in rows:
            scope, pl, pls, domain, conf, reason = classify_document(conn, row)
            conn.execute(
                """
                UPDATE documents
                SET asset_scope = ?, product_line = ?, product_lines_json = ?,
                    management_domain = ?, tag_confidence = ?, tag_reason = ?
                WHERE source_id = ?
                """,
                (scope, pl, json.dumps(pls, ensure_ascii=False), domain, conf, reason, row["source_id"]),
            )
            scope_counter[scope] += 1
            if pl:
                pl_counter[pl] += 1
            conf_counter[conf] += 1
            results.append(
                {
                    "source_id": row["source_id"],
                    "file_name": row["file_name"] or "",
                    "rel_path": row["rel_path"] or "",
                    "doc_type": row["doc_type"] or "",
                    "year_hint": row["year_hint"] or "",
                    "asset_scope": scope,
                    "product_line": pl,
                    "product_lines": pls,
                    "management_domain": domain,
                    "tag_confidence": conf,
                    "tag_reason": reason,
                }
            )
        conn.commit()
    finally:
        conn.close()

    print(f"TAGGED_TOTAL: {len(results)}")
    print("SCOPE:", dict(scope_counter))
    print("CONFIDENCE:", dict(conf_counter))
    for pl, cnt in pl_counter.most_common():
        print(f"  {pl}: {cnt}")

    if export_xlsx is not None:
        export_excel(results, export_xlsx)
        print(f"EXPORTED_XLSX: {export_xlsx}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Tag corpus.sqlite separating non-PL docs from 13 product lines.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--export-xlsx", type=Path, default=None)
    args = parser.parse_args()
    run_tagging(args.db, args.export_xlsx)


if __name__ == "__main__":
    main()
