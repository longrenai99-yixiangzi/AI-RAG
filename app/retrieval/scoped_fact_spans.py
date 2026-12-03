"""Extract narrow, version-bound evidence from existing rows and meeting sections."""
import re
import unicodedata
from pathlib import Path

from .section_tables import table_row


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


def contract_project(question):
    # shortcut: only explicit project and numbered bid section; widen after scope regressions.
    match = re.fullmatch(
        r"([^《》,，。？?；;]{4,60}?(?:[一二三四五六七八九十\d]+标段))(?:工程总承包)?(?:epc)?的?"
        r"合同(?:价格|价)(?:如何确定|怎么确定)[?？]?", compact(question)
    )
    return match[1] if match else None


def contract_cell(project, text, location=None):
    if not project:
        return None
    native = (location or {}).get("native_xlsx_row")
    fields = ("项目名称", "结算上限")
    if native:
        if native.get("sheet_role") != "SOURCE_CONTENT":
            return None
        cells = {c["coordinate"]: c.get("value") for c in native["cells"]
                 if not c.get("formula") and c.get("value_status") == "NATIVE_VALUE"}
        values = []
        for field in fields:
            bound = [cells.get(b["coordinate"]) for b in native["header_bindings"]
                     if b["labels"] == [field]]
            if len(bound) != 1 or not isinstance(bound[0], str) or bound[0] not in text:
                return None
            values.append(bound[0])
    else:
        row = table_row(text)
        if not row or any(row["headers"].count(field) != 1 for field in fields):
            return None
        values = [row["values"][row["headers"].index(field)] for field in fields]
    entity, value = compact(values[0]), values[1]
    entity = re.sub(r"(?:工程总承包)?(?:\(epc\)|epc)?$", "", entity)
    return value if entity == project and re.search(r"作为合同价格|合同价(?:为|按|取)", value) else None


MEETING_PROJECT = re.compile(r"(?m)^[一二三四五六七八九十]+、[ \t]*([^\r\n]{2,60}项目)[ \t]*[：:]?[ \t]*$")


def meeting_project_span(text, project):
    headings = list(MEETING_PROJECT.finditer(text))
    if not project or len(headings) < 2:
        return None
    matches = [i for i, h in enumerate(headings) if compact(h[1]) == compact(project)]
    if len(matches) != 1:
        raise ValueError("会议纪要中未唯一定位所问项目。")
    i = matches[0]
    end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
    span = text[headings[i].start():end]
    return re.split(r"(?m)^附件[：:]", span, maxsplit=1)[0].rstrip()


def named_meeting_section(text, project):
    headings = list(MEETING_PROJECT.finditer(text))
    return bool(project and len(headings) == 1 and headings[0].start() == 0
                and compact(headings[0][1]) == compact(project))


def foundation_quantity_question(question):
    # shortcut: explicit project, foundation optimisation scope, and a single count question.
    return re.fullmatch(
        r"([\w·—-]{4,60}项目)基础选型优化后[,，]?(抗浮锚杆|锚杆|钻孔灌注桩|工程桩)"
        r"(增加|减少)(?:了)?(?:多少|几)根[?？]?", compact(question)
    )


def foundation_quantity_evidence(ask, row):
    project, subject, _ = ask.groups()
    path = Path(row["source_path"])
    if path.suffix.lower() not in {".pdf", ".pptx", ".docx"}:
        return set()
    stem = re.sub(r"^\d{1,3}[-_.、]?", "", compact(path.stem))
    stem = re.sub(r"\((?:华中|华东|华南|华北|西部|北方|浙江|深圳|海外)\)$", "", stem)
    if stem.removesuffix("项目") != project.removesuffix("项目"):
        return set()
    text = row.get("text", row.get("excerpt", ""))
    context = text + (row.get("heading_path") or row.get("display_location") or "")
    if "基础选型优化" not in compact(context):
        return set()
    if any(project.removesuffix("项目") not in compact(m[0]) for m in OTHER_PROJECT.finditer(text)):
        return set()
    if re.search(r"对标项目|其他项目|参照案例|另一个项目", text):
        return set()
    spans = re.split(r"优化结果分析\s*[：:]", text)[1:]
    relations = set()
    for span in spans:
        if re.search(r"拟|预计|假设|若|如果|计划|预估|建议", span):
            continue
        for sentence in re.split(r"[。！？]", span):
            if not re.search(r"未|不|否", sentence):
                relations.update(quantity_relations(sentence, subject))
    return relations


def foundation_quantity_rows(ask, records):
    matches, relations = [], set()
    for row in records:
        if values := foundation_quantity_evidence(ask, row):
            matches.append(row)
            relations.update(values)
    if len(relations) != 1:
        return []
    return [{**matches[0], "role": "DIRECT", "answer_usage": "PRIMARY"}]


OTHER_PROJECT = re.compile(r'[\u3400-\u9fffA-Za-z0-9·\-]{2,30}?(?:省|市|县|区|镇|\d\s*(?:MW|MWp|万)|中心|医院|学校|大学|公寓|大楼|基地|电站|电厂|水厂|风电场?|光伏|园|馆|厂房|社区|酒店|地块|一期|二期|三期)[\u3400-\u9fffA-Za-z0-9·（）()\-]{0,20}项目')


_DIRECTION_IN_TEXT = re.compile(
    r"(增加|减少)(?:利润率(?:较高|低)的?)?(抗浮锚杆|锚杆|钻孔灌注桩|工程桩)(?:的)?(\d+)根"
    r"|(抗浮锚杆|锚杆|钻孔灌注桩|工程桩)(增加|减少)(?:了)?(\d+)根"
)


def quantity_relations(text, asked):
    names = {"锚杆", "抗浮锚杆"} if asked in {"锚杆", "抗浮锚杆"} else {asked}
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    relations = set()
    for clause in re.split(r"[，,。；;！？]", text):
        if re.search(r"未|不|否|拟|预计|假设|若|如果", clause):
            continue
        for match in _DIRECTION_IN_TEXT.finditer(clause):
            if (match[2] or match[4]) in names:
                relations.add((match[1] or match[5], match[3] or match[6]))
    return relations
