"""Complete classification groups proved by native Word vertical merges."""
import hashlib,json,re
from pathlib import Path
from docx import Document
from docx.table import _Cell
from app.domain import SourceBlock

def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
def compact(value):return re.sub(r'\s+','',value)
def document_project(document):
    for p in document.paragraphs[:20]:
        m=re.match(r'^([\u4e00-\u9fffA-Za-z0-9·（）()\-]{2,50}项目)',p.text.strip())
        if m:return m[1]
    return ''

def native_groups(table,number):
    grid=len(table._tbl.tblGrid.gridCol_lst);header=None;groups=[];current=None
    if grid<2:return []
    for position,row in enumerate(table.rows,1):
        cells=row._tr.tc_lst
        values=[_Cell(tc,table).text.strip() for tc in cells]
        if not any(values):continue
        if header is None:
            if values[0] in {'类别','分类','类型'}:
                header={'values':values,'spans':[tc.grid_span for tc in cells],'row':position}
            continue
        if len(cells)!=grid or any(tc.grid_span!=1 for tc in cells):return []
        merge=cells[0].vMerge
        if merge=='restart':
            if current:groups.append(current)
            if not values[0]:return []
            current={'category':values[0],'rows':[]}
        elif merge=='continue':
            if current is None or values[0] not in {'',current['category']}:return []
        else:return []
        if not values[1] or cells[1].vMerge=='continue':return []
        values[0]=current['category']
        current['rows'].append({'row':position,'values':values})
    if current:groups.append(current)
    if not header or not groups:return []
    result=[]
    for group in groups:
        names=[r['values'][1] for r in group['rows']]
        if len(names)!=len(set(names)) or not 1<=len(names)<=100:return []
        group.update(kind='EXPLICIT_NATIVE_CLASSIFICATION_GROUP',table=number,header=header,
                     table_xml_sha256=hashlib.sha256(table._tbl.xml.encode()).hexdigest(),complete=True)
        group['group_sha256']=digest(group)
        result.append(group)
    return result

def group_text(group):
    return '类别：'+group['category']+'\n原表表头：'+' | '.join(group['header']['values'])+'\n'+'\n'.join(' | '.join(row['values']) for row in group['rows'])

def group_blocks(table,number,path,document_id,heading,project):
    return [SourceBlock(document_id,str(path),path.name,group_text(g),heading,
             {'table':number,'row_start':g['rows'][0]['row'],'row_end':g['rows'][-1]['row'],'native_table_path':f'/body/tbl[{number}]',
              'native_docx_group':{**g,'document_project':project}}) for g in native_groups(table,number)]

def verified_group(record):
    meta=(record.get('location') or {}).get('native_docx_group') or record.get('native_docx_group')
    if not meta:return None
    path=Path(record['source_path']);raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=record['source_version']:raise ValueError('Native Word group source version changed')
    from io import BytesIO
    doc=Document(BytesIO(raw));number=meta['table']
    if not 1<=number<=len(doc.tables):raise ValueError('Native Word table missing')
    actual=next((g for g in native_groups(doc.tables[number-1],number) if g['group_sha256']==meta['group_sha256']),None)
    if actual is None or {**actual,'document_project':document_project(doc)}!=meta:raise ValueError('Native Word group differs from source')
    return meta

def selected_groups(question,records):
    from app.retrieval.named_source_scope import named_titles,file_key
    from app.retrieval.complete_lists import list_request
    from app.retrieval.query_planner_v1 import plan_query
    plan=plan_query(question)
    if not (plan.answer_shape=='ENUMERATION' or list_request(question) or re.search(r'哪几项|几项|多少项|有哪些|分别是|列出|清单',question)):return None
    titles=named_titles(question) or [];hits={}
    for r in records:
        g=(r.get('location') or {}).get('native_docx_group')
        if not g or not category_matches(plan,g['category'],question):continue
        if not subject_selected(question,r,g):continue
        key=(r['source_path'],r['source_version'],g['group_sha256'])
        hits[key]=r
    if not hits:return None
    if len(hits)!=1:return []
    r=next(iter(hits.values()));g=verified_group(r)
    return [{**r,'evidence_id':'native-word-group-'+g['group_sha256'],'text':group_text(g),'answer_usage':'PRIMARY'}]

def category_matches(plan,category,question):
    category=compact(category);question=compact(question)
    if plan.source_purpose=='DESIGN_PLANNING':category=category.replace('设计','');question=question.replace('设计','')
    return category in question

