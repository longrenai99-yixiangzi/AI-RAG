"""Versioned local body additions; registration cards remain navigation, never evidence."""
import hashlib,json
from functools import lru_cache
from pathlib import Path
import numpy as np
from app.retrieval.named_source_scope import path_key

def sha(p):
    with Path(p).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()

def append_bodies(folder,candidate_hash,model_digest,records,vectors,documents,reference_only):
    key=lru_cache(maxsize=None)(path_key)
    folder=Path(folder);read=lambda n:json.loads((folder/n).read_text(encoding='utf-8'))
    manifest=read('manifest.json');required={'records.json','documents.json','parents.json','source_receipts.json','held.json','bindings.json','vectors.npy'}
    if manifest['base_candidate_hash']!=candidate_hash or manifest['embedding_model_digest']!=model_digest:raise ValueError('Body addition base/model differs')
    if set(manifest['artifact_sha256'])!=required or any(sha(folder/n)!=h for n,h in manifest['artifact_sha256'].items()):raise ValueError('Body addition artifact changed')
    table_manifest=manifest.get('table_context_manifest_sha256')
    if table_manifest and sha(folder/'table_context/manifest.json')!=table_manifest:raise ValueError('Table context layer differs')
    additions=read('records.json');docs=read('documents.json');parents=read('parents.json');bindings=read('bindings.json');sources=read('source_receipts.json')
    if not additions or not sources or manifest.get('encoding_contract')!='BGE_M3_1024_FULL_TEXT_NO_HEADING_V1':raise ValueError('Body encoding contract missing')
    new_docs={r['document_id']:r for r in docs}
    if len(new_docs)!=len(docs) or set(new_docs)&set(documents):raise ValueError('Duplicate body document identity')
    known={(key(r['source_path']),r['source_version']):r for r in records}
    approved={(key(r['source_path']),r['source_version']):r for r in sources}
    if len(approved)!=len(sources) or set(approved)&set(known):raise ValueError('Duplicate body source version')
    cards={r['source_id']:r for r in records if key(r['source_path']) in reference_only}
    for source in sources:
        if not source['cards'] or any(sid not in cards for sid in source['cards']):raise ValueError('Body addition escaped registration-card scope')
        if sha(source['source_path'])!=source['source_version']:raise ValueError('Body original changed')
    seen={r['evidence_id'] for r in records};spans={}
    for row in additions:
        source=approved.get((key(row['source_path']),row['source_version']));doc=new_docs.get(row['document_id']);loc=row['location']
        if source is None or doc is None or any(row[k]!=source[k] for k in ['source_id','document_id']):raise ValueError('Body record source binding failed')
        if (key(doc['source_path']),doc['source_version'])!=(key(row['source_path']),row['source_version']):raise ValueError('Body document version differs')
        if row['evidence_id'] in seen:raise ValueError('Duplicate body evidence identity')
        seen.add(row['evidence_id'])
        if row.get('encoding_contract')!=manifest['encoding_contract'] or not 0<loc['encoding_token_count']<=1024 or hashlib.sha256(row['text'].encode()).hexdigest()!=row['encoding_input_sha256']:raise ValueError('Body encoding input differs')
        parent_id=row.get('parent_evidence_id')
        if parent_id:
            parent=parents.get(parent_id)
            if parent is None or any(parent[k]!=row[k] for k in ['source_path','source_version','source_id','document_id']):raise ValueError('Body citation parent differs')
            a,b=loc['encoding_char_start'],loc['encoding_char_end']
            if parent['text'][a:b]!=row['text']:raise ValueError('Body citation span differs')
            spans.setdefault(parent_id,[]).append((a,b))
    if set(spans)!=set(parents) or {r['document_id'] for r in additions}!=set(new_docs):raise ValueError('Unrepresented body parent or document')
    for identity,parts in spans.items():
        end=0
        for a,b in sorted(parts):
            if a!=end:raise ValueError('Body children have gaps or overlap')
            end=b
        if end!=len(parents[identity]['text']):raise ValueError('Body parent is truncated')
    matrix=np.load(folder/'vectors.npy',allow_pickle=False)
    if matrix.shape!=(len(additions),1024) or not np.isfinite(matrix).all() or not np.allclose(np.linalg.norm(matrix,axis=1),1,atol=.003):raise ValueError('Body vector alignment differs')
    all_sources={**known,**approved};by_sid={r['source_id']:r for r in all_sources.values()};validated={}
    for binding in bindings:
        note=cards.get(binding['note_source_id']);body=by_sid.get(binding['body_source_id'])
        if note is None or body is None or any(note[k]!=binding[v] for k,v in [('source_path','note_path'),('source_version','note_version')]):raise ValueError('Body reference card differs')
        if any(body[k]!=binding[v] for k,v in [('source_path','body_path'),('source_version','body_version')]):raise ValueError('Body reference target differs')
        if sha(binding['note_path'])!=binding['note_version'] or sha(binding['linked_path'])!=binding['linked_version'] or sha(binding['body_path'])!=binding['body_version']:raise ValueError('Body reference files changed')
        if binding['note_source_id'] in validated:raise ValueError('Ambiguous card body alias')
        validated[binding['note_source_id']]=binding
    combined=np.vstack([vectors,matrix])
    records.extend(additions);documents.update(new_docs)
    summary={'manifest_sha256':sha(folder/'manifest.json'),'added_sources':len(sources),'added_encoding_records':len(additions),
        'full_citation_parents':len(parents),'resolved_single_body_cards':len(validated),'business_approved':False,'public_model_scope_expanded':False,
        'table_context_manifest_sha256':table_manifest}
    return combined,parents,validated,summary
