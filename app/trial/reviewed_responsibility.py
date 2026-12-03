"""Bounded responsibility extraction from the reviewed R25 source units."""
import json
import os
import re
import unicodedata
from pathlib import Path

from app.retrieval.named_source_scope import file_key,named_titles,path_key


TOPICS = ('设计进度计划','设计任务书')
ACTIONS = ('组织编制','组织评审','负责编制','编制','评审','审核','审批','交底')
ACTION = '|'.join(ACTIONS)
CLAUSE = re.compile(rf'(?:由谁|谁)(?:来|负责|进行)?({ACTION})')
TRAILING = re.compile(rf'((?:(?:{ACTION})(?:以及|和|与|、|，)?)+)(?:分别)?由?谁(?:负责)?$')
CONNECTORS = re.compile(r'^(?:与|和|以及|及|分别|需要|应|、|，|,|；|;|的|[？?。])*$')
LEVELS = {'一级','二级','三级'}
def _load_reviewed_config():
    path = os.environ.get('RAG_REVIEWED_RESPONSIBILITY_FILE')
    if not path:
        return None
    with open(path, encoding='utf-8') as f:
        config = json.load(f)
    for key in ('PROGRAM', 'TRAINING', 'LEGACY', 'PAGE_19', 'PAGE_20', 'PROGRAM_PATH', 'LEGACY_NAME'):
        if not isinstance(config.get(key), str) or not config[key]:
            raise ValueError(f'Invalid reviewed responsibility setting: {key}')
    for key in ('PLAN', 'TASK'):
        rows = config.get(key)
        if not isinstance(rows, list) or not rows:
            raise ValueError(f'Invalid reviewed responsibility setting: {key}')
        for row in rows:
            if not isinstance(row, list) or len(row) != 4 or not isinstance(row[0], int) or not isinstance(row[1], str) or not isinstance(row[3], list):
                raise ValueError(f'Invalid reviewed responsibility row: {key}')
            row[3] = set(row[3])
    return config


_REVIEWED = _load_reviewed_config()
if _REVIEWED:
    PROGRAM, TRAINING, LEGACY, PAGE_19, PAGE_20, PROGRAM_PATH, LEGACY_NAME, PLAN, TASK = (
        _REVIEWED[k] for k in ('PROGRAM', 'TRAINING', 'LEGACY', 'PAGE_19', 'PAGE_20', 'PROGRAM_PATH', 'LEGACY_NAME', 'PLAN', 'TASK')
    )

NO_OVERRIDE = {'PIPELINE_ERROR','REVIEW_CONFLICT','SOURCE_VERSION_UNCONFIRMED','TABLE_SCHEMA_UNVERIFIED'}


def compact(text):
    return re.sub(r'\s+','',text)


def request(question):
    q=unicodedata.normalize('NFKC',question)
    names=named_titles(q)
    if names is None or len(names)>1:
        return None
    for name in names:
        q=q.replace('《'+name+'》','',1)
    q=re.sub(r'^(?:请问|请|根据|按|依据|在|中|里|内|规定|按规定|按手册|局手册|局项目设计管理手册|[,，：:、])+','',compact(q))
    q=q.strip('。？?')
    match=re.fullmatch(r'[“"]?造价复核[”"]?的?(主完成人|配合完成人)(?:是)?谁',q)
    if names and match:
        return '造价复核',[match[1]],None,names[0]
    # A covered request may contain only the topic, one level, and a list of actor questions.
    start=re.match(r'^(一级|二级|三级|各级)?(设计进度计划|设计任务书)',q)
    if not start:
        return None
    level,topic=start.groups()
    if level and topic!='设计进度计划':
        return None
    rest=q[start.end():]
    matches=CLAUSE.findall(rest)
    if matches and CONNECTORS.fullmatch(CLAUSE.sub('',rest)):
        actions=matches
    else:
        end=TRAILING.fullmatch(rest.lstrip('的'))
        if not end:
            return None
        actions=re.findall(ACTION,end[1])
    actions=list(dict.fromkeys('编制' if a=='负责编制' else a for a in actions))
    return (topic,actions,level if level in LEVELS else None,names[0] if names else None)




def proof_card(card, page, quotes, topic):
    eid={19:PAGE_19,20:PAGE_20}.get(page,card['evidence_id'])
    loc=f'Page {page}'
    return {**card,'evidence_id':eid,'location':{'section':loc,'page':page},
            'display_location':loc,'heading_path':topic,
            'excerpt':'\n'.join(quotes),'answer_usage':'PRIMARY','model_context_eligible':False}


