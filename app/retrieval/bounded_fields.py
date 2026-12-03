"""Extract a single literal field from a version-bound native key/value form."""
import hashlib,re
from pathlib import Path
from docx import Document
from app.retrieval.query_planner_v1 import plan_query
from app.retrieval.named_source_scope import named_titles
from app.retrieval.named_source_scope import file_key, path_key

def other_field(task,card,question):
    path=Path(card['source_path']);value=None;proof={};normalize=lambda x:re.sub(r'\s+','',str(x))
    if path.suffix.lower()=='.xlsx':
        request=re.fullmatch(r'对?[“"]([^”"]+)[”"]的?(.+?)(?:原文)?是什么',task)
        native=card.get('location',{}).get('native_xlsx_row',{})
        if not request or not native or native.get('sheet_role')=='LOOKUP_OPTIONS_NOT_PROJECT_FACTS':return None
        if not any(normalize(c.get('value'))==normalize(request[1]) for c in native['cells']):return None
        choices=[f for f in native.get('header_bindings',[]) if request[2].removesuffix('原文').endswith(normalize(f['labels'][-1]))]
        if len(choices)!=1:return None
        selected=choices[0]
        from openpyxl import load_workbook
        try:
            workbook=load_workbook(path,read_only=True,data_only=True,keep_links=False)
            try:
                sheet=workbook[native['sheet_name']]
                from openpyxl.utils.cell import coordinate_from_string
                column,row_number=coordinate_from_string(selected['coordinate'])
                if row_number!=native['row']:return None
                if any(coordinate_from_string(origin)[0]!=column for origin in selected['header_origins']):return None
                occurrences=0
                for tab in workbook:
                    if tab.max_row*tab.max_column>100000:return None
                    occurrences+=sum(normalize(cell.value)==normalize(request[1]) for cells in tab.iter_rows() for cell in cells if cell.value is not None)
                if occurrences!=1:return None
                for origin,label in zip(selected['header_origins'],selected['labels'],strict=True):
                    if normalize(sheet[origin].value)!=normalize(label):return None
                if not any(normalize(sheet[c['coordinate']].value)==normalize(request[1]) for c in native['cells']):return None
                value=sheet[selected['coordinate']].value
            finally:workbook.close()
        except (OSError,ValueError,TypeError,KeyError):return None
        if not isinstance(value,str) or not value.strip() or len(value)>300:return None
        proof={'field':request[1]+' · '+' > '.join(selected['labels']),'value':value,'cell':selected['coordinate'],'sheet':native['sheet_name']}
    elif path.suffix.lower()=='.pptx':
        request=re.fullmatch(r'(.{2,30}(?:工期|期限))(?:是|为)?(?:多少|几)(天|个月|月|年|日历天|工作日)',task)
        slide=card.get('location',{}).get('slide')
        if not request or not isinstance(slide,int):return None
        from pptx import Presentation
        deck=Presentation(path);texts=[]
        for shape in deck.slides[slide-1].shapes:
            if getattr(shape,'has_text_frame',False):texts.append(shape.text)
            if getattr(shape,'has_table',False):texts.extend(c.text for row in shape.table.rows for c in row.cells)
        matches=[]
        for text in texts:
            if re.search(r'不确定|未明确|待定|例如|示例|不代表',text):continue
            for match in re.finditer(r'(?<![\u4e00-\u9fff])'+re.escape(request[1])+r'\s*[：:为是]*\s*((?:约|暂定|不超过|不少于)?\s*\d+(?:\.\d+)?\s*(?:日历天|工作日|个月|天|月|年)(?:[（(][^）)\n]{1,100}[）)])?)',text):
                if request[2] in {'日历天','工作日','个月','月','年'} and request[2] not in match[1]:continue
                suffix=re.split(r'[。；;\n]',text[match.end():],1)[0]
                if re.search(r'起算|不含|不计|除外|顺延|扣除|另行|可调|经.{0,12}批准',suffix):continue
                matches.append(match[1])
        if len(set(matches))!=1:return None
        proof={'field':request[1],'value':matches[0],'slide':slide}
    elif path.suffix.lower()=='.pdf':
        request=re.fullmatch(r'(.{2,20}?)(?:的)?(?:观众)?(?:座位数|座席数|容量)(?:是|为)?多少(?:座)?',task)
        page=card.get('location',{}).get('page')
        if not request or not isinstance(page,int):return None
        import pymupdf
        matches=[]
        with pymupdf.open(path) as document:
            blocks=document[page-1].get_text('blocks');joined=[]
            for left,right in zip(blocks,blocks[1:]):
                height=left[3]-left[1];gap=right[1]-left[3]
                if re.search(r'\d\s*$',left[4]) and right[4].lstrip().startswith('座') and abs(left[0]-right[0])<=2 and 0<=gap<=height*.6 and .8<=(right[3]-right[1])/height<=1.2:
                    joined.append((*left[:4],left[4]+right[4]))
            for block in [*blocks,*joined]:
                text=normalize(block[4])
                if re.search(r'例如|示例|不代表|不少于|不超过|至|到',text):continue
                matches.extend(m[1] for m in re.finditer(r'(\d+(?:\.\d+)?)座'+re.escape(request[1]),text))
        if len(set(matches))!=1:return None
        proof={'field':request[1]+'座位数','value':matches[0]+'座','page':page}
    if not proof:return None
    proof.update(question_sha256=hashlib.sha256(question.encode()).hexdigest(),source_path=str(path),source_version=card['source_version'])
    return proof

