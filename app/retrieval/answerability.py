"""Evidence relevance is a prerequisite, never proof of an answer."""
import hashlib,json,re,unicodedata,jieba
from pathlib import Path
from app.bm25 import tokenize
from .query_planner_v1 import QueryPlan,plan_query

def normalized(text):
    value=re.sub(r'\s+','',unicodedata.normalize('NFKC',text)).replace('管控','管理').replace('设计供方','设计方')
    return ''.join(token for token in jieba.lcut(value) if token!='的')

def candidate_support(plan,candidate,*,native_allowed=True):
    text=candidate.get('text',candidate.get('excerpt',''))
    heading=candidate.get('heading_path') or candidate.get('display_location') or ''
    body=normalized(text);title=normalized(heading)
    topic=normalized(plan.requested_topic)
    for project in plan.scope_constraints.get('project',[]):topic=topic.replace(normalized(project),'')
    topic=topic.strip('，,。；;：:')
    if not body:return {'status':'NO_BODY','reason':'EMPTY_BODY'}
    # v8 F-B2：问句在比分册口径，且本块带【适用范围】整段——原文直接对应比较前提。
    from .v8_repairs import volume_compare
    volume=volume_compare(plan.original_question,candidate)
    if volume:return {'status':'SCOPE_STATEMENT_CANDIDATE','reason':'VOLUME_SCOPE_STATEMENT_PRESENT',**volume}
    # v8 F-B1：表格式正文按阶段／字段／表头／行主体判据放行，不再一律落到背景。
    from .v8_repairs import table_match
    table=table_match(plan.original_question,candidate)
    if table:return {'status':'TABLE_FIELD_CANDIDATE','reason':'TABLE_STRUCTURE_MATCHES_QUESTION',**table}
    if candidate.get('registration_page_flag') or candidate.get('answer_exclusion_reason'):return {'status':'RELATED_ONLY','reason':'BODY_NOT_ADMITTED'}
    row_meta=(candidate.get('location') or {}).get('native_xlsx_row',{})
    if row_meta and not row_meta.get('header_semantics_verified') and plan.answer_shape=='SCALAR':
        return {'status':'UNVERIFIED','reason':'SPREADSHEET_FIELD_RELATION_PENDING_REVIEW'}
    if any(v=='MISMATCH' for v in candidate.get('scope',{}).values()):return {'status':'SCOPE_MISMATCH','reason':'EXPLICIT_SCOPE_MISMATCH'}
    purpose=plan.source_purpose
    name=candidate.get('display_file_name') or candidate.get('file_name') or Path(candidate.get('source_path','')).name
    if re.search(r'题库|试题|考试题',name) and not re.search(r'题库|试题|考试|选择题|判断题|正确答案',plan.original_question):
        return {'status':'SCOPE_MISMATCH','reason':'EXAM_OPTIONS_ARE_NOT_BUSINESS_EVIDENCE'}
    projects=plan.scope_constraints.get('project',[])
    from .evidence_applicability import native_project,source_kind
    origin=source_kind({**candidate,'file_name':candidate.get('file_name') or Path(candidate.get('source_path','')).name})
    if origin['kind'] in {'PROJECT_DOCUMENT','PROJECT_CASE'} and not projects and not plan.explicit_sources and not re.search(r'案例|经验|复盘|借鉴',plan.original_question):
        return {'status':'SCOPE_MISMATCH','reason':'PROJECT_SOURCE_NEEDS_SELECTOR'}
    if projects:
        native=native_project(candidate)
        names=normalized(name+' '+heading)
        def matches(project):
            value=normalized(project);stem=re.sub(r'项目$','',value)
            return value in names or value in body or len(stem)>=4 and stem in names
        if native and normalized(native) not in {normalized(p) for p in projects}:
            return {'status':'SCOPE_MISMATCH','reason':'DIFFERENT_NATIVE_PROJECT'}
        if not any(matches(p) for p in projects):return {'status':'SCOPE_MISMATCH','reason':'REQUESTED_PROJECT_NOT_ESTABLISHED'}
    if purpose=='DESIGN_PLANNING':
        from .project_document_scope import planning_source_matches
        request={'project':plan.scope_constraints['project'][0]}
        if not planning_source_matches(request,candidate.get('file_name','')):return {'status':'SCOPE_MISMATCH','reason':'WRONG_DOCUMENT_PURPOSE'}
    if plan.answer_shape in {'COMPARISON','REASONING','BOOLEAN'}:return {'status':'UNVERIFIED','reason':'INFERENCE_NOT_PROVEN_BY_RANK'}
    # A complete, native structure is still checked by its specific field/condition renderer.
    native=any(candidate.get(k) for k in ('native_pdf_table','native_pdf_table_note','native_flow_node','native_flow_relation',
        'contract_clause_context','reviewed_contract_paragraph','reviewed_table_row','table_evidence','native_docx_group')) or (candidate.get('location') or {}).get('native_docx_group')
    if native and native_allowed:return {'status':'STRUCTURED_CANDIDATE','reason':'REQUIRES_NATIVE_FIELD_RENDERER'}
    if plan.answer_shape=='SCALAR' and '岗位' in plan.requested_fields and re.search(r'(?:配置|配备|负责人).{0,15}\d+人',body):
        return {'status':'FIELD_CANDIDATE','reason':'ROLE_COUNT_NEEDS_NATIVE_SCOPE_CHECK'}
    if not topic or topic in {'设计','管理','工作','项目','本项目','该项目','设计管理'}:return {'status':'UNVERIFIED','reason':'REQUEST_TOPIC_UNRESOLVED'}
    components=[v for v in re.split(r'以及|与|和|及|、',topic) if len(v)>=2]
    topic_in_body=topic in body or len(components)>1 and all(v in body for v in components)
    topic_in_title=topic in title
    native_heading=(candidate.get('location') or {}).get('native_heading',{})
    if native_heading.get('kind')=='NATIVE_PDF_BOOKMARK_RANGE' and not native_heading.get('paragraph_assignment_verified'):
        topic_in_title=False
    if plan.design_stages and candidate.get('scope',{}).get('design_stage')=='MATCH':topic_in_title=True
    if not topic_in_body and not topic_in_title:return {'status':'RELATED_ONLY','reason':'REQUESTED_TOPIC_NOT_ESTABLISHED','topic':topic}
    leaf=normalized(heading.split(' > ')[-1])
    asks_contents=bool(re.search(r'(?:哪些|什么|哪几项)(?:主要|工作)?内容|内容(?:是|有|包括)',plan.original_question))
    if asks_contents and topic not in leaf:
        statement=re.escape(topic)+r'(?:主要|应当|应该|需要|应|需)*(?:包括|包含|涵盖|明确|考虑|关注|约定|由|内容为|内容是|内容有|内容[：:]|[：:])'
        if not re.search(statement,body):return {'status':'RELATED_ONLY','reason':'SUBJECT_MENTION_IS_NOT_CONTENT_STATEMENT','topic':topic}
    narrow=[f for f in plan.requested_fields if f in {'目的','作用','职责','流程','时限','编制','审核','确认','分发'}]
    if narrow and topic not in leaf and not any(normalized(f) in leaf for f in narrow):
        relationship=re.escape(topic)+r'[^。；;\n]{0,24}(?:'+ '|'.join(re.escape(f) for f in narrow)+r')'
        if not re.search(relationship,body):
            return {'status':'RELATED_ONLY','reason':'ANCESTOR_TOPIC_IS_NOT_REQUESTED_FACET','topic':topic}
    if re.search(r'见下表|详见|参见|如下[：:]?$',body) and len(body)<100:return {'status':'RELATED_ONLY','reason':'POINTER_IS_NOT_CONTENT'}
    if re.search(r'仅提及|未提供|待补充|尚未明确|暂无|不详',body) and len(body)<150:return {'status':'RELATED_ONLY','reason':'MENTION_OR_GAP_ONLY'}
    fields=[]
    for field in plan.requested_fields:
        if field in {'风险','内容','措施','人数','数量'}:continue
        aliases={'作用':('作用','目的','用于','有利于','可以','能够'), '目的':('目的','作用','为了','旨在'),
                 '职责':('职责','负责','承担','牵头'),'流程':('流程','步骤','首先','第一步'),
                 '编制':('编制',),'审核':('审核','审查'),'确认':('确认',),'分发':('分发','发放','发送'),
                 '时限':('小时','日内','天内','工作日'),'完成时限':('小时','日内','天内','工作日')}.get(field,(field,))
        if not any(normalized(a) in body or normalized(a) in title for a in aliases):fields.append(field)
    if fields:return {'status':'PARTIAL','reason':'REQUESTED_FIELDS_NOT_COVERED','missing_fields':fields,'topic':topic}
    if plan.answer_shape=='SCALAR':
        return {'status':'FIELD_CANDIDATE' if re.search(r'\d',body) else 'RELATED_ONLY','reason':'NATIVE_FIELD_EXTRACTION_REQUIRED','topic':topic}
    predicate=bool(re.search(r'包括|包含|负责|承担|应|须|需|必须|不得|可以|用于|旨在|明确|记录|完成|划分|建立|管理|控制|关注|提供|组织|编制|梳理|审查|开展|落实|推动|制定|策划|交底|执行|是|为|有|：|:',body))
    if not predicate:return {'status':'RELATED_ONLY','reason':'TOPIC_WITHOUT_ANSWER_STATEMENT','topic':topic}
    return {'status':'BOUNDED_STATEMENT','reason':'EXPLICIT_TOPIC_AND_PREDICATE','topic':topic}