def pdf_answer(path, card, spec):
    if _REVIEWED is None:
        return None
    import pymupdf
    topic,actions,level,_=spec
    progress=topic=='设计进度计划'
    try:
        with pymupdf.open(path) as pdf:
            if progress:
                a,b=(compact(pdf[i].get_text()) for i in (18,19))
                if '11.1.1设计进度计划编制' not in a or '11.1.2设计进度计划评审与交底' not in b:
                    return None
                pages={19:a.split('11.1.1设计进度计划编制',1)[1],
                       20:b.split('11.1.3',1)[0]}
            else:
                page=compact(pdf[21].get_text())
                if '流程三：设计任务书管理' not in page:
                    return None
                pages={22:page.split('流程三：设计任务书管理',1)[1].split('流程四',1)[0]}
    except (OSError,ValueError,RuntimeError,IndexError):
        return None
    matched=[]
    third_organizer_gap=False
    for p,quote,scope,fields in (PLAN if progress else TASK):
        if (level is None or level==scope) and fields.intersection(actions) and pages.get(p,'').count(quote)==1:
            matched.append((p,quote,fields))
        elif progress and level is None and scope=='三级' and '组织编制' in actions and pages[p].count(quote)==1:
            matched.append((p,quote,set()))
            third_organizer_gap=True
    if not matched:
        return None
    missing=[a for a in actions if not any(a in fields for _,_,fields in matched)]
    if third_organizer_gap:
        missing.append('三级计划单独的组织')
    source_title = Path(str(path).replace(chr(92), '/')).stem.strip('《》')
    intro = '按《' + source_title + '》§11.1摘录：' if progress else '按所引培训材料摘录：'
    if not progress and '评审' in missing and pages[22].count(TASK[0][1])==1:
        matched.append((22,TASK[0][1],set()))
    return matched,missing,intro


def table_answer(card,field):
    rows=[[v.strip() for v in line.split('|')] for line in card['excerpt'].splitlines() if '|' in line]
    headers=[i for i,r in enumerate(rows) if r==['序号','管理动作','主完成人','配合完成人','完成时限']]
    if len(headers)!=1:
        return None
    hits=[r for r in rows[headers[0]+1:] if len(r)==5 and r[0].isdigit() and r[1]=='造价复核']
    if len(hits)!=1 or not hits[0][2] or not hits[0][3]:
        return None
    value=hits[0][2 if field=='主完成人' else 3]
    return f'造价复核的{field}为{value}。'


def recover(question,result):
    if _REVIEWED is None:
        return None
    from app.retrieval.unified_candidate import file_sha
    if result.get('answer_status') in NO_OVERRIDE:
        return None
    spec=request(question)
    if not spec:
        return None
    topic,actions,_,name=spec
    if name and topic=='设计进度计划' and file_key(name)==file_key(LEGACY_NAME):
        message='所指定的“十大关键动作”手册未建立本题所问设计进度计划编审职责的同范围证据，请核对适用手册。'
        return {**result,'answer_status':'SCOPE_CLARIFICATION_REQUIRED','status_label':'需要明确依据',
                'generation_mode':'NO_GENERATION','answer':message,'citations':[],'claims':[],
                'model_context_only':False,
                'evidence_scope_audit':{'decision':'REVIEWED_RESPONSIBILITY_SOURCE_SCOPE_MISMATCH'}}
    scope=result.get('debug',{}).get('source_scope',{})
    if name and scope.get('status') not in {None,'NAMED_SOURCE_VERSION_MATCHED'}:
        return None
    wanted={'设计进度计划':PROGRAM,'设计任务书':TRAINING,'造价复核':LEGACY}[topic]
    cards=[]
    for card in result.get('citations',[]):
        path=Path(card.get('source_path',''))
        if card.get('source_version')!=wanted or (name and file_key(path.name)!=file_key(name)):
            continue
        if topic=='设计进度计划' and path_key(path)!=path_key(PROGRAM_PATH):
            continue
        if any(v=='MISMATCH' for v in card.get('scope',{}).values()):
            continue
        try:
            if file_sha(path)!=wanted:
                continue
        except OSError:
            continue
        if topic=='造价复核':
            message=table_answer(card,actions[0])
            if not message:
                continue
            cards=[{**card,'citation_id':'S1','answer_usage':'PRIMARY','model_context_eligible':False}]
            answer=message+' [S1]'
            missing=[]
        else:
            if topic=='设计任务书' and not name:
                # A later normal request may prefer a formal document; recover from this lesson only when selected.
                continue
            found=pdf_answer(path,card,spec)
            if found is None:
                continue
            matches,missing,intro=found
            pages={}
            for p,quote,_ in matches:
                pages.setdefault(p,[]).append(quote)
            answer=[intro]
            for p,quotes in pages.items():
                cid='S'+str(len(cards)+1)
                cards.append({**proof_card(card,p,quotes,topic),'citation_id':cid})
                answer.extend('- '+q+' ['+cid+']' for q in quotes)
            answer='\n'.join(answer)
            if missing:
                answer+='\n\n本次引用尚未核实：'+'、'.join(a+'人员' for a in missing)+'。'
        try:
            if file_sha(path)!=wanted:
                continue
        except OSError:
            continue
        return {**result,'answer_status':'SOURCE_EXTRACT','status_label':'部分职责有原文依据' if missing else '原文职责 · 待复核',
                'answer':answer,'citations':cards,'claims':[],'model_context_only':False,
                'answer_completeness':'PARTIAL' if missing else 'SOURCE_BOUND',
                'coverage_gaps':missing,'generation_mode':'SOURCE_BOUND_SPAN_NO_MODEL',
                'responsibility_audit':{'requested_actions':actions,'missing_actions':missing,'source_version':wanted}}
    return None
