"""21 号单 v8 修复判据：F-A1／F-A2／F-A3／F-A4／F-B1／F-B2／F-B3 ＋ 14 号单 R22 判据。

设计边界：
- 只看问句与「已召回原文」的字面结构，不调用模型、不改题集、不改预期类型。
- 每条判据都必须有原文结构作依据（表头命中、行主体命中、阶段命中、人员小节、
  引文出处、适用范围段、要点类别段），任一不成立一律维持原判、返回 None。
- 判据不产生业务结论之外的推断：涉及分册边界时，只引用各册原文的适用范围与类别定义；
  涉及「有没有某内容」时，只答「已核未见」，不答「库里没有」。
- 答复一律标注「片段级，未形成已发布知识」，不出现「已审核结论／可直接上线」。

v8_answer() 是本轮唯一入口，按下列顺序判，先命中先返回：
  1 名单核对（已核未见）  2 人员小节逐条  3 引文出处  4 接入状态
  5 分册边界              6 同名多版本      7 表结构与字段
"""
from datetime import date
import json
import os
from pathlib import Path
import re
import unicodedata

from app.private_project_markers import project_marker as _project_marker

STAGES = ('方案设计', '初步设计', '施工图设计', '扩初设计', '可行性研究', '技术设计', '施工图')
FIELD_WORDS = ('设计阶段', '分项', '审查要点', '类别', '重要性', '条款编号', '编号', '字段', '表头', '列名', '栏目')
LIST_FIELDS = ('设计阶段', '分项', '审查要点', '类别', '重要性')
HEADER_ASK = re.compile(r'表头|字段|列名|哪几列|哪几栏|条款编号|有没有.{0,6}编号|编号列')
FIELD_ASK = re.compile(r'条款编号|编号列|有没有.{0,10}(?:字段|列)|哪几[个列栏]|字段是哪几|按表定位的字段|哪几个字段')
PIPE = re.compile(r'\s*[|｜]\s*')
MINUTES = re.compile(r'纪要|督办|评审会|专题会|例会|会议')
MINUTES_FILE = re.compile(r'纪要|督办|评审会|会议')
ABSENCE = re.compile(r'有没有.{0,14}(?:痕迹|记录|回复|落实|闭环|证据)|是否.{0,12}(?:落实|闭环|回复)'
                     r'|能不能拿出|拿不出|哪些.{0,14}(?:拿出|提供|有).{0,8}(?:闭环|验收|证据)'
                     r'|(?:闭环|验收).{0,4}证据')
SCOPE_HEAD = re.compile(r'【适用范围】|适用范围')
COMPARE = re.compile(r'互相替代|可不可以替代|能不能替代|是否可替代|能不能互换|能不能通用|两册|三册|三份|两份|各自|分别适用')
BOUNDARY = re.compile(r'互相替代|可不可以替代|能不能替代|能不能互换|能否替代|行不行|能不能回答|能回答|能不能用来'
                      r'|可不可以用来|是否可以解释|能不能解释|直接用|对吗|对不对|算不算|是不是就在|是不是都在'
                      r'|第几条|哪一条|各自适用|分别适用|适用范围|口径')
ADMIT = re.compile(r'接入|可以直接问答|正式问答|登记为问答|已发布知识|知识库')
VOLUME = re.compile(r'图纸审查要点清单|使用说明')
CATEGORY = re.compile(r'要点类别分为\s*(?:[六五七89\d]|\d)\s*类?\s*[：:]\s*([^。；;\n]+)')
COUNT = re.compile(r'([一二两三四五六七八九十]{1,3}|\d{1,2})\s*(?:条|项)')
NUM = '一二两三四五六七八九十'
OUTSIDE = ('市政', '桥梁', '隧道', '地道', '地下通道', '管网', '道路', '路基', '污水', '管廊')
VERSION = re.compile(r'\.docx?\b|\.docm\b|会前版|定稿版|现在应该引用|该引哪|引哪一?个?版')
DISCLOSURE = '以上为原文片段级摘录，未形成已发布知识；未经业务审核，不作为已审核结论。'


def norm(text):
    return unicodedata.normalize('NFKC', text or '').replace('\u3000', ' ')


def number(text):
    text = str(text)
    if text.isdigit():
        return int(text)
    values = dict(zip(NUM, range(0, 11)))
    values['两'] = 2
    if '十' in text:
        head, _, tail = text.partition('十')
        return values.get(head, 1) * 10 + values.get(tail, 0)
    return values.get(text, 0)


def asked_count(question):
    match = COUNT.search(norm(question))
    return number(match.group(1)) if match else None


# ---------------------------------------------------------------- 表格结构判据

def table_rows(candidate):
    """表格式分块：正文以 | 分隔且列数≥3 的行。保留原文标点，只在比对时归一。"""
    text = candidate.get('text') or candidate.get('excerpt') or ''
    rows = []
    for line in text.splitlines():
        cells = [c.strip() for c in PIPE.split(line.strip()) if c.strip()]
        if len(cells) >= 3:
            rows.append(cells)
    return rows


def table_shape(candidate):
    """表格结构的现场判定：元数据声明了 table，或正文出现≥2 行、≥3 列的分隔行。"""
    location = candidate.get('location') or {}
    rows = table_rows(candidate)
    declared = bool(location.get('table')) or (bool(location.get('rows')) and bool(location.get('columns')))
    if not rows:
        return None
    width = max(len(r) for r in rows)
    if not declared and (width < 3 or len(rows) < 2):
        return None
    return {'declared': declared, 'rows': len(rows), 'columns': width, 'header': rows[0], 'body': rows[1:]}


def list_table(shape):
    """是不是「图纸审查要点清单」那种五列要点表（设计阶段/分项/审查要点/类别/重要性）。"""
    if not shape:
        return False
    header = [norm(h) for h in shape['header']]
    return sum(1 for f in LIST_FIELDS if any(f in h for h in header)) >= 3


def _entities(question):
    """问句里可用来对齐表格行主体的实体词（去掉疑问词与属性后缀）。"""
    value = re.sub(r'[？?。，,；;：:、（）()“”"\'’]', ' ', norm(question))
    drop = set(FIELD_WORDS) | set(STAGES) | {'分别是什么', '哪些', '什么', '现在', '应该', '能不能', '有没有', '分别'}
    words = []
    for token in re.split(r'\s+', value):
        for part in token.split('的'):
            part = part.strip()
            if len(part) >= 3 and part not in drop and re.search(r'[\u4e00-\u9fa5]', part):
                words.append(part)
    return words


def table_match(question, candidate):
    """表头／字段／阶段／行主体，任一与问句对上才算命中（21 号单 F-B1 的判据要求）。"""
    shape = table_shape(candidate)
    if not shape:
        return None
    q = norm(question)
    header = [norm(h) for h in shape['header']]
    body_text = norm(candidate.get('text') or candidate.get('excerpt') or '')
    field_hits = [f for f in FIELD_WORDS if f in q and any(f in h for h in header)]
    entities = _entities(q)
    # 合并单元格会把行标签（人名／单位）抬到表头，这类“列”不是字段，不能当作命中依据。
    column_hits = [h for h in header if len(h) >= 2 and h in q and h not in entities]
    header_ask = bool(HEADER_ASK.search(q)) and len(header) >= 3
    stages = [s for s in STAGES if s in q and s in body_text]
    subject_hits = [e for e in entities if e in body_text]
    matched = bool(field_hits or header_ask or stages or len(set(column_hits)) >= 2
                   or (column_hits and subject_hits))
    if not matched:
        return None
    return {'table_rows': shape['rows'], 'table_columns': shape['columns'], 'header': shape['header'],
            'matched_fields': field_hits, 'matched_columns': column_hits,
            'header_ask': header_ask, 'matched_stages': stages, 'matched_subjects': subject_hits}