def named_projects_present(question,candidate):
    # The planner drops phrases holding "的" as project names, so "未接入的南方医院项目" sets no scope; keep the name after the last "的" as a hard check.
    from .query_planner_v1 import PROJECT_RE
    body=normalized(' '.join([candidate.get('file_name') or '',candidate.get('heading_path') or candidate.get('display_location') or '',candidate.get('text',candidate.get('excerpt',''))]))
    for match in PROJECT_RE.finditer(re.sub(r'《[^》]*》','',question)):
        stem=normalized(match[1].rsplit('的',1)[-1].removesuffix('项目'))
        if len(stem)>=2 and stem not in body:return False
    return True

def model_context_eligible(plan,candidate,check):
    """Lexical uncertainty may need model reading; known scope/field failures may not."""
    if check.get('reason') not in {'REQUESTED_TOPIC_NOT_ESTABLISHED','REQUEST_TOPIC_UNRESOLVED'}:return False
    if plan.requested_count is not None or plan.answer_shape in {'COMPARISON','REASONING','BOOLEAN'}:return False
    # Numeric questions: only a failed literal topic match may be read by the model, and the evidence must hold a number to quote.
    if plan.answer_shape=='SCALAR' and (check.get('reason')!='REQUESTED_TOPIC_NOT_ESTABLISHED' or not re.search(r'\d',candidate.get('text',candidate.get('excerpt',''))) or not named_projects_present(plan.original_question,candidate)):return False
    if plan.year or re.search(r'今年|去年|截至|全部|所有|完整|跨项目|跨专业',plan.original_question):return False
    if re.search(r'不包括|不属于|不应|不能|不解决|排除|不是|不含',plan.original_question):return False
    text=candidate.get('text',candidate.get('excerpt',''))
    from app.trial.concise_extract import clean
    if not 20<=len(clean(text))<=1600 or len(plan.requested_topic)<4:return False
    topic=normalized(plan.requested_topic);body=normalized((candidate.get('heading_path') or candidate.get('display_location') or '')+'\n'+text)
    generic={'设计管理','项目管理','工程项目','工作内容','设计工作','管理工作','公司管理'}
    return any(topic[i:i+4] in body and topic[i:i+4] not in generic for i in range(len(topic)-3))

