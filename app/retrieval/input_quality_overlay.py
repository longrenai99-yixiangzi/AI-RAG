"""Append bounded encoding children; hold replaced rows and keep complete citation parents."""
import json,hashlib
from pathlib import Path
import numpy as np
from app.bm25 import tokenize

def sha(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()

def append_inputs(folder,candidate_hash,model_digest,records,corpus,vectors):
    folder=Path(folder);read=lambda name:json.loads((folder/name).read_text(encoding='utf-8'))
    manifest=read('manifest.json')
    if manifest['base_candidate_hash']!=candidate_hash or manifest['embedding_model_digest']!=model_digest:raise ValueError('Input quality base/model mismatch')
    required={'records.json','parents.json','exclusions.json','vectors.npy','source_receipts.json'}
    if 'encoded_existing.json' in manifest['artifact_sha256']:required.add('encoded_existing.json')
    if set(manifest['artifact_sha256'])!=required or any(sha(folder/name)!=h for name,h in manifest['artifact_sha256'].items()):raise ValueError('Input quality artifact changed')
    additions=read('records.json');parents=read('parents.json');held=read('exclusions.json');by_id={r['evidence_id']:r for r in records}
    encoded=read('encoded_existing.json') if 'encoded_existing.json' in required else []
    allowed={};holds={};versions=set()
    for r in records:allowed.setdefault((r['source_path'],r['source_version']),set()).add((r['source_id'],r['document_id']))
    for row in held:
        original=by_id.get(row['evidence_id'])
        if not original or (original['source_path'],original['source_version'])!=(row['source_path'],row['source_version']) or hashlib.sha256(original['text'].encode()).hexdigest()!=row['text_sha256']:raise ValueError('Input quality replacement binding changed')
        if row['evidence_id'] in holds:raise ValueError('Duplicate input replacement')
        holds[row['evidence_id']]=row['reason'];versions.add((row['source_path'],row['source_version']))
    if any(sha(path)!=version for path,version in versions):raise ValueError('Input quality original source changed')
    matrix=np.load(folder/'vectors.npy',allow_pickle=False)
    if matrix.shape!=(len(encoded)+len(additions),1024) or not np.isfinite(matrix).all() or not np.allclose(np.linalg.norm(matrix,axis=1),1,atol=.003):raise ValueError('Input quality vector alignment failed')
    positions={r['evidence_id']:i for i,r in enumerate(records)};encoded_ids=set();vectors=vectors.copy()
    for index,row in enumerate(encoded):
        old=by_id.get(row['evidence_id'])
        if not old or row['evidence_id'] in encoded_ids or row['evidence_id'] in holds or any(old[k]!=row[k] for k in ['source_path','source_version','source_id','document_id']):raise ValueError('Existing encoding identity mismatch')
        if not 0<row['actual_token_count']<=1024 or hashlib.sha256(old['text'].encode()).hexdigest()!=row['encoding_input_sha256']:raise ValueError('Existing encoding input mismatch')
        encoded_ids.add(row['evidence_id']);vectors[positions[row['evidence_id']]]=matrix[index]
        old['encoding_contract']='BGE_M3_1024_FULL_TEXT_NO_HEADING_V1'
        old['encoding_input_sha256']=row['encoding_input_sha256']
        old['location']={**(old.get('location') or {}),'encoding_token_count':row['actual_token_count'],'encoding_max_tokens':1024}
    seen=set();spans={}
    for row in additions:
        key=row['evidence_id'];parent=parents.get(row.get('parent_evidence_id'));loc=row['location']
        if key in seen or key in by_id or parent is None:raise ValueError('Input quality child identity failed')
        seen.add(key)
        identity=(row['source_path'],row['source_version'])
        if identity not in allowed or identity!=(parent['source_path'],parent['source_version']):raise ValueError('Input quality source escaped base scope')
        if (row['source_id'],row['document_id']) not in allowed[identity]:raise ValueError('Input quality catalog identity changed')
        if row['encoding_contract']!='BGE_M3_1024_FULL_TEXT_NO_HEADING_V1' or not 0<loc['encoding_token_count']<=1024 or hashlib.sha256(row['text'].encode()).hexdigest()!=row['encoding_input_sha256']:raise ValueError('Input encoding contract mismatch')
        start=loc.get('encoding_char_start',0);end=loc.get('encoding_char_end',len(parent['text']))
        if parent['text'][start:end]!=row['text']:raise ValueError('Input child differs from its complete citation parent')
        spans.setdefault(row['parent_evidence_id'],[]).append((start,end,row['text']))
    if set(spans)!=set(parents):raise ValueError('Input parents not fully represented')
    for key,parts in spans.items():
        parts.sort();end=0
        for a,b,text in parts:
            if a!=end:raise ValueError('Gap or overlap in encoding children')
            end=b
        if end!=len(parents[key]['text']):raise ValueError('Incomplete parent encoding')
    records.extend(additions);corpus.extend(tokenize(r['text']) for r in additions)
    summary={'manifest_sha256':sha(folder/'manifest.json'),'held_legacy_rows':len(held),'new_encoding_children':len(additions),
             'full_citation_parents':len(parents),'max_actual_input_tokens':max(r['location']['encoding_token_count'] for r in additions),
             'reencoded_existing_rows':len(encoded),'traced_vector_rows':len(encoded)+len(additions),
             'header_semantics_business_approved':False,'no_silent_truncation':True}
    return np.vstack([vectors,matrix[len(encoded):]]),holds,parents,summary

def restore_parent(record,parents):
    key=record.get('parent_evidence_id');parent=parents.get(key)
    if not parent:return record
    child=record.get('encoding_child_evidence_id') or record.get('chunk_id')
    expected=record.get('encoding_input_sha256') or (record.get('location') or {}).get('encoding_input_sha256')
    if child and child!=record['evidence_id'] or expected and hashlib.sha256(record['text'].encode()).hexdigest()!=expected:return record
    return {**record,'text':parent['text'],'location':parent.get('location',{}),'heading_path':parent.get('heading_path',''),
            'retrieved_child_ids':[record['evidence_id']],'encoding_parent_context':{'parent_evidence_id':key,'restored_complete_parent':True,
             'encoding_child_text_sha256':hashlib.sha256(record['text'].encode()).hexdigest()}}

def restore_parents(records,parents):
    output={}
    for record in records:
        restored=restore_parent(record,parents)
        parent_key=(restored.get('encoding_parent_context') or {}).get('parent_evidence_id')
        key=(record['source_path'],record['source_version'],parent_key or record['evidence_id'])
        if key not in output:output[key]=restored
        else:
            prior=output[key]
            prior['retrieved_child_ids']=list(dict.fromkeys([*prior.get('retrieved_child_ids',[]),record['evidence_id']]))
            if record.get('answer_usage')=='PRIMARY':prior['answer_usage']='PRIMARY'
    return list(output.values())