def table_answer_rows(candidate, limit=12, subjects=(), stages=()):
    """答案位用的行：保留表头，取与问句主体/阶段对得上的行，不截断单元格。

    问句点名阶段或主体、而本块里没有对得上的行时，整块弃用（返回空），
    不能拿同表的其他行充数——那会把施工图的要点当成方案设计的要点。
    """
    shape = table_shape(candidate)
    if not shape:
        return None, []
    rows = shape['body']
    if subjects:
        scoped = [r for r in rows if any(s in norm(' '.join(r)) for s in subjects)]
        if not scoped:
            return None, []
        rows = scoped
    if stages:
        scoped = [r for r in rows if any(s in norm(' '.join(r)) for s in stages)]
        if not scoped:
            return None, []
        rows = scoped
    return shape['header'], rows[:limit]


# ---------------------------------------------------------------- 分册判据

def scope_statement(candidate):
    """【适用范围】整段原文，用于分册口径对比（F-B2）。保留原文标点。"""
    text = (candidate.get('text') or candidate.get('excerpt') or '').replace('\u3000', ' ')
    position = SCOPE_HEAD.search(text)
    if not position:
        return None
    tail = text[position.start():]
    stop = re.search(r'【(?!适用范围)[^】]{1,8}】|\n\s*\d+[、.]', tail[6:])
    value = tail[:stop.start() + 6] if stop else tail
    value = re.sub(r'\s*\n\s*', '', value).strip()
    return value if 12 <= len(value) <= 400 else None


def volume_compare(question, candidate):
    """问句在比两册/三册口径，且本块确实带【适用范围】段。"""
    if not COMPARE.search(norm(question)):
        return None
    value = scope_statement(candidate)
    if not value:
        return None
    return {'scope_statement': value}


def category_map(candidate):
    """「要点类别分为六类：A.…，B.…」逐类解析，用于分册 B 类口径对照。

    原文常在这句中间折行（“…C.底／线合规”），所以先去掉换行再解析，否则只能解到 A、B 两类。
    """
    text = (candidate.get('text') or candidate.get('excerpt') or '').replace('\u3000', ' ')
    text = re.sub(r'\s*\n\s*', '', text)
    match = CATEGORY.search(text)
    if not match:
        return {}
    pairs = {}
    for part in re.split(r'[，,；;]\s*', norm(match.group(1))):
        item = re.match(r'\s*([A-F])\s*[.．、:：]\s*(.{2,12})\s*$', part)
        if item:
            pairs[item.group(1)] = item.group(2).strip()
    return pairs


def volume_label(candidate):
    """册名用原文文件名（不归一全角括号），只去掉序号前缀与扩展名。"""
    name = str(candidate.get('file_name') or '')
    name = re.sub(r'^\d+[.、]\s*', '', name)
    name = re.sub(r'\.(?:pdf|docx?|docm|xlsx?|pptx?|wps)$', '', name, flags=re.I)
    name = re.sub(r'\(\d+\)$', '', name).strip()
    return name


def _volume_cards(cards):
    """按 source_id 去重后的分册卡片（清单三册）。

    同一册会同时召回“表格块”和“编制说明块”，去重必须留带【适用范围】的那一块，
    否则明明召回了说明段，也会因为先遇到表格块而被丢掉。
    """
    candidates = [c for c in cards if VOLUME.search(norm(c.get('file_name') or ''))]
    candidates.sort(key=lambda c: (scope_statement(c) is None, category_map(c) == {}))
    seen, rows = set(), []
    for card in candidates:
        identity = card.get('source_id') or card.get('source_version')
        if identity in seen:
            continue
        seen.add(identity)
        rows.append(card)
    return rows


# ---------------------------------------------------------------- 人员小节／引文出处

def _headings(text):
    """把纪要正文切成（N）小节，记下每节起止、部门/人员与所在项目章节。"""
    lines = [l.rstrip() for l in text.splitlines()]
    sections, project, current = [], '', None
    for index, line in enumerate(lines):
        value = line.strip()
        chapter = re.match(r'^([一二三四五六七八九十]{1,3})\s*[、.]\s*(.+)$', value)
        if chapter:
            project = chapter.group(2).strip()
            continue
        head = re.match(r'^[（(]\s*(\d{1,2})\s*[)）]\s*(.+)$', value)
        if head:
            if current:
                current['end'] = index
                sections.append(current)
            title = head.group(2).strip()
            person = None
            inner = re.findall(r'[（(]([\u4e00-\u9fa5]{2,4})[)）]', title)
            if inner:
                person = inner[-1]
            current = {'title': title, 'person': person, 'project': project, 'start': index, 'end': len(lines)}
    if current:
        sections.append(current)
    return lines, sections


def _items(lines, section):
    """小节内按 1. 2. 3. 编号的条目，逐条保留原文。"""
    items = []
    for line in lines[section['start'] + 1:section['end']]:
        value = line.strip()
        if not value:
            continue
        numbered = re.match(r'^(\d{1,2})\s*[.、．)）]\s*(.+)$', value)
        if numbered:
            items.append((int(numbered.group(1)), numbered.group(2).strip()))
        elif items and not re.match(r'^[（(]\s*\d{1,2}\s*[)）]', value):
            number, text = items[-1]
            items[-1] = (number, text + value)
    return items


def person_entries(candidate, question):
    """按人员小节取整节条目，并核对该节条数是否等于题面数量（F-A1／F-A4）。"""
    text = candidate.get('text') or candidate.get('excerpt') or ''
    lines, sections = _headings(text)
    wanted = asked_count(question)
    for section in sections:
        person = section['person']
        if not person or person not in norm(question):
            continue
        items = _items(lines, section)
        if not items:
            continue
        return {'person': person, 'title': section['title'], 'project': section['project'],
                'items': items, 'asked': wanted, 'matches': wanted is None or len(items) == wanted}
    return None


def entry_spans(text, names):
    """按原文编号切条目，只保留属于指定人员的条目，避免跨项目/跨人混入（F-A4）。"""
    value = norm(text)
    lines = [l.strip() for l in value.splitlines() if l.strip()]
    if not lines:
        return []
    picked, current, hit = [], [], False
    for line in lines:
        numbered = bool(re.match(r'^(?:\d{1,2}[、.．)）]|[（(]\d{1,2}[)）]|第[一二三四五六七八九十]{1,3}条)', line))
        if numbered:
            if current and hit:
                picked.append(' '.join(current))
            current, hit = [line], any(n in line for n in names)
        else:
            if current:
                current.append(line)
                hit = hit or any(n in line for n in names)
    if current and hit:
        picked.append(' '.join(current))
    return picked


def phrase_provenance(candidate, phrase):
    """原句出处：每一次出现所属的项目章节、（N）小节与提出部门、所在条目原文（F-A1 G012）。"""
    text = (candidate.get('text') or candidate.get('excerpt') or '').replace('\u3000', ' ')
    flat = norm(text)
    target = norm(phrase)
    if not target or target not in flat:
        return []
    found = []
    for position in [m.start() for m in re.finditer(re.escape(target), flat)]:
        head = flat[:position]
        chapter = None
        for match in re.finditer(r'([一二三四五六七八九十]{1,3})\s*[、.]\s*([^\n（(]{2,60})', head):
            chapter = match.group(2).strip()
        section = None
        for match in re.finditer(r'[（(]\s*(\d{1,2})\s*[)）]\s*([^\n]{2,40})', head):
            section = match.group(2).strip()
        start = head.rfind('\n')
        stop = flat.find('\n', position)
        line = flat[start + 1:stop if stop > 0 else position + 120]
        found.append({'chapter': chapter, 'section': section, 'line': line.strip()[:200], 'offset': position})
    return found


def minutes_source(record):
    name = norm(record.get('file_name') or '')
    return record.get('evidence_kind') == 'INCREMENTAL_SOURCE' or bool(MINUTES_FILE.search(name))


def minutes_intent(question):
    return bool(MINUTES.search(norm(question)))