def bounded_statement(question,candidate):
    """Quote complete short source units; do not cut sentences or inherited conditions."""
    plan=plan_query(question)
    from app.trial.concise_extract import clean
    text=clean(candidate.get('text',candidate.get('excerpt','')))
    if candidate_support(plan,candidate)['status'] not in {'BOUNDED_STATEMENT','PARTIAL','TABLE_FIELD_CANDIDATE','SCOPE_STATEMENT_CANDIDATE'}:return None
    if len(text)<=600:return text
    paragraphs=[v.strip() for v in text.splitlines() if v.strip()]
    chosen=[v for v in paragraphs if candidate_support(plan,{**candidate,'text':v,'heading_path':''})['status']=='BOUNDED_STATEMENT']
    from app.trial.concise_extract import PROTECTED
    heading=candidate.get('heading_path') or candidate.get('display_location') or ''
    known_headings={normalized(v) for v in heading.split(' > ')}
    omitted=[v for v in paragraphs if v not in chosen and normalized(v) not in known_headings]
    if not chosen or any(PROTECTED.search(v) for v in omitted):return None
    value='\n'.join(chosen)
    return value if len(value)<=600 else None

def enforce_answerability(question,result,*,final=False):
    """Called before extraction and before any model dispatch; preserve specific rejections."""
    # v8：v8_repairs 的答复已按原文结构成立并自带适用范围结论，不再被通用语义判定压成“相关原文”。
    if result.get('v8_verified'):return result
    stored=result.get('query_plan',{})
    plan=QueryPlan(**stored) if stored.get('contract_version')=='QUERY_CONTRACT_V2' and stored.get('original_question')==question else plan_query(question)
    output={**result,'query_plan':plan.to_dict()}
    terminal={'PIPELINE_ERROR','REVIEW_CONFLICT','SCOPE_CLARIFICATION_REQUIRED','SOURCE_VERSION_UNCONFIRMED','TABLE_SCHEMA_UNVERIFIED',
        'LIST_COVERAGE_REQUIRED','FIELD_EXTRACTION_REQUIRED','EVIDENCE_INSUFFICIENT','MODEL_EVIDENCE_GAP','MODEL_OUTPUT_REJECTED'}
    if result.get('answer_status') in terminal:return output
    cards=[dict(c) for c in result.get('citations',[])]
    contexts=[c for c in cards if c.get('answer_usage')=='MODEL_CONTEXT' and c.get('model_context_eligible')]
    if contexts and not any(c.get('answer_usage')=='PRIMARY' for c in cards):
        output.update(answer_status='SOURCES_ONLY',generation_mode='NO_GENERATION',answer_completeness='UNANSWERED',
            answer='已定位同版相关原文，本地尚未确认如何直接回答本题；不把相关段落当作答案。模型仅在已批准资料和额度内尝试判断并组织答复。',
            citations=contexts[:1],model_context_only=True,answerability_audit={'status':'MODEL_REVIEW_REQUIRED',
            'question_sha256':hashlib.sha256(question.encode()).hexdigest(),'semantic_business_approval':False})
        return output
    from .bounded_fields import verify as verify_native_field
    if result.get('generation_mode')=='SOURCE_BOUND_NATIVE_KV_NO_MODEL' and not verify_native_field(question,result):
        return {**output,'answer_status':'SOURCE_VERSION_UNCONFIRMED','generation_mode':'NO_GENERATION','answer':'原件版本、字段值或定位已变化，未沿用旧答复。','claims':[],'citations':[{**c,'answer_usage':'BACKGROUND'} for c in cards]}
    native_summary=result.get('summary_audit',[])
    trusted=verify_native_field(question,result) or result.get('model_context_review')=='MODEL_SELECTED_CLAIMS_QUOTE_CHECKED' or bool(native_summary and all(v.get('method') in {'NATIVE_ROLE_COUNT_CLAUSE','NATIVE_SINGLE_ROW_FIELDS'} for v in native_summary)) or result.get('generation_mode') in {'HUMAN_REVIEWED_EXACT_QUESTION','VERIFIED_SCALAR_NO_MODEL','VERIFIED_TABLE_SCHEMA_NO_MODEL',
        'LOCAL_PROJECT_AREA_FIELD_NO_MODEL','LOCAL_PROJECT_MONEY_FIELD_NO_MODEL','VERIFIED_COMPLETE_LIST_NO_MODEL','REVIEWED_TABLE_FIELDS_NO_MODEL',
        'NATIVE_FLOW_RELATION_NO_MODEL','SOURCE_BOUND_SPAN_NO_MODEL','REVIEWED_NATIVE_CLAUSE_NO_MODEL','NATIVE_DOCX_GROUP_NO_MODEL'}
    checks=[]
    for c in cards:
        if c.get('answer_usage') not in {'PRIMARY','UNCLASSIFIED',None}:continue
        check=candidate_support(plan,c,native_allowed=not final or trusted)
        # A lead-in ending on "如下" holds no content unless the rows it introduces came with it.
        if not trusted and re.search(r'如下[：:]?\s*$',c.get('text',c.get('excerpt',''))) and not any(x.get('table_evidence') or x.get('table_association') for x in cards):
            check={'status':'RELATED_ONLY','reason':'LEAD_IN_WITHOUT_CONTENT'}
        checks.append({'evidence_id':c.get('evidence_id'),**check})
        human_missing_selector=result.get('generation_mode')=='HUMAN_REVIEWED_EXACT_QUESTION' and check.get('reason')=='PROJECT_SOURCE_NEEDS_SELECTOR'
        scope_block=check['status']=='SCOPE_MISMATCH' and not human_missing_selector
        # v8 F-B1／F-B2：表结构与分册适用范围是原文结构事实，和 STRUCTURED_CANDIDATE 同级放行。
        answerable={'BOUNDED_STATEMENT','STRUCTURED_CANDIDATE','FIELD_CANDIDATE','TABLE_FIELD_CANDIDATE','SCOPE_STATEMENT_CANDIDATE'}
        if scope_block or not trusted and check['status'] not in answerable:c['answer_usage']='BACKGROUND'
    partial=[(c,k) for c,k in zip([v for v in result.get('citations',[]) if v.get('answer_usage') in {'PRIMARY','UNCLASSIFIED',None}],checks,strict=True)
             if k['status']=='PARTIAL' and k.get('reason')=='REQUESTED_FIELDS_NOT_COVERED']
    missing=set(plan.requested_fields)
    if partial:
        identities={(c.get('source_path'),c.get('source_version')) for c,_ in partial}
        if len(identities)==1:
            supported=[k for k in checks if k['status'] in {'BOUNDED_STATEMENT','STRUCTURED_CANDIDATE','FIELD_CANDIDATE','PARTIAL','TABLE_FIELD_CANDIDATE','SCOPE_STATEMENT_CANDIDATE'}]
            covered=set().union(*(set(plan.requested_fields)-set(k.get('missing_fields',[])) for k in supported))
            missing-=covered
            if covered:
                ids={c.get('evidence_id') for c,_ in partial}
                for c in cards:
                    if c.get('evidence_id') in ids:c['answer_usage']='PRIMARY'
    primary=[c for c in cards if c.get('answer_usage') in {'PRIMARY','UNCLASSIFIED',None}]
    fallback=final and result.get('generation_mode')=='VERBATIM_SOURCE_EXTRACT'
    if not primary or fallback:
        for c in cards:c['answer_usage']='BACKGROUND'
        output.update(answer_status='RELATED_EVIDENCE_ONLY',status_label='已找到相关资料 · 尚未核实可答证据',
            answer='已找到相关原文，但尚未核实它能直接回答本题。请展开引用查看线索；本次不把整段相关内容当作答案，也不据此判断整库没有答案。',
            generation_mode='NO_GENERATION',claims=[],answer_completeness='UNANSWERED')
        if not primary and any(k['status']=='SCOPE_MISMATCH' for k in checks):
            reason=next(k.get('reason') for k in checks if k['status']=='SCOPE_MISMATCH')
            output.update(answer_status='SCOPE_CLARIFICATION_REQUIRED',status_label='原文范围尚未匹配本题',
                answer='当前候选是项目文件或项目经验，请先明确项目及资料范围；未将项目做法当作通用要求。' if reason=='PROJECT_SOURCE_NEEDS_SELECTOR' else '所问项目、分期或资料用途与当前原文尚未匹配，未跨范围借用答案。请核对项目及所需文件。',
                evidence_scope_audit={'decision':'QUERY_CONTRACT_SCOPE_REQUIRED','reason':reason,'question_sha256':hashlib.sha256(question.encode()).hexdigest()})
    output['citations']=primary if primary and not fallback else cards
    if primary and not fallback:output['related_evidence_count']=len(cards)-len(primary)
    output['answerability_audit']={'contract_version':plan.contract_version,'question_sha256':hashlib.sha256(question.encode()).hexdigest(),
        'status':'BOUNDED_EVIDENCE' if primary and not fallback else 'RELATED_ONLY','checks':checks,'full_source_fallback_blocked':fallback,
        'semantic_business_approval':False,'missing_fields':sorted(missing) if partial else []}
    if partial and missing and primary and not fallback:
        output['answer_completeness']='PARTIAL';output['coverage_gaps']=sorted(missing)
    return output