def extract(question,result):
    debug=result.get('debug',{});scope=debug.get('source_scope') or {}
    if debug.get('bundle_status') in {'LINEAGE_BLOCKED','CONFLICTING_EVIDENCE'}:return None
    if result.get('answer_status')=='EVIDENCE_INSUFFICIENT':
        # A topic-match miss may still contain a directly verifiable native field.
        if (debug.get('bundle_status')!='SOURCE_SCOPE_MISSING'
                or (debug.get('scope_resolution') or {}).get('status')!='EXPLICIT_FILE_SELECTOR'
                or scope.get('status')!='NAMED_SOURCE_VERSION_MATCHED' or not scope.get('allowed_paths')):return None
    elif result.get('answer_status') not in {None,'SOURCES_ONLY','RELATED_EVIDENCE_ONLY','SOURCE_EXTRACT'}:return None
    allowed={path_key(p) for p in (scope.get('allowed_paths') or [])}
    plan=plan_query(question)
    if plan.answer_shape in {'BOOLEAN','REASONING','COMPARISON'}:return None
    if not plan.explicit_sources and not plan.scope_constraints.get('project'):return None
    task=question
    for title in named_titles(question) or []:task=task.replace('《'+title+'》','')
    task=re.sub(r'^(?:根据|依据|按照|按|请问|请)?\s*中?[，,：:\s]*','',task).strip('？?。 ')
    found={}
    for card in result.get('citations',[]):
        path=Path(card.get('source_path',''))
        if allowed and path_key(path) not in allowed:continue
        if path.suffix.lower() not in {'.docx','.xlsx','.pptx','.pdf'}:continue
        selectors=named_titles(question) or []
        if len(selectors)>1:return None
        if selectors and not any(file_key(title) in {file_key(path.name),file_key(str(path))} for title in selectors):continue
        from app.retrieval.answerability import candidate_support
        if candidate_support(plan,card).get('status')=='SCOPE_MISMATCH':continue
        try:
            if hashlib.sha256(path.read_bytes()).hexdigest()!=card['source_version']:continue
            doc=Document(path) if path.suffix.lower()=='.docx' else None
        except (OSError,ValueError,KeyError):continue
        if doc is None:
            proof=other_field(task,card,question)
            if proof:found[(str(path.resolve()),card['source_version'],proof['field'],proof['value'])]=(card,proof)
            continue
        for number,table in enumerate(doc.tables,1):
            if number!=card.get('location',{}).get('table'):continue
            if not table.rows:continue
            headers=[re.sub(r'\s+','',c.text) for c in table.rows[0].cells]
            if headers not in [['序号','名称','内容'],['名称','内容'],['字段','内容']]:continue
            key_col=len(headers)-2;value_col=len(headers)-1
            for ordinal,row in enumerate(table.rows[1:],2):
                key=row.cells[key_col].text.strip();value=row.cells[value_col].text.strip()
                if not key or not value or len(value)>300:continue
                if value in {'/','—','待定','未明确','暂无','不详','待补充'}:continue
                if re.sub(r'\s+','',value) not in re.sub(r'\s+','',card.get('excerpt','')):continue
                pattern=re.escape(key)+r'(?:的)?(?:是|为)?(?:什么|哪家(?:公司|单位)?|哪个(?:公司|单位)?|多少(?:个月|月|天|年|日历天|工作日)?|几(?:天|个月|年))'
                if not re.fullmatch(pattern,task):continue
                requested=re.search(r'(?:多少|几)(个月|月|年|日历天|工作日|天)$',task)
                if requested and requested[1] not in value:continue
                other_values=[]
                for other in doc.tables:
                    h=[re.sub(r'\s+','',c.text) for c in other.rows[0].cells] if other.rows else []
                    if h==headers:other_values.extend(r.cells[value_col].text.strip() for r in other.rows[1:] if r.cells[key_col].text.strip()==key)
                if set(other_values)!={value}:continue
                proof={'question_sha256':hashlib.sha256(question.encode()).hexdigest(),'source_path':str(path),'source_version':card['source_version'],
                    'table':number,'row':ordinal,'key_column':key_col+1,'value_column':value_col+1,'field':key,'value':value}
                found[(str(path.resolve()),card['source_version'],key,value)]=(card,proof)
    if len(found)!=1:return None
    card,proof=next(iter(found.values()));answer=proof['field']+'：'+proof['value']+'\n['+card['citation_id']+']'
    citation={**card,'answer_usage':'PRIMARY','excerpt':proof['field']+'：'+proof['value'],
        'location':{**card.get('location',{}),**{k:proof[k] for k in ['table','row','value_column','cell','sheet','slide','page'] if k in proof}},
        'display_location':(f"原生Word表{proof['table']} 第{proof['row']}行" if 'table' in proof else str(card.get('display_location') or card.get('location')))+' · '+proof['field']}
    result={k:v for k,v in result.items() if k not in {'model_context_only','model_context_review','coverage_gaps'}}
    return {**result,'answer_status':'SOURCE_EXTRACT','status_label':'原文明确字段 · 待业务复核','answer':answer,'citations':[citation],
        'generation_mode':'SOURCE_BOUND_NATIVE_KV_NO_MODEL','native_key_value_proof':proof,'claims':[],
        'notice':'按原件中的字段、对象和定位对应摘录；保留字段值与限定条件，未推算、未运行公网模型。'}

def verify(question,result):
    if result.get('generation_mode')!='SOURCE_BOUND_NATIVE_KV_NO_MODEL':return False
    checked=extract(question,result)
    return bool(checked and checked['answer']==result.get('answer') and checked['native_key_value_proof']==result.get('native_key_value_proof'))