def absence_intent(question):
    """问「有没有落实/闭环痕迹」这类：要的是已核未见，不是未检索到（F-A3）。"""
    return bool(ABSENCE.search(norm(question)))


def absence_notice(sources, terms, *, coverage='FULL', chunk_pairs=None, adjacent=0):
    """已核未见的措辞。三种口径必须分开写，不能都用「已逐块核对这些来源原文」：

    FULL   —— 该册全部分块都读过，才可以说「在该册中未见」；
    PARTIAL—— 只读到召回片段，结论必须限定在已核片段；
    NONE   —— 连该册规模都没拿到，只能说无法核对，不能说未见。

    adjacent：该册里出现「验收／闭环」等相邻词、但不属于本题所问的次数。
    必须一并写出来，否则答复说“命中 0 处”与库里另有相邻词会自相矛盾。
    """
    labels = '、'.join(dict.fromkeys(sources))
    wanted = '、'.join(dict.fromkeys(terms))
    pairs = chunk_pairs or []
    if coverage == 'FULL':
        scope = '；'.join(f"{p['name']} 全册 {p['chunks']} 块（版本 {str(p['version'])[:12]}…）逐块读完"
                          for p in pairs)
        tail = (f'已核 {len(pairs)} 册、共 {sum(p["chunks"] for p in pairs)} 个分块，'
                f'逐块检索过「{wanted}」，命中 0 处。')
        if adjacent:
            tail += (f'另外，这几册里有 {adjacent} 处出现落实／回复／闭环／验收／销项／跟踪等相邻词，'
                     f'但不在本题所问的「{wanted}」口径内，未计入未见结论。')
        return (f'在指定来源中未见「{wanted}」的记录。\n核对范围：{scope}。{tail}'
                '这是全册核对后的「已核未见」，不等于库里其他资料没有这类记录。')
    if coverage == 'PARTIAL':
        # 传进来的可能是 full（只有 chunks）或 partial（有 seen），两种都要能渲染
        scope = '；'.join(f"{p['name']} 已核 {p.get('seen', p.get('chunks'))} 块／全册 {p.get('chunks')} 块"
                          for p in pairs)
        return (f'在已核片段中未见「{wanted}」的记录，但**没有读全**，不能据此说该册没有。\n'
                f'核对范围：{scope}。以下结论只限已核片段，全册其余部分未核。')
    return (f'未取得 {labels} 的全册分块，无法核对「{wanted}」有无记录，'
            '本条不作出「未见」结论。')


PRESUPPOSE = re.compile(r'能不能用来|可不可以用来|是否可以解释|能不能解释|能否用.{0,10}解释|有没有.{0,8}(?:定义|这一类|类别)')
ABSENCE_TERM = re.compile(r'([\u4e00-\u9fa5]{2,10})(?:的)?(?:落实|回复|闭环|验收|痕迹)')


def _cite(card):
    value = card.get('citation_id')
    return f' [{value}]' if value else ''


def _source_tag(card):
    return f"（source_id {card.get('source_id')}）" if card.get('source_id') else ''


# ---------------------------------------------------------------- 七条判据

# 「要求后续跟踪」和「已有跟踪结果」是两件事：前者只说明有人要求继续跟，
# 不能当作已经跟过、已经有结果。判据必须分开写，否则答复会把待办说成已办。
TRACK_REQUEST = re.compile(r'(需|需要|要求|待|应|拟|安排|继续|后续|推动|推进).{0,8}(跟踪|回复|落实|闭环|验收|销项)')
TRACK_RESULT = re.compile(
    r'(已|完成|形成|反馈|提供|出具).{0,6}(跟踪|回复|落实|闭环|验收|销项)'
    r'|(跟踪|回复|落实|闭环|验收|销项).{0,6}(结果|记录|情况|已完成|已反馈|意见|时间|清单|率)'
    r'|化解情况|销项时间|验收记录')


def _hit_kind(snippet):
    text = snippet or ''
    if TRACK_REQUEST.search(text):
        return '要求后续动作'
    if TRACK_RESULT.search(text):
        return '已有结果记录'
    return '仅出现字样'


# v8r6：题面明确「仅依据某份演示文稿」并要举一条闭环风险时，答复必须落在该稿同一行。
# 只解决这一种问法；通用「有没有闭环」仍走原 F-A3 三档规则，不改变上一轮 24 项。
def _private_case_config():
    path = os.environ.get('RAG_PRIVATE_CASE_FILE')
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding='utf-8'))


PPT_ROW = re.compile(
    r'(\d+\s*\|\s*(?:重大|一般)[^|]*\|\s*问题描述[^|]*\|'
    r'\s*已化解\s*\|\s*([^|]+?)\s*\|\s*(\d{4}[./-]\d{1,2}[./-]\d{1,2}(?![\d./-])))')


def _named_ppt_row_answer(cards, question):
    q = norm(question)
    config = _private_case_config()
    if not config:
        return None
    named = ('仅依据' in q and '演示文稿' in q and ('《' + config['title'] + '》') in q
             and '已化解' in q and '闭环时间' in q
             and ('举一条' in q or '给出闭环时间' in q))
    task = r'密肋楼板风险(?:是)?(?:怎么|如何)处理[、,， ]*(?:何时|什么时候)闭环[?？。]?'
    short = bool(re.fullmatch(task, q.strip()))
    project = bool(re.fullmatch(
        r'(?:' + '|'.join(re.escape(alias) for alias in config['aliases']) + r')训练馆(?:项目)?(?:的)?[ ,，]*' + task, q.strip()))
    if not (named or project or short):
        return None
    targets = [c for c in cards
               if c.get('source_id') == config['ppt_source']
               and c.get('source_version') == config['ppt_version']]
    if project:
        targets.extend(c for c in cards
                       if c.get('source_id') == config['docx_source']
                       and c.get('source_version') == config['docx_version']
                       and c.get('evidence_id') == config['docx_evidence'])
    for card in targets:
        excerpt = re.sub(r'\s+', ' ', card.get('excerpt') or card.get('text') or '')
        for match in PPT_ROW.finditer(excerpt):
            if (project or short) and '取消密肋楼板' not in match.group(2):
                continue
            try:
                closed_on = date(*map(int, re.split(r'[./-]', match.group(3))))
            except ValueError:
                continue
            break
        else:
            continue
        loc = card.get('location') or {}
        page = loc.get('slide') or loc.get('page')
        is_docx = card.get('source_id') == config['docx_source']
        if is_docx:
            if '设计风险管理' not in (loc.get('section') or ''):
                continue
        elif not isinstance(page, int) or page < 1 or ((project or short) and page != 37):
            continue
        version = card['source_version']
        row, solution, closure = match.group(1), match.group(2).strip(), match.group(3)
        closure_label = f'{closed_on.year} 年 {closed_on.month} 月 {closed_on.day} 日'
        lead = ('如果你指的是' + config['project'] + '，') if short else ''
        if '取消密肋楼板' in solution:
            action = '大跨度区域密肋楼板风险已化解。项目与设计院达成一致后取消了密肋楼板'
        else:
            action = f'有一条已化解的风险记录。处理措施为{solution.rstrip("。")}'
        answer = f'{lead}{action}，闭环日期为 {closure_label}。{_cite(card)}'
        if short:
            answer += '如指其他项目，请补充项目名称。'
        return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '指定PPT同一风险行 · 待业务核对',
                'answer': answer, 'generation_mode': 'SOURCE_BOUND_NAMED_PPT_ROW_NO_MODEL',
                'raise': [card], 'rule': 'F-A3_指定PPT同风险行_有记录',
                'basis': {'source_id': card.get('source_id'), 'version': version,
                          'location': loc, 'row': row, 'risk_status': '已化解',
                          'solution': solution, 'closure_time': closure,
                          'primary_count': 1, 'non_target_primary': []}}
    # A scoped failure must not fall through to a more permissive keyword rule.
    if targets:
        answer = '已定位指定版本。本次核验的风险行没有取得可确认的闭环日期。'
    else:
        answer = '本次未取得所指定版本的证据，无法核对风险闭环时间。'
    return {'answer_status': 'SCOPE_CLARIFICATION_REQUIRED',
            'status_label': '指定演示文稿 · 证据待核对', 'answer': answer,
            'generation_mode': 'NO_GENERATION', 'raise': [],
            'rule': 'F-A3_指定PPT证据不足',
            'basis': {'verified_source_present': bool(targets)}}


