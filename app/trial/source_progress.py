"""Display recorded source processing separately from whole-document approval."""
from collections import Counter
from app.retrieval.named_source_scope import path_key

STRUCTURED = ('native_pdf_table','native_pdf_table_note','native_flow_node','native_flow_header','reviewed_table_row','paragraph_completion')

def processing_progress(candidate,registry):
    if not registry:
        return {'available':False,'items':[],'summary':{},'notice':'当前入口未接入处理记录，不能据此判断资料待上传。'}
    versions={(path_key(r['source_path']),r['source_version']):r for r in registry['sources']}
    records={};units=Counter();tags={};excluded=Counter();structured_seen=set()
    for record in candidate.records:
        sid=record['source_id'];records.setdefault(sid,record)
        if record['evidence_id'] in candidate.quality_exclusions:
            excluded[sid]+=1;continue
        if record.get('encoding_contract'):tags.setdefault(sid,set()).add('真实编码输入与长度已记录')
        if (record.get('location') or {}).get('native_xlsx_row'):tags.setdefault(sid,set()).add('Excel原生行列已提取，表头语义待核')
        native_heading=(record.get('location') or {}).get('native_heading',{})
        if native_heading:tags.setdefault(sid,set()).add('仍仅有页码/幻灯片定位' if native_heading['kind']=='LOCATOR_ONLY_NO_NATIVE_TITLE' else '已关联原生标题/目录范围')
        for key,label in [('text_cleanup','水印清理'),('paragraph_completion','原文段落/跨页修复'),('native_pdf_table','原生表格'),('native_pdf_table_note','表注'),('native_flow_node','流程图框'),('native_flow_header','流程图表头'),('reviewed_table_row','已核表格字段')]:
            if record.get(key):tags.setdefault(sid,set()).add(label)
        identity=(sid,record.get('parent_evidence_id') or record['evidence_id'])
        if any(record.get(key) for key in STRUCTURED) and identity not in structured_seen:
            structured_seen.add(identity);units[sid]+=1
    for record in getattr(getattr(candidate,'personnel',None),'records',[]):
        sid=record['source_id'];units[sid]+=1;tags.setdefault(sid,set()).add('原生人员表格')
    items=candidate.sources(limit=max(1,len(candidate.by_source)))['items']
    for row in items:
        key=(path_key(row['source_path']),row['current_hash']);entry=versions.get(key)
        direct=path_key(row['source_path']) not in candidate.reference_only
        sid=row['source_id'];linked=row.get('linked_source_id')
        screened=bool(entry and entry['receipt_matched'])
        p={'version':row['current_hash'],'body_status':'已有解析正文' if direct else '登记卡，正文见关联原件' if linked else '仅链接/导航，尚无可用正文',
           'indexed':direct,'screened':screened,'screening_status':'本轮筛查记录已核对' if screened else '本期索引已有，未匹配同版筛查回执' if direct else '登记卡不作为回答正文',
           'structured_units':units[sid] if direct else 0,'processing_tags':sorted(tags.get(sid,set())) if direct else [],
           'excluded_units':excluded[sid], 'screening_counts':entry['screening_counts'] if screened else {},
           'confirmed_answers':entry['owner_confirmed_answers_this_round'] if screened else 0,
           'whole_source_business_approved':bool(screened and entry['whole_source_business_approved']),
           'linked_source_id':linked,'record_match':'SAME_PATH_AND_VERSION' if entry else 'NO_SAME_VERSION_RECORD',
           'notice':'结构单元仅指本期索引中带已核结构标记的单元；筛查候选数量另列。单题核对不等于整份资料或任意问法通过。'}
        row['processing']=p
        if screened:row['display_name']=entry['display_name']
    summary={'current_source_forms':len(items),'body_sources':sum(r['processing']['indexed'] for r in items),
             'reference_cards':sum(not r['processing']['indexed'] for r in items),
             'reference_cards_with_linked_body':sum(not r['processing']['indexed'] and bool(r.get('linked_source_id')) for r in items),
             'reference_cards_without_single_body_link':sum(not r['processing']['indexed'] and not r.get('linked_source_id') for r in items),'registered_screening_sources':registry['registered_sources'],
             'matched_screening_sources':sum(r['processing']['screened'] for r in items),
             'structured_sources':sum(r['processing']['structured_units']>0 for r in items),
             'structured_units':sum(r['processing']['structured_units'] for r in items),
             'confirmed_answer_sources':sum(r['processing']['confirmed_answers']>0 for r in items),
             'confirmed_answers':sum(r['processing']['confirmed_answers'] for r in items),
             'whole_source_business_approved':sum(r['processing']['whole_source_business_approved'] for r in items)}
    return {'available':True,'as_of':registry['as_of'],'summary':summary,'items':items,
            'notice':'按本期固定来源版本展示；未读取最新原件全文。首轮筛查、生成结构候选、已核结构入索引与业务验收分别计数，不能相加。'}

def progress_page(data,query='',stage='',offset=0,limit=1000):
    filters={'structured':lambda p:p['structured_units']>0,'screened':lambda p:p['screened'],
             'confirmed':lambda p:p['confirmed_answers']>0,'reference':lambda p:not p['indexed']}
    rows=[r for r in data['items'] if query.casefold() in (r.get('display_name','')+' '+r['file_name']+' '+r['source_path']).casefold()
          and (not stage or filters[stage](r['processing']))]
    return {**data,'items':rows[offset:offset+limit],'total':len(rows)}


def with_incremental(data,lifecycle):
    from copy import deepcopy
    result=deepcopy(data)
    if not result.get('available'):return result
    jobs={j['source_id']:j for j in lifecycle.store.snapshot()['jobs'] if j.get('source_id')}
    extra=[]
    for source in lifecycle.catalog():
        try:package=lifecycle.package(jobs[source['source_id']])
        except (OSError,ValueError):continue
        groups={}
        for r in package['records']:
            group=(r.get('location') or {}).get('native_docx_group')
            if group:groups[group['group_sha256']]=group
        units=sum(len(g['rows']) for g in groups.values())
        source['processing']={'version':source['current_hash'],'body_status':'增量正文已解析并加入检索','indexed':True,
            'screened':False,'screening_status':'新增正文处理已完成（不计入原首轮筛查）','structured_units':units,
            'excluded_units':0,'processing_tags':['Word原生合并类别与行项核对'] if groups else [],
            'screening_counts':{'chunks':len(package['records'])},'confirmed_answers':0,'whole_source_business_approved':False,
            'notice':'独立增量版本；解析、切片和向量入库不等于整份业务验收，不自动增加公网模型白名单。图片内容未因此自动得到理解。'}
        extra.append(source)
    result['items'].extend(extra)
    s=result['summary'];s['base_source_forms']=s['current_source_forms'];s['incremental_source_forms']=len(extra)
    s['current_source_forms']+=len(extra);s['body_sources']+=len(extra)
    s['structured_sources']+=sum(r['processing']['structured_units']>0 for r in extra)
    s['structured_units']+=sum(r['processing']['structured_units'] for r in extra)
    return result
