"""A derived review queue, never automatically accepted ground truth or knowledge."""
import hashlib,json

def classify(result,kind=''):
    if kind in {'CITATION_ERROR'}:return 'C03'
    if kind in {'RETRIEVAL_ERROR'}:return 'C04'
    if kind in {'MISSING_MATERIAL'}:return 'C01'
    if result.get('answer_status') in {'SOURCE_VERSION_UNCONFIRMED'}:return 'C01'
    if result.get('answer_status')=='SCOPE_CLARIFICATION_REQUIRED':return 'C02'
    checks=result.get('answerability_audit',{}).get('checks',[])
    if any(c.get('reason') in {'EMPTY_BODY','BODY_NOT_ADMITTED'} for c in checks):return 'C01'
    if any(c.get('status')=='SCOPE_MISMATCH' for c in checks):return 'C02'
    if result.get('answer_status')=='PIPELINE_ERROR':return 'C04'
    return 'C05'

def cases(state):
    result={}
    for run in state.get('query_runs',{}).values():
        value=run.get('result') or {}
        if run.get('status') not in {'COMPLETED','ERROR'}:continue
        status=value.get('answer_status','')
        uncertain=status in {'RELATED_EVIDENCE_ONLY','LIST_COVERAGE_REQUIRED','FIELD_EXTRACTION_REQUIRED','PIPELINE_ERROR','SCOPE_CLARIFICATION_REQUIRED','MODEL_OUTPUT_REJECTED','MODEL_EVIDENCE_GAP','EVIDENCE_INSUFFICIENT'}
        if not uncertain:continue
        provenance=sorted((c.get('source_id',''),c.get('source_version','')) for c in value.get('citations',[]))
        key=hashlib.sha256(json.dumps([run['question'],value.get('query_plan',{}).get('contract_version'),value.get('runtime_spec_sha256'),provenance],ensure_ascii=False).encode()).hexdigest()
        row=result.setdefault(key,{'case_id':'QC_'+key[:24],'question':run['question'],'failure_class':classify(value),
            'run_ids':[],'source_versions':provenance,'label_status':'PENDING_REVIEW','expected_answer':None,'automatic_failure_signal_not_business_judgment':True})
        row['run_ids'].append(run['query_run_id']);row['last_status']=status
    for feedback in state.get('feedback',{}).values():
        if feedback['kind']=='USEFUL':continue
        run=state.get('query_runs',{}).get(feedback['query_run_id'],{})
        key='FEEDBACK_'+feedback['feedback_id']
        result[key]={'case_id':key,'question':feedback['question'],'failure_class':classify(run.get('result',{}),feedback['kind']),
            'run_ids':[feedback['query_run_id']],'feedback_id':feedback['feedback_id'],'feedback_kind':feedback['kind'],
            'label_status':'OWNER_PROPOSED_PENDING_REVIEW','expected_answer':feedback.get('submitted_values',{}).get('expected_answer'),
            'comment':feedback['comment'],'automatic_failure_signal_not_business_judgment':False}
    return list(result.values())