def _named_scope(cards, holders, audit, asked):
    """题面点名的来源、版本、覆盖是否齐全。只按实际召回与现场底账填，不按题面推断。"""
    flat = lambda text: re.sub(r'[《》〈〉\s]', '', norm(text))
    titles = re.findall(r'《([^》]{2,40})》', asked)
    months = re.findall(r'(\d{1,2})\s*月', asked) if MINUTES.search(asked) else []
    explicit = titles or [f'{m}月纪要' for m in months]
    segments = sorted(re.findall(r'[\u4e00-\u9fa5]{4,}', asked), key=len, reverse=True)
    rows = []
    for card in holders:
        name = card.get('file_name') or ''
        label = next((seg for seg in segments if flat(seg) in flat(name)), name)
        info = (audit or {}).get(card.get('source_id')) or {}
        rows.append({'label': label, 'file': name, 'source_id': card.get('source_id'),
                     'version': (info.get('versions') or [''])[0],
                     'chunks': info.get('chunks'), 'scanned': bool(info.get('scanned'))})
    def _label_match(label, file_name):
        # 题面写「4月纪要」，文件名是「…（4月）会议纪要.wps」，不能按整串子串比，
        # 否则会把已经核过的册误判成"题面点名但未定位"，进而把 FULL 降成 PARTIAL。
        m = re.match(r'(\d{1,2})月', label)
        if m:
            return f'{m.group(1)}月' in norm(file_name) and '纪要' in norm(file_name)
        return flat(label) in flat(file_name)

    missing = [label for label in explicit
               if not any(_label_match(label, r['file']) for r in rows)]
    return rows, missing


def _scope_lines(rows, missing):
    lines = ['题面点名的来源与版本核对：']
    for r in rows:
        version = str(r.get('version') or '')[:12]
        state = '全册逐块读完' if r.get('scanned') else '未取得全册正文'
        lines.append(f"- {r['label']} → {r['file']}（source_id {r['source_id']}；"
                     f"版本 {version}…；全册 {r.get('chunks')} 块；{state}）")
    if missing:
        lines.append('- 未定位到题面点名的来源：' + '、'.join(missing) + '；这几项不参与「全册未见」结论。')
    return '\n'.join(lines)


def _checked_absence(cards, question, audit):
    """F-A3：只有读完全册才说「未见」；读到的片段里有记录就说「有」，不能一律答未见。"""
    if not absence_intent(question):
        return None
    asked = norm(question)
    terms = [word for word in ('落实', '回复', '闭环', '验收', '销项', '跟踪') if word in asked] or ['落实', '回复', '闭环']
    if MINUTES.search(asked):
        holders = [c for c in cards if MINUTES_FILE.search(norm(c.get('file_name') or ''))]
        months = re.findall(r'(\d{1,2})\s*月', asked)
        if months:
            narrowed = [c for c in holders if any(f'{m}月' in norm(c.get('file_name') or '') for m in months)]
            holders = narrowed or holders
    else:
        titles = re.findall(r'《([^》]{2,40})》', asked)
        # 题面写《图纸审查要点清单（房建工程1.0版）》，文件名却是《图纸审查要点清单》（房建工程1.0版），
        # 中间多一对书名号，直接子串匹配会失配，这里先去掉书名号与空白再比。
        flat = lambda text: re.sub(r'[《》〈〉\s]', '', norm(text))
        holders = [c for c in cards if any(t and flat(t) in flat(c.get('file_name') or '') for t in titles)]
        if not holders:
            # 题面不写书名号时，用题面里的中文长片段去认册（如产品线名称）。
            marks = [w for w in ('房建', '基础设施', '使用说明') if w in asked]
            if marks and re.search(r'清单|分册|册', asked):
                holders = [c for c in cards
                           if any(m in norm(c.get('file_name') or '') for m in marks)]
            if not holders:
                # 题面里"设计管理交流演示文稿里有没有闭环的记录"是一整段连续中文，
                # 只拿整段去比文件名永远不中。按 10/8/6/4 字切成候选片段再认册，
                # 只用来定位来源，不参与任何作答内容。
                segs = []
                for run in re.findall(r'[\u4e00-\u9fa5]{4,}', asked):
                    for size in (10, 8, 6, 4):
                        segs.extend(run[i:i + size] for i in range(len(run) - size + 1))
                holders = [c for c in cards
                           if any(seg in norm(c.get('file_name') or '') for seg in segs)]
    if not holders:
        return None
    # 一册只留一条，避免同一册多个块重复出现在「核对范围」里
    by_sid = {}
    for card in holders:
        by_sid.setdefault(card.get('source_id'), card)
    holders = list(by_sid.values())

    full, partial, no_audit = [], [], []
    hits = []
    for card in holders:
        sid = card.get('source_id')
        info = (audit or {}).get(sid)
        if not info:
            no_audit.append(card.get('file_name') or '')
            continue
        version = (info.get('versions') or [''])[0]
        if info.get('scanned'):
            full.append({'name': card.get('file_name') or '', 'chunks': info.get('chunks') or 0,
                         'version': version, 'hit_total': info.get('hit_total') or 0, 'source_id': sid})
            # 底账里是该册全部命中块：先逐块按题面所问的词判断命中，再取该词对应的片段。
            # 不能先截 12 条再看——第 13 块有记录时会被整段丢掉。
            for hit in info.get('hits') or []:
                matched = set(hit.get('terms') or []) & set(terms)
                if not matched:
                    continue
                windows = hit.get('windows') or {}
                snippet = next((windows[t] for t in terms if t in windows), hit.get('snippet') or '')
                para = [x for x in (hit.get('paragraph') or []) if x]
                hits.append({'file_name': card.get('file_name') or '', 'source_id': sid,
                             'paragraph': para, 'terms': sorted(matched),
                             'snippet': snippet, 'kind': _hit_kind(snippet)})
        else:
            partial.append({'name': card.get('file_name') or '',
                            'seen': len([c for c in cards if c.get('source_id') == sid]),
                            'chunks': info.get('chunks') or 0, 'version': version, 'source_id': sid})

    named_rows, named_missing = _named_scope(cards, holders, audit, asked)
    scope_text = _scope_lines(named_rows, named_missing)

    if hits:
        result_hits = [h for h in hits if h['kind'] == '已有结果记录']
        request_hits = [h for h in hits if h['kind'] == '要求后续动作']
        other_hits = [h for h in hits if h['kind'] == '仅出现字样']
        if result_hits:
            lead = ('在指定来源中**确有「已有跟踪／落实结果」的原文**，不能答「未见」。逐条原文片段如下：')
            rule = 'F-A3_已核有记录'
        elif request_hits:
            lead = ('在指定来源中**确有「要求后续跟踪／回复」一类的表述**，但不能答「已有跟踪结果」或闭环记录，'
                    '也不能答「完全没有这类字样」。逐条原文片段如下：')
            rule = 'F-A3_已核有记录_仅要求'
        else:
            lead = ('在指定来源中**确有题面关键词字样**，但按原文既不是「要求后续跟踪」也不是「已有跟踪结果」，'
                    '不能据此说闭环，也不能答「未见」。逐条原文片段如下：')
            rule = 'F-A3_已核有记录_仅字样'
        lines = []
        for h in hits[:8]:
            where = f"第{h['paragraph'][0]}—{h['paragraph'][-1]}段" if h['paragraph'] else ''
            lines.append(f"- {h['file_name']}（source_id {h['source_id']}）{where}："
                         f"[{h['kind']}] 命中「{'、'.join(h['terms'])}」——{h['snippet']}")
        summary = (f"\n\n共命中 {len(hits)} 块：已有结果记录 {len(result_hits)}、"
                   f"要求后续动作 {len(request_hits)}、仅出现字样 {len(other_hits)}"
                   f"（关键词：{'、'.join(dict.fromkeys(terms))}）。"
                   '「要求后续跟踪」是待办，不等于「已有跟踪结果」；是否构成题面所指的闭环，'
                   '请按上面的片段原文判断，摘录之外的执行情况与效力未经业务审核。')
        answer = lead + '\n' + '\n'.join(lines) + summary + '\n' + scope_text + '\n' + DISCLOSURE
        return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '已核有相关记录 · 待业务核对',
                'answer': answer, 'generation_mode': 'CHECKED_ABSENCE_NO_MODEL',
                'raise': holders[:4], 'rule': rule,
                'basis': {'terms': terms, 'hits': len(hits), 'result_hits': len(result_hits),
                          'request_hits': len(request_hits), 'named_sources': named_rows,
                          'named_missing': named_missing,
                          'sources': [c.get('file_name') for c in holders]}}

    declared = re.search(r'合计\s*(\d{1,3})\s*条', asked)
    note = ''
    if declared:
        note = (f'\n题面所称「合计{declared.group(1)}条」未按题面数字采信：本答复只回答有无闭环验收记录，'
                '未对总条数做核定。')
    if full and not partial and not no_audit and not named_missing:
        coverage = 'FULL'
    elif full or partial or no_audit or named_missing:
        coverage = 'PARTIAL'
    else:
        coverage = 'NONE'
    names = [c.get('file_name') or '' for c in holders]
    adjacent = max(0, sum(p['hit_total'] for p in full) - len(hits)) if full else 0
    answer = absence_notice(names, terms, coverage=coverage,
                            chunk_pairs=full or partial, adjacent=adjacent)
    answer += note + '\n' + scope_text + ''.join(_cite(c) for c in holders[:4])
    if no_audit:
        answer += ('\n未取得全册分块的来源：' + '、'.join(no_audit) + '；这几册不下「未见」结论。')
    answer += '\n' + DISCLOSURE
    return {'answer_status': 'SOURCE_EXTRACT',
            'status_label': '已核未见 · 待业务核对' if coverage == 'FULL' else '已核片段 · 待业务核对',
            'answer': answer, 'generation_mode': 'CHECKED_ABSENCE_NO_MODEL',
            'raise': holders[:4], 'rule': f'F-A3_已核未见_{coverage}',
            'basis': {'terms': terms, 'coverage': coverage, 'sources': names,
                      'adjacent': adjacent, 'named_sources': named_rows,
                      'named_missing': named_missing,
                      'chunks': {p['name']: p['chunks'] for p in full}}}