def subject_selected(question,record,group):
    from app.retrieval.named_source_scope import named_titles,file_key
    titles=named_titles(question) or []
    if titles:return any(file_key(t)==file_key(record['file_name']) for t in titles)
    return bool(group['document_project'] and compact(group['document_project']) in compact(question))

def render_native_group(question,cards):
    from app.retrieval.complete_lists import list_request
    from app.retrieval.query_planner_v1 import plan_query
    plan=plan_query(question)
    if not (plan.answer_shape=='ENUMERATION' or list_request(question) or re.search(r'哪几项|几项|多少项|有哪些|分别是|列出|清单',question)):return None
    matched=[]
    for c in cards:
        if c.get('answer_usage')!='PRIMARY' or not (c.get('location') or {}).get('native_docx_group'):continue
        g=(c['location'])['native_docx_group']
        if category_matches(plan,g['category'],question):matched.append((c,verified_group(c)))
    if len(matched)!=1:return None
    c,g=matched[0]
    c={**c,'excerpt':group_text(g),'display_location':c.get('display_location','')+f' > 表{g["table"]} > {g["category"]} > 原表第{g["rows"][0]["row"]}—{g["rows"][-1]["row"]}行'}
    from app.retrieval.complete_lists import list_request
    request=list_request(question)
    count_mismatch=bool(request and request.get('expected_count') is not None and request['expected_count']!=len(g['rows']))
    headers=[value for value,span in zip(g['header']['values'],g['header']['spans'],strict=True) for _ in range(span)]
    requests=[(name,pattern) for name,pattern in [('责任人',r'责任|负责人|谁'),('完成时限',r'时限|何时|完成时间')] if re.search(pattern,question)]
    columns={name:next((i for i,h in enumerate(headers) if name in h or name=='完成时限' and re.search(r'时限|完成时间',h)),None) for name,_ in requests}
    missing=[name for name,index in columns.items() if index is None]
    unsafe=count_mismatch or bool(missing) or not subject_selected(question,c,g) or bool(re.search(r'比较|对比|最新|现行|今年|去年|是否|为何|为什么|如何|怎么|不包括|排除|不是|不含|20\d{2}年',question))
    if unsafe:
        return {'answer_status':'SCOPE_CLARIFICATION_REQUIRED','status_label':'原表已接入 · 所问范围尚未核定',
          'answer':f'问句预设数量与原表该类别的{len(g["rows"])}项不符，本次不按预设数量补凑。' if count_mismatch else '原表尚未明确所问字段：'+'；'.join(missing) if missing else '已取得该类别的同版原表清单，但尚未核定问句中的时间、比较、否定或推理要求；本次不把清单直接当成这些要求的答案。',
          'citations':[{**r,'answer_usage':'BACKGROUND'} for r in cards],'generation_mode':'NO_GENERATION',
          'evidence_scope_audit':{'decision':'NATIVE_WORD_GROUP_DETAILS_NOT_VERIFIED','question_sha256':hashlib.sha256(question.encode()).hexdigest()}}
    lines=[f'根据《{c.get("display_file_name") or c["file_name"]}》，原表“{g["category"]}”类别下有{len(g["rows"])}项：']
    for number,row in enumerate(g['rows'],1):
        detail=row['values'][2] if len(row['values'])>2 else ''
        if not re.search(r'措施|责任|时限|谁|何时',question):detail=detail.split('应对措施：',1)[0].split('应对措施:',1)[0].strip()
        details=[detail,*[name+'：'+row['values'][index] for name,index in columns.items()]]
        lines.append(f'{number}. {row["values"][1]}'+('：'+'；'.join(v for v in details if v) if any(details) else ''))
    return {'answer_status':'SOURCE_EXTRACT','status_label':'原表类别清单 · 数量和原文已核对，待业务确认',
      'answer':'\n'.join(lines)+f' [{c["citation_id"]}]','citations':[c],'generation_mode':'NATIVE_DOCX_GROUP_NO_MODEL',
      'native_docx_group_audit':{'category':g['category'],'items':len(g['rows']),'table':g['table'],'rows':[r['row'] for r in g['rows']],
                               'source_version':c['source_version'],'method':'EXPLICIT_NATIVE_VERTICAL_MERGE_AND_ALL_MEMBER_ROWS'},
      'notice':'数量按原表该类别的全部原生行核对，未混入其他类别。完整内容、责任人及完成时限可展开引用查看；未自动确认整份资料的业务正确性。'}
