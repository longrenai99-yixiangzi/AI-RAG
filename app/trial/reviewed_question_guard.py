"""Protect approved knowledge reuse when a query names a source or asks a different task."""
from pathlib import Path
import re
import unicodedata

from app.retrieval.named_source_scope import named_titles,path_key,resolve_named_scope


QUERY_CUES=re.compile(r'多少|几(?:个?人|个?项目|个|项|条|家|次|回|名|成|笔|份|万|亿)|数量|数值|金额|合计|总数|项数|条数|家数|人数|次数|程度|水平|占比|比例')
OTHER_TASK=re.compile(r'作用|流程|意义|依据与|为什么|为何|怎么算|怎么统计|如何统计|怎么计算|如何计算|哪几个方面|哪些方面|有哪些(?:类型|类别)|什么(?:类型|类别)|台账|各项目|哪些项目|跨项目|按项目统计')
UNIT=r'个百分点|亿元|万元|个月|个人|百分比|公里|毫米|个|人|名|项|条|家|次|回|成|笔|份|元|亿|万|月|年|天|米|钱|%'
REQUEST_UNIT=re.compile(r'(?:多少|几)\s*('+UNIT+r')')
VALUE_UNIT=re.compile(r'\d(?:[\d,.]*\d)?\s*('+UNIT+r')')
UNIT_KIND={'亿':'MONEY','亿元':'MONEY','万元':'MONEY','万':'MONEY','元':'MONEY','钱':'MONEY',
           '个月':'月','个人':'人','名':'人','回':'次','成':'RATE','%':'RATE','个百分点':'RATE','百分比':'RATE'}
PROJECT_CATEGORY=re.compile(r'(?:[一二三四五六七八九十\d]+类)?(?:示范|新开|已启动|综合营销)项目')


def exact_variant_key(question):
    return re.sub(r'\s+','',unicodedata.normalize('NFKC',question)).rstrip('?!。')


def task_text(question,titles):
    text=question
    for title in titles:
        text=text.replace('《'+title+'》','',1)
    return re.sub(r'^[\s中内里，,:：]+','',text).strip()


def fuzzy_metric_request(task):
    if not QUERY_CUES.search(task) or OTHER_TASK.search(task):
        return False
    if '项目' in task:
        from app.retrieval.query_planner_v1 import plan_query
        plan=plan_query(task)
        if any(not PROJECT_CATEGORY.fullmatch(name) for name in plan.project) or re.search(r'项目(?:中|内|的)|(?:各|哪些)项目',task):
            return False
    return True


def unit_matches(task,row):
    asked={UNIT_KIND.get(u,u) for u in REQUEST_UNIT.findall(unicodedata.normalize('NFKC',task))}
    if not asked:
        return True
    # The approved answer is the unit authority. Compounded answers may hold several units.
    answer=row.get('content') or row.get('answer') or ''
    available={UNIT_KIND.get(u,u) for u in VALUE_UNIT.findall(unicodedata.normalize('NFKC',answer))}
    return asked<=available


def source_scope(question,state,documents):
    catalog=dict(documents or {})
    for key,job in state.get('jobs',{}).items():
        if job.get('status')=='ACTIVE' and job.get('input_path') and job.get('sha256'):
            catalog['REVIEW_JOB:'+key]={'file_name':job['file_name'],'source_path':job['input_path'],
                                      'source_version':job['sha256']}
    for key,source in state['sources'].items():
        f=source.get('external_path') or source.get('source_path')
        v=source.get('external_hash') or source.get('current_hash')
        if source.get('status')=='REGISTERED' and f and v:
            catalog['REVIEW_SOURCE:'+key]={'file_name':Path(f).name,'source_path':f,'source_version':v}
    return resolve_named_scope(question,catalog)


def source_matches(scope,source):
    if scope is None:
        return True
    if scope.get('status')!='NAMED_SOURCE_VERSION_MATCHED' or len(scope.get('bindings',[]))!=1:
        return False
    b=scope['bindings'][0]
    path=source.get('external_path') or source.get('source_path')
    version=source.get('external_hash') or source.get('current_hash')
    return bool(path and version==b['source_version'] and path_key(path) in b['available_paths'])