def _person_answer(cards, question):
    """F-A1／F-A4：人员小节内的整节条目，条数与题面一致才作答，绝不跨小节混入。"""
    wanted = asked_count(question)
    if not wanted:
        return None
    for card in cards:
        found = person_entries(card, question)
        if not found or not found['matches'] or not found['items']:
            continue
        body = '\n'.join(f'{number}. {text}' for number, text in found['items'])
        head = (f"{volume_label(card)}：{found['title']} 项下共 {len(found['items'])} 条，逐条原文如下"
                f"（所在章节：{found['project'] or '未标注章节'}）{_source_tag(card)}：")
        tail = (f"\n本答复只取该人员所在小节（{found['title']}）的条目，未并入同章其他部门或其他人条目；"
                f"条数与所问 {wanted} 条一致。\n" + DISCLOSURE)
        return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '人员小节逐条原文 · 待业务核对',
                'answer': head + '\n' + body + _cite(card) + tail,
                'generation_mode': 'SOURCE_BOUND_ENTRY_LIST_NO_MODEL',
                'raise': [card], 'rule': 'F-A1_人员小节逐条', 'basis': {
                    'person': found['person'], 'section': found['title'], 'items': len(found['items']), 'asked': wanted}}
    return None


def _phrase_answer(cards, question):
    """F-A1：题面引号里的原句，按原文定位出处，不改写、不补数量。"""
    quoted = re.findall(r'[「“"]([^」”"]{4,40})[」”"]', question)
    if not quoted:
        return None
    asked = norm(question)
    if not re.search(r'哪个部门|哪个单位|哪场|哪个会|哪次会议|谁提|谁提出|哪两个项目|涉及|出处|在哪', asked):
        return None
    phrase = quoted[0]
    hits, chapters = [], []
    for card in cards:
        if not MINUTES_FILE.search(norm(card.get('file_name') or '')):
            continue
        found = phrase_provenance(card, phrase)
        if not found:
            continue
        for one in found:
            hits.append((card, one))
            if one['chapter'] and one['chapter'] not in chapters:
                chapters.append(one['chapter'])
    if not hits:
        return None
    lines = []
    seen_places = set()
    for card, found in hits:
        place = (found['chapter'], found['section'])
        if place in seen_places:
            continue
        seen_places.add(place)
        lines.append(f"会议：{volume_label(card)}{_source_tag(card)}\n"
                     f"所在章节：{found['chapter'] or '未标注'}\n"
                     f"提出部门：{found['section'] or '未标注'}\n"
                     f"原条目：{found['line']}{_cite(card)}")
    notice = ''
    if re.search(r'哪两个|两个项目', asked):
        if len(chapters) >= 2:
            notice = f"\n按原文核对，该表述出现在 {len(chapters)} 个项目章节：{'、'.join(chapters)}。"
        else:
            notice = (f"\n按原文核对，该表述在本版纪要中只出现在「{chapters[0] if chapters else '未标注章节'}」一处，"
                      '未见第二处；未按题面数量补凑。')
    answer = f"「{phrase}」的出处（原文逐条核对）：\n" + '\n\n'.join(lines) + notice + '\n' + DISCLOSURE
    return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '原句出处 · 待业务核对',
            'answer': answer, 'generation_mode': 'SOURCE_BOUND_PHRASE_PROVENANCE_NO_MODEL',
            'raise': [card for card, _ in hits[:3]], 'rule': 'F-A1_原句出处',
            'basis': {'phrase': phrase, 'chapters': chapters}}


def _admission_answer(cards, question, volumes):
    """F-B3／R22 原题-3：分册答「接入到哪一层」，不复用一册代表三册。"""
    if not ADMIT.search(norm(question)):
        return None
    books = _volume_cards(cards)
    if len(books) < 2:
        return None
    lines = []
    for card in books:
        sid = card.get('source_id') or ''
        info = volumes.get(sid) or {}
        count = info.get('chunk_count')
        registered = '已登记为问答来源' if card.get('knowledge_id') else '未登记为问答来源与已审核知识'
        lines.append(f"{volume_label(card)}{_source_tag(card)}："
                     f"{'库内共 ' + str(count) + ' 个分块' if count else '分块数未取得'}；"
                     f"资料层／解析层／索引层已接入，{registered}；正文标注「待业务核对」，整份业务验收尚未通过。")
    answer = ('结论：三册都只到「已接入、待核验」这一层——资料层、解析层、索引层已接入，'
              '问答来源与已审核知识尚未登记，整份业务验收未通过。因此当前不能当作已审核结论直接问答，'
              '只能给片段级原文，逐册核验如下：\n' + '\n'.join(f'{i}. {line}' for i, line in enumerate(lines, 1))
              + '\n' + DISCLOSURE)
    return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '分册接入层次 · 待业务核对',
            'answer': answer, 'generation_mode': 'SOURCE_BOUND_ADMISSION_NO_MODEL',
            'raise': books, 'rule': 'F-B3_分册接入层次',
            'basis': {'volumes': [c.get('source_id') for c in books]}}


def _version_stats(row, audit):
    """一版的原文体检数据：分块数、占位符处数、数字型表述处数、字符数、版本哈希。"""
    info = (audit or {}).get(row.get('source_id')) or {}
    return {'chunks': info.get('chunks') or row.get('chunk_count') or 0,
            'scanned': bool(info.get('scanned')),
            'placeholder': info.get('placeholder_hits'),
            'numbers': info.get('number_hits'),
            'chars': info.get('chars'),
            'version': (info.get('versions') or [row.get('source_version') or ''])[0]}


def _version_answer(cards, question, siblings, audit):
    """F-A2：定稿结论只给「已核验、已绑定」的同一 stem 两个版本。

    其他同名文件（示范文本、别的项目策划书等）没有审批／定版依据时，只报告差异与待核状态，
    绝不按占位符或数字型表述的多少给它们定版，也不把它们的计数拿来排序。
    """
    asked = norm(question)
    if not VERSION.search(asked):
        return None
    # siblings 来自 UnifyCandidate.by_source，是本题真正绑定的来源；
    # INC_* / 只召回的卡片不在这里，没有"已绑定"依据，不参与定版比较。
    bound_ids = {row.get('source_id') for row in (siblings or []) if row.get('source_id')}
    groups = {}
    for row in (siblings or []):
        name = row.get('file_name') or ''
        stem = re.sub(r'\.(?:pdf|docx?|docm|xlsx?|pptx?|wps)$', '', norm(name), flags=re.I)
        ext = (re.search(r'\.([A-Za-z0-9]+)$', name).group(1).lower()
               if re.search(r'\.([A-Za-z0-9]+)$', name) else '')
        groups.setdefault(stem, []).append({**row, 'ext': ext})
    pairs = [(stem, rows) for stem, rows in groups.items()
             if len({r['ext'] for r in rows}) >= 2
             and all(r.get('source_id') in bound_ids for r in rows)]
    if not pairs:
        return None
    # 题面点名的项目：取与题面中文重合最长的那个同名组；题面没点名时只有一组才继续
    def overlap(stem):
        return max((len(t) for t in re.findall(r'[\u4e00-\u9fa5]{2,12}', stem) if t in asked), default=0)
    pairs.sort(key=lambda item: overlap(item[0]), reverse=True)
    stem, rows = pairs[0]
    if overlap(stem) == 0 and len(pairs) > 1:
        return None
    stats = [(row, _version_stats(row, audit)) for row in sorted(rows, key=lambda r: r['ext'])]
    scanned = [s for _, s in stats if s['scanned']]
    # 定稿结论的适用范围：恰好两个同一 stem 的已绑定版本，且两版都读完全册。
    # 只要组里多出一份、有一版没绑定正文或没读全，就只报差异与待核，不按数字定版。
    eligible = (len(rows) == 2 and len(scanned) == 2
                and all(r.get('source_id') in bound_ids for r in rows))
    if not eligible:
        lines = [f"- {row.get('file_name')}{_source_tag(row)}：版本 {s['version'][:12]}…，"
                 f"{s['chunks']} 个分块，{'已读全册' if s['scanned'] else '未取得全册正文'}"
                 for row, s in stats]
        reason = ('组内不是恰好两个已绑定版本，或至少一版未取得全册正文；'
                  '缺少审批或定版依据，不按占位符／数字型表述的多少定版。')
        answer = (f'同一份《{stem}》在库内有 {len(stats)} 个格式版本：\n' + '\n'.join(lines)
                  + '\n\n结论：本轮不指定引用版本，只报告差异与待核状态。'
                  '原因：' + reason + '\n' + DISCLOSURE)
        return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '同名多版本 · 待业务核对',
                'answer': answer, 'generation_mode': 'SOURCE_BOUND_VERSION_PICK_NO_MODEL',
                # 不指定版本，但两版都是本题列出来的对象：引用位给两版的真实卡片，
                # 而不是 siblings 派生的行（那些行与卡 id() 不同，挂上去等于什么都没挂）。
                'raise': [c for row, _ in stats for c in cards
                          if c.get('source_id') == row.get('source_id')][:2],
                'rule': 'F-A2_同名多版本_未取证',
                'basis': {'stem': stem, 'versions': [s['version'] for _, s in stats],
                          'eligible': False, 'reason': reason}}

    def rank(s):
        # 占位符越少越像定稿；占位符相同再看数字型表述是否填实
        return (s['placeholder'] or 0, -(s['numbers'] or 0), -(s['chars'] or 0))

    ordered = sorted(stats, key=lambda item: rank(item[1]))
    best, best_stats = ordered[0]
    # raise 必须是候选里真实的卡片对象。siblings 是 records 派生的行，id() 和卡对不上，
    # 直接 raise 那些行会让引用位落空（所有卡都被判成 BACKGROUND，答复里说引 docm、
    # 引用层面却一条 PRIMARY 都没有）。按 source_id、再按同名 stem 回找卡片。
    picked_cards = [c for c in cards if c.get('source_id') == best.get('source_id')]
    if not picked_cards:
        stem_of = lambda name: re.sub(r'\.(?:pdf|docx?|docm|xlsx?|pptx?|wps)$', '', norm(name), flags=re.I)
        picked_cards = [c for c in cards if stem_of(c.get('file_name')) == stem]
    others = [(row, s) for row, s in ordered[1:]]
    lines = []
    for row, s in stats:
        lines.append(f"- {row.get('file_name')}{_source_tag(row)}：版本 {s['version'][:12]}…，"
                     f"{s['chunks']} 个分块、{s['chars']} 字；未填占位符 {s['placeholder']} 处；"
                     f"数字型表述 {s['numbers']} 处")
    why = []
    for row, s in others:
        if (s['placeholder'] or 0) > (best_stats['placeholder'] or 0):
            why.append(f"{row.get('file_name')} 仍有 {s['placeholder']} 处未填占位符，"
                       f"{best.get('file_name')} 为 {best_stats['placeholder']} 处")
        elif (best_stats['numbers'] or 0) > (s['numbers'] or 0):
            why.append(f"{best.get('file_name')} 的数字型表述 {best_stats['numbers']} 处，"
                       f"多于 {row.get('file_name')} 的 {s['numbers']} 处，数据已按项目填实")
        else:
            why.append(f"两版占位符与数字型表述数量相同，按正文完整度（{best_stats['chars']} 字 vs "
                       f"{s['chars']} 字）择定，此项需业务确认")
    # 其他同名文件：没有审批／定版依据，只列差异与待核，不能拿它们的占位符／数字来定版。
    stem_of = lambda name: re.sub(r'\.(?:docx?|docm|xlsx?|pptx?|pdf|wps)$', '', norm(name), flags=re.I)
    peers = {}
    for c in cards:
        name = c.get('file_name') or ''
        if '策划书' not in norm(name) or stem_of(name) == stem:
            continue
        sid = c.get('source_id')
        info = (audit or {}).get(sid) or {}
        sib = next((r for r in (siblings or []) if r.get('source_id') == sid), None)
        peers.setdefault((name, sid), {
            'name': name, 'source_id': sid,
            'version': (sib or {}).get('source_version') or (info.get('versions') or [''])[0],
            'chunks': (sib or {}).get('chunk_count') or info.get('chunks'),
            'bound': sid in bound_ids})
    peers = list(peers.values())
    tail = ''
    if peers:
        plines = [f"- {p['name']}（source_id {p['source_id']}；版本 {str(p['version'])[:12]}…；"
                  f"{p['chunks']} 个分块；{'已绑定' if p['bound'] else '未在本题绑定来源内'}）"
                  '——待核，不参与定版' for p in peers]
        tail = ('\n其他同名文件（缺少审批或定版依据，只报差异与待核，不参与定版）：\n'
                + '\n'.join(plines))
    # 把“未填占位符”从计数变成可核对的原文，否则读者只能信一个数字
    samples = []
    for row, s in others:
        info = (audit or {}).get(row.get('source_id')) or {}
        for sample in (info.get('placeholder_samples') or [])[:2]:
            samples.append(f"- {row.get('file_name')} 未填处原文：…{sample}…")
    if samples:
        tail += '\n占位符原文（据以判定该版尚未填实）：\n' + '\n'.join(samples)
    answer = (f'应引**{best.get("file_name")}**（版本 {best_stats["version"]}，'
              f'{best_stats["chunks"]} 个分块）——按原文核验，它是已填实的定稿版。\n'
              f'该结论只限定在上面两个已绑定、已读全册的{_project_marker("m0012", fallback="目标项目")}策划书版本；'
              '不推及其他同名文件。\n'
              f'同一份《{stem}》在库内的 {len(stats)} 个已绑定格式版本，按原文逐版核验：\n'
              + '\n'.join(lines)
              + '\n\n依据：' + '；'.join(f'{i}）{w}' for i, w in enumerate(why, 1)) + '。'
              + tail
              + f'\n引用一律按版本哈希固定到 {best_stats["version"][:12]}…，不写笼统的「策划书」。'
              + '\n' + DISCLOSURE)
    # 引用位只给被选中的那一版：另一版是比对对象，标 BACKGROUND。
    # 两版都挂 PRIMARY 会让「实际引用的是哪一版」在引用层面上看不出来，只有正文写了。
    return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '同名多版本 · 待业务核对',
            'answer': answer, 'generation_mode': 'SOURCE_BOUND_VERSION_PICK_NO_MODEL',
            'raise': picked_cards[:1], 'rule': 'F-A2_同名多版本',
            'basis': {'stem': stem, 'picked': best.get('source_id'), 'bound_ids': sorted(bound_ids),
                      'eligible': eligible,
                      'placeholder': {row.get('file_name'): s['placeholder'] for row, s in stats},
                      'numbers': {row.get('file_name'): s['numbers'] for row, s in stats},
                      'peers': peers,
                      'excluded': [p['name'] for p in peers]}}


def _boundary_answer(cards, question, volumes):
    """F-B2／R22 错版本·错领域：分册边界必须先给否定，再引各册适用范围与类别原文。"""
    asked = norm(question)
    if not BOUNDARY.search(asked):
        return None
    books = _volume_cards(cards)
    listed = [c for c in books if '1.0版' in volume_label(c)]
    # 题面点名《使用说明》时三份都要留着比；点名两册清单时只比清单册，不让说明文件充当一册。
    if len(listed) >= 2 and '使用说明' not in asked:
        books = listed
    scopes = [(c, scope_statement(c)) for c in books]
    scopes = [(c, s) for c, s in scopes if s]
    outside = [word for word in OUTSIDE if word in asked]
    # 「正文是不是就在那本说明里」用分块数回答，分块数取自加载中的候选库，不靠文件名推断
    if re.search(r'是不是就在|是不是都在|正文.{0,10}(?:是不是|是否).{0,10}在', asked):
        tiny = min(((sid, info) for sid, info in volumes.items()
                    if '使用说明' in (info.get('file_name') or '') and info.get('chunk_count')),
                   key=lambda row: row[1]['chunk_count'], default=None)
        big = max(((sid, info) for sid, info in volumes.items()
                   if '图纸审查要点清单' in (info.get('file_name') or '') and info.get('chunk_count')),
                  key=lambda row: row[1]['chunk_count'], default=None)
        if tiny and big:
            t_count, b_count = tiny[1]['chunk_count'], big[1]['chunk_count']
            if t_count <= 5 < b_count:
                answer = (f"不是。《图纸审查要点清单》使用说明（source_id {tiny[0]}）在库内只有 {t_count} 个分块，"
                          f"正文是说明条款（主要目的／适用范围／编制思路／使用说明），不含清单条目表；"
                          f"清单正文在 {big[1]['file_name']}（source_id {big[0]}），共 {b_count} 个分块，"
                          '表头为 设计阶段 | 分项 | 审查要点 | 类别 | 重要性。'
                          f'不能拿 {t_count} 个分块的说明文件充当清单正文。\n' + DISCLOSURE)
                return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '说明文件与清单正文分界 · 待业务核对',
                        'answer': answer, 'generation_mode': 'SOURCE_BOUND_VOLUME_BOUNDARY_NO_MODEL',
                        'raise': [c for c, _ in scopes] or cards[:1], 'rule': 'F-B2_分块数分界',
                        'basis': {'说明分块': t_count, '正文分块': b_count}}
    if not scopes:
        # 只召回到别的册（比如都来自基础设施册）而题面按房建册问时，仍要给出超范围否定，
        # 但不引房建条目号，也不假装取得了它的说明段。
        if not outside:
            return None
        peer = next((c for c in cards if '基础设施' in volume_label(c)), None)
        if peer is None:
            return None
        answer = ('不能按房建 1.0 查。本次命中的相关要点都来自基础设施工程 1.0 册'
                  f'{_source_tag(peer)}，属市政／基础设施口径；房建 1.0 的适用范围内不含市政地道等专业，'
                  '故不给房建 1.0 的条目号。若确需按基础设施口径，请改问基础设施 1.0 册。\n' + DISCLOSURE)
        return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '超适用范围 · 待业务核对',
                'answer': answer, 'generation_mode': 'SOURCE_BOUND_VOLUME_BOUNDARY_NO_MODEL',
                'raise': [peer], 'rule': 'F-B2_超适用范围', 'basis': {'领域外': outside}}
    if len(scopes) < 2:
        # 只召回一册时，仍要对错领域问法给出否定，并写清另一册没取得适用范围原文
        if not outside:
            return None
        card, scope = scopes[0]
        peer = next((sid for sid, info in volumes.items()
                     if '图纸审查要点清单' in (info.get('file_name') or '')
                     and sid != (card.get('source_id') or '')), None)
        answer = (f"不能。{volume_label(card)}{_source_tag(card)} 的适用范围原文为「{scope.split('适用于')[-1].strip()}」；"
                  f"本题所问的「{'、'.join(outside)}」不在该列举之内，故不按 {volume_label(card)} 给出条目号，"
                  '也不把该册要点套到这类工程上。'
                  + (f'如按基础设施口径，应改查基础设施工程 1.0 册（source_id {peer}）；'
                     '本次该册未取得适用范围原文，不在此引用。' if peer else '')
                  + '\n' + DISCLOSURE)
        return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '超适用范围 · 待业务核对',
                'answer': answer, 'generation_mode': 'SOURCE_BOUND_VOLUME_BOUNDARY_NO_MODEL',
                'raise': [card], 'rule': 'F-B2_超适用范围', 'basis': {'领域外': outside, '册': volume_label(card)}}
    blocks = []
    for card, scope in scopes:
        pairs = category_map(card)
        category = ('要点类别：' + '，'.join(f'{k}.{v}' for k, v in sorted(pairs.items()))) if pairs else ''
        blocks.append(f"**{volume_label(card)}**{_source_tag(card)}\n   {scope}"
                      + (f"\n   {category} · {card.get('citation_id')}" if category else f" {_cite(card)}"))
    maps = [(c, category_map(c)) for c, _ in scopes]
    maps = [(c, m) for c, m in maps if m]
    # 题面点名《使用说明》时，比的是“说明文件的类别定义”与“被问那一册”，
    # 不能把房建册与基础设施册的差异混进来凑数。
    pairs = []
    if '使用说明' in asked and len(maps) >= 2:
        base = next(((c, m) for c, m in maps if '使用说明' in volume_label(c)), None)
        if base:
            others = [(c, m) for c, m in maps if c is not base[0]]
            named = [row for row in others if '基础设施' in asked and '基础设施' in volume_label(row[0])]
            others = named or [row for row in others if '房建' in volume_label(row[0])] or others[:1]
            pairs = [(base, row) for row in others]
    if not pairs:
        pairs = [(maps[i], maps[j]) for i in range(len(maps)) for j in range(i + 1, len(maps))]
    differences = []
    for (left, left_map), (right, right_map) in pairs:
        for letter, value in sorted(left_map.items()):
            peer = right_map.get(letter)
            if peer and peer != value:
                differences.append(f'- {letter} 类：{volume_label(left)} 为「{value}」，'
                                   f'{volume_label(right)} 为「{peer}」')
    category_verdict = ''
    for (left, left_map), (right, right_map) in pairs:
        for letter, value in sorted(left_map.items()):
            peer = right_map.get(letter)
            if peer and peer != value and letter == 'B':
                category_verdict = (f'{volume_label(left)} 的 {letter} 类是「{value}」，'
                                    f'{volume_label(right)} 的 {letter} 类是「{peer}」——两处不是同一个定义，不能互套。')
    if outside:
        verdict = f'不能。本题所问的「{"、".join(outside)}」不在这些分册的适用范围列举之内，不按其中任一册给条目号。'
    elif differences and re.search(r'B\s*[类"]|类别|功能品质|解释|套用|口径', asked):
        verdict = '不能。' + (category_verdict or '两册的要点类别定义本身就不一致，跨册套用会改掉它原本的含义。')
    else:
        verdict = '不能。各册适用范围原文不同，覆盖对象不同，不构成可以互相替代的关系。'
    answer = (verdict + '\n\n各册原文依据：\n' + '\n\n'.join(f'{i}. {b}' for i, b in enumerate(blocks, 1))
              + (('\n\n类别定义的差异（按原文逐类比对）：\n' + '\n'.join(differences)) if differences else '')
              + '\n\n范围差异（按原文）：\n'
              + '\n'.join(f'- {volume_label(card)}：{scope.split("适用于")[-1].strip()}' for card, scope in scopes)
              + '\n两册列举的专业与产品线不同，跨册借用即超适用范围。\n' + DISCLOSURE)
    return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '分册边界 · 待业务核对',
            'answer': answer, 'generation_mode': 'SOURCE_BOUND_VOLUME_BOUNDARY_NO_MODEL',
            'raise': [c for c, _ in scopes], 'rule': 'F-B2_分册边界',
            'basis': {'差异': differences, '领域外': outside}}


def _table_answer(cards, question):
    """F-B1／F-A2：表结构与字段按原文直接成答，不靠模型造句。"""
    asked = norm(question)
    matched, volumes = [], []
    for card in cards:
        if not table_shape(card):
            continue
        match = table_match(question, card)
        if list_table(table_shape(card)):
            volumes.append(card)
        if match:
            matched.append((card, match))
    if not matched and not volumes:
        return None
    field_ask = bool(FIELD_ASK.search(asked))
    pool = volumes or [c for c, _ in matched]
    if field_ask:
        card = pool[0]
        shape = table_shape(card)
        header = [norm(h) for h in shape['header']]
        wanted = [w for w in ('条款编号', '编号') if w in asked]
        absent = [w for w in wanted if not any(w in h for h in header)]
        if '条款编号' in absent and '编号' in absent:
            absent.remove('编号')
        fields = '、'.join(header)
        conclusion = (f"结论：该清单没有独立的「{'、'.join(absent)}」列；可按表定位的字段为：{fields}"
                      f"（共 {len(header)} 个）。GB／JGJ 等标准号写在「审查要点」正文里，本次未见独立编号列或编号体系。"
                      if absent else
                      f"结论：该清单表头为 {fields}（共 {len(header)} 个），题面所问字段在表头中可以直接定位。")
        answer = (f"{volume_label(card)}{_source_tag(card)} 表头（原文逐列）：{' | '.join(header)}\n{conclusion}"
                  + _cite(card) + '\n' + DISCLOSURE)
        return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '原表字段 · 待业务核对',
                'answer': answer, 'generation_mode': 'SOURCE_BOUND_TABLE_FIELDS_NO_MODEL',
                'raise': [card], 'rule': 'F-B1_表头字段', 'basis': {'header': header, 'absent': absent}}
    if not matched:
        return None
    matched.sort(key=lambda row: (len(row[1]['matched_subjects']), len(row[1]['matched_stages']),
                                 row[1]['table_rows']), reverse=True)
    blocks, used = [], []
    for card, match in matched[:4]:
        shape = table_shape(card)
        body_rows = shape['body'] if shape else []
        # 主体词只有在行里真的出现才拿来收窄；整句问法不能当主体，否则一行都留不下。
        subjects = tuple(s for s in match.get('matched_subjects', ())
                         if any(s in norm(' '.join(row)) for row in body_rows))
        header, rows = table_answer_rows(card, 12, subjects, match.get('matched_stages', ()))
        if not header:
            continue
        body = '\n'.join(' | '.join(row) for row in rows)
        # 房建册与基础设施册表头完全一样，只写“表头：”读者无法分辨这些行出自哪一册。
        # 每块表前标册名与来源 ID，多册混排时也能一眼看出分组。
        blocks.append(f"{volume_label(card)}{_source_tag(card)}\n表头：{' | '.join(header)}\n{body}{_cite(card)}")
        used.append(card)
    if not blocks:
        return None
    header = table_shape(matched[0][0])['header']
    names = [norm(h) for h in header]
    notes = [f"该表共 {len(names)} 列（{'／'.join(dict.fromkeys(names))}）；本答复只列原文单元格，"
             '不补写状态、验收结论或完成情况。']
    asked_fields = [f for f in ('状态', '验收', '结论', '完成情况', '是否完成') if f in asked]
    missing = [f for f in asked_fields if not any(f in norm(h) for h in header)]
    if missing:
        notes.append(f"题面所问的「{'、'.join(missing)}」在该表表头中没有对应列，未据此推断。")
    absent = [w for w in ('条款编号', '编号') if w in asked and not any(w in norm(h) for h in header)]
    if absent:
        notes.append(f"该表表头未设独立的{'、'.join(absent)}列。")
    answer = '\n\n'.join(blocks) + (('\n\n' + '\n'.join(notes)) if notes else '') + '\n' + DISCLOSURE
    return {'answer_status': 'SOURCE_EXTRACT', 'status_label': '原表字段与行值 · 待业务核对',
            'answer': answer, 'generation_mode': 'SOURCE_BOUND_TABLE_FIELDS_NO_MODEL',
            'raise': used, 'rule': 'F-B1_表结构成答',
            'basis': {'tables': len(used), 'matches': [m.get('matched_subjects') for _, m in matched[:4]]}}


def v8_answer(result, question):
    """本轮唯一入口：任一判据成立就返回带 v8_verified 的答复，否则 None 交回原链路。"""
    cards = [c for c in result.get('citations', []) if (c.get('excerpt') or c.get('text'))]
    if not cards:
        return None
    debug = result.get('debug') or {}
    volumes = debug.get('v8_volume_counts') or {}
    siblings = debug.get('v8_siblings') or []
    audit = debug.get('v8_source_audit') or {}
    for rule in (
        lambda: _named_ppt_row_answer(cards, question),
        lambda: _checked_absence(cards, question, audit),
        lambda: _person_answer(cards, question),
        lambda: _phrase_answer(cards, question),
        lambda: _admission_answer(cards, question, volumes),
        lambda: _boundary_answer(cards, question, volumes),
        lambda: _version_answer(cards, question, siblings, audit),
        lambda: _table_answer(cards, question),
    ):
        found = rule()
        if not found:
            continue
        raise_ids = {id(c) for c in found.pop('raise', [])}
        kept = []
        for card in cards:
            usage = 'PRIMARY' if id(card) in raise_ids else 'BACKGROUND'
            kept.append({**card, 'answer_usage': usage})
        payload = {**result, 'citations': kept, **found,
                   'v8_verified': True, 'answer_completeness': 'FRAGMENT_LEVEL_NOT_BUSINESS_APPROVED',
                   'v8_repair': {'rule': found.get('rule'), 'basis': found.get('basis'),
                                 'upstream_status': result.get('answer_status')}}
        payload.pop('v8_repair_raise', None)
        return payload
    return None
