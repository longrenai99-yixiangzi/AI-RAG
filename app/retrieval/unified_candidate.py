"""One read-only candidate for source browsing, hybrid retrieval and answer evidence."""
from collections import Counter
import hashlib,json,re,sys,time
from pathlib import Path
import numpy as np
from rank_bm25 import BM25Okapi
from app.bm25 import tokenize
from app.retrieval.named_source_scope import path_key,resolve_named_scope,ranking_question,named_titles,named_document_ids
from app.retrieval.reference_bindings import linked_path,binding_current
from app.retrieval.project_source_scope import route_project_question
from app.retrieval.focused_candidate import FocusedCandidate
from app.retrieval.section_scope import SectionTitleIndex
from app.ingestion.normalization.markdown_normalizer import is_source_reference_note,is_navigation_only_note


def file_sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1048576),b''):h.update(block)
    return h.hexdigest()


def declared_version(doc):
    versions={str(doc[k]).lower() for k in ('source_version','source_hash','content_hash','sha256') if re.fullmatch('[a-fA-F0-9]{64}',str(doc.get(k,'')))}
    return next(iter(versions)) if len(versions)==1 else None


def embedding_identity(folder):
    folder=Path(folder);h=hashlib.sha256()
    for p in sorted([*folder.glob('*.bin'),*folder.glob('*.safetensors'),folder/'config.json',folder/'tokenizer.json']):
        with p.open('rb') as f:
            for block in iter(lambda:f.read(1048576),b''):h.update(block)
    return h.hexdigest()


def effective_indices(records,documents,contract):
    """Ported from the validated Word overlay; keep older experiment snapshots immutable."""
    admitted={};reasons={}
    for did,d in documents.items():
        _,reason=contract.decision(Path(d['source_path']));version=declared_version(d)
        reasons[did]='NAVIGATION_OR_EXCLUDED' if reason in {'navigation_only','excluded_root','generated_or_navigation_note','invalid_frontmatter','missing_or_symlink'} else 'UNKNOWN_CATALOG_VERSION' if not version else None
        if not reasons[did]:admitted[did]=(path_key(d['source_path']),version)
    selected=[];seen=set();excluded=Counter()
    for i,r in enumerate(records):
        expected=admitted.get(r['document_id'])
        if not expected:excluded[reasons.get(r['document_id']) or 'MISSING_CATALOG_DOCUMENT']+=1;continue
        identity=(path_key(r['source_path']),r.get('source_version'))
        if identity!=expected:excluded['NOT_CATALOG_VERSION_OR_PATH']+=1;continue
        key=(*identity,r['evidence_id'])
        if key in seen:excluded['DUPLICATE_SAME_VERSION']+=1;continue
        seen.add(key);selected.append(i)
    return selected,dict(excluded)


class UnifiedCandidate:
    def __init__(self,folder,encoder,reranker,*,personnel_folder=None,quality_folder=None,scalar_links=None,text_cleanup_folder=None,paragraph_repair_folder=None,native_table_folder=None,flowchart_folder=None,additional_paragraph_folder=None,reviewed_table_folder=None,flow_relations_folder=None,retrieval_policy=None,input_quality_folder=None,native_heading_folder=None,body_admissions_folder=None,screening_folder=None):
        from functools import lru_cache
        load_path_key=lru_cache(maxsize=None)(path_key)
        started=time.perf_counter();folder=Path(folder)
        self.retrieval_policy={"coarse_limit":40,"rerank_limit":24,"window_limit":8,**(retrieval_policy or {})}
        if not 1<=self.retrieval_policy["coarse_limit"]<=60:raise ValueError("Invalid recall budget")
        self.manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        for name,digest in self.manifest['artifact_sha256'].items():
            if file_sha(folder/name)!=digest:raise ValueError('Unified candidate artifact changed: '+name)
        if file_sha(self.manifest['contract_path'])!=self.manifest['contract_sha256']:raise ValueError('Source admission contract changed; revalidate this candidate')
        if getattr(encoder,'model_path',None) and embedding_identity(encoder.model_path)!=self.manifest.get('embedding_model_digest'):raise ValueError('Query encoder differs from the candidate embedding model')
        self.records=[json.loads(line) for line in (folder/'evidence.jsonl').open(encoding='utf-8') if line.strip()]
        docs=[json.loads(line) for line in (folder/'documents.jsonl').open(encoding='utf-8') if line.strip()]
        self.documents={d['document_id']:d for d in docs};self.vectors=np.load(folder/'dense_embeddings.npy',mmap_mode='r')
        sparse=json.loads((folder/'bm25.json').read_text(encoding='utf-8'))
        ids=[r['evidence_id'] for r in self.records]
        if ids!=sparse['chunk_ids'] or len(set(ids))!=len(ids):raise ValueError('Evidence/BM25 row identity mismatch')
        if self.vectors.shape!=(len(ids),1024) or not np.isfinite(self.vectors).all() or not np.allclose(np.linalg.norm(self.vectors,axis=1),1,atol=.003):raise ValueError('Invalid vector alignment or normalization')
        paths={p:load_path_key(p) for p in {r['source_path'] for r in self.records}|{d['source_path'] for d in docs}}
        versions={did:(paths[d['source_path']],declared_version(d)) for did,d in self.documents.items()}
        for r in self.records:
            if (paths[r['source_path']],r['source_version'])!=versions[r['document_id']]:raise ValueError('Evidence and catalog versions disagree')
        cleanup_exclusions={};self.text_cleanup=None
        if text_cleanup_folder is not None:
            from app.retrieval.clean_text_overlay import apply_text_cleanup
            self.vectors,cleanup_exclusions,self.text_cleanup=apply_text_cleanup(text_cleanup_folder,self.manifest['candidate_hash'],self.manifest.get('embedding_model_digest'),self.records,sparse['corpus'],self.vectors)
        self.paragraph_repair=None;paragraph_exclusions={}
        if paragraph_repair_folder is not None:
            from app.retrieval.paragraph_repair import apply_paragraph_repair
            self.vectors,paragraph_exclusions,self.paragraph_repair=apply_paragraph_repair(paragraph_repair_folder,self.manifest['candidate_hash'],self.manifest.get('embedding_model_digest'),(self.text_cleanup or {}).get('manifest_sha256'),self.records,sparse['corpus'],self.vectors)
        self.native_tables=None;native_table_exclusions={}
        if native_table_folder is not None:
            from app.retrieval.native_pdf_tables import append_native_tables
            self.vectors,native_table_exclusions,self.native_tables=append_native_tables(native_table_folder,self.manifest['candidate_hash'],self.manifest.get('embedding_model_digest'),(self.paragraph_repair or {}).get('manifest_sha256'),self.documents,self.records,sparse['corpus'],self.vectors)
        self.flowcharts=None
        if flowchart_folder is not None:
            from app.retrieval.native_flowcharts import append_flowcharts
            self.vectors,self.flowcharts=append_flowcharts(flowchart_folder,self.manifest['candidate_hash'],self.manifest.get('embedding_model_digest'),(self.native_tables or {}).get('manifest_sha256'),self.documents,self.records,sparse['corpus'],self.vectors)
        self.additional_paragraph_repair=None;additional_exclusions={}
        if additional_paragraph_folder is not None:
            from app.retrieval.paragraph_repair import apply_paragraph_repair
            extra=json.loads((Path(additional_paragraph_folder)/'manifest.json').read_text(encoding='utf-8'))
            if not extra.get('required_runtime_flow_manifest_sha256') or extra['required_runtime_flow_manifest_sha256']!=(self.flowcharts or {}).get('manifest_sha256'):
                raise ValueError('Additional paragraph flow dependency differs')
            self.vectors,additional_exclusions,self.additional_paragraph_repair=apply_paragraph_repair(additional_paragraph_folder,self.manifest['candidate_hash'],self.manifest.get('embedding_model_digest'),(self.text_cleanup or {}).get('manifest_sha256'),self.records,sparse['corpus'],self.vectors)
        self.reviewed_tables=None;reviewed_exclusions={}
        if reviewed_table_folder is not None:
            from app.retrieval.reviewed_table_rows import append_rows
            self.vectors,reviewed_exclusions,self.reviewed_tables=append_rows(reviewed_table_folder,self.manifest['candidate_hash'],self.manifest.get('embedding_model_digest'),(self.additional_paragraph_repair or {}).get('manifest_sha256'),self.documents,self.records,sparse['corpus'],self.vectors)
        self.reviewed_flat_ids=set(reviewed_exclusions)
        self.record_paths=[paths[r['source_path']] for r in self.records]
        self.bm25=BM25Okapi([[sys.intern(t) for t in tokens] for tokens in sparse['corpus']]);del sparse
        sections=json.loads((folder/'sections.json').read_text(encoding='utf-8'))
        if reviewed_table_folder is not None:
            excluded=json.loads((Path(reviewed_table_folder)/'flat_exclusions.json').read_text(encoding='utf-8'))
            hidden_pages={(load_path_key(r['source_path']),r['source_version'],r['page']) for r in excluded}
            def hidden_section(s):
                loc=s.get('location',{});page=loc.get('page');match=re.match(r'^Page (\d+)(?:$| > )',loc.get('section') or s.get('heading_path',''))
                page=page or (int(match[1]) if match else None)
                return (load_path_key(s['source_path']),s.get('source_version'),page) in hidden_pages
            sections=[s for s in sections if not hidden_section(s)]

        self.scope_documents=dict(self.documents)
        self.encoder=encoder
        self.candidate_hash=self.manifest['candidate_hash'];self.by_path={};self.by_source={}
        source_ids={}
        for i,r in enumerate(self.records):
            key=(paths[r['source_path']],r['source_version'])
            sid=source_ids.setdefault(key,'SRC_'+hashlib.sha256('|'.join(key).encode()).hexdigest()[:24])
            r['lineage_source_id']=r.get('source_id');r['source_id']=sid
            self.by_path.setdefault(key[0],[]).append(i)
            self.by_source.setdefault(sid,[]).append(i)
        self.personnel=None
        if personnel_folder is not None:
            from app.retrieval.personnel_scope import PersonnelIndex
            self.personnel=PersonnelIndex(personnel_folder,self.candidate_hash,source_ids)
        self.reference_only=set()
        for path,version in source_ids:
            if Path(path).suffix.lower() not in {'.md','.markdown'}:continue
            try:
                raw=Path(path).read_bytes()
                if hashlib.sha256(raw).hexdigest()==version and (is_source_reference_note(raw.decode('utf-8-sig')) or is_navigation_only_note(raw.decode('utf-8-sig'))):self.reference_only.add(path)
            except (OSError,UnicodeError):continue
        self.quality_exclusions={};self.reference_bindings={}
        if quality_folder is not None:
            quality=json.loads((Path(quality_folder)/'manifest.json').read_text(encoding='utf-8'))
            if quality['base_candidate_hash']!=self.candidate_hash:raise ValueError('Evidence quality belongs to another candidate')
            if any(file_sha(p)!=h for p,h in quality['proof_sha256'].items()):raise ValueError('Evidence quality proof changed')
            indexed={r['evidence_id']:r for r in self.records}
            for entry in quality['exclusions']:
                record=indexed.get(entry['evidence_id'])
                if not record or any(record[k]!=entry[k] for k in ('source_path','source_version')):raise ValueError('Evidence quality source binding differs')
                if entry['evidence_id'] in self.quality_exclusions:raise ValueError('Duplicate evidence quality exclusion')
                self.quality_exclusions[entry['evidence_id']]=entry['reason']
            for entry in quality.get('reference_bindings',[]):
                note_key=(load_path_key(entry['note_path']),entry['note_version']);body_key=(load_path_key(entry['body_path']),entry['body_version'])
                body=self.documents.get(entry['body_document_id'])
                if note_key not in source_ids or body_key not in source_ids or not body or (load_path_key(body['source_path']),declared_version(body))!=body_key:raise ValueError('Reference body is outside the admitted candidate')
                if note_key[0] not in self.reference_only or body_key[0] in self.reference_only or entry['linked_version']!=entry['body_version']:raise ValueError('Reference note/body type or version differs')
                target=linked_path(Path(entry['note_path']).read_text(encoding='utf-8-sig'))
                if target is None or load_path_key(target)!=load_path_key(entry['linked_path']) or not binding_current(entry):raise ValueError('Reference link or current files differ')
                sid=source_ids[note_key]
                if sid in self.reference_bindings:raise ValueError('Duplicate reference binding')
                self.reference_bindings[sid]={**entry,'body_source_id':source_ids[body_key]}
                for did,doc in self.documents.items():
                    if (load_path_key(doc['source_path']),declared_version(doc))==note_key:self.scope_documents[did]={**body,'file_name':doc['file_name'],'reference_note_path':doc['source_path']}
        for eid,reason in cleanup_exclusions.items():self.quality_exclusions.setdefault(eid,reason)
        for eid,reason in paragraph_exclusions.items():self.quality_exclusions.setdefault(eid,reason)
        for eid,reason in native_table_exclusions.items():self.quality_exclusions.setdefault(eid,reason)
        for eid,reason in additional_exclusions.items():self.quality_exclusions.setdefault(eid,reason)
        for eid,reason in reviewed_exclusions.items():self.quality_exclusions.setdefault(eid,reason)
        self.scalar_links=scalar_links or {}
        for md,link in self.scalar_links.items():
            # A derived duplicate can be excluded while its original remains admitted.
            pairs=((md,link['markdown_sha256']),(link['original_path'],link['original_sha256']))
            if not any((load_path_key(p),version) in source_ids for p,version in pairs):raise ValueError('Scalar scope is outside the admitted candidate')
        self.input_quality=None;self.encoding_parents={}
        if input_quality_folder is not None:
            from .input_quality_overlay import append_inputs
            held={r['evidence_id'] for r in json.loads((Path(input_quality_folder)/'exclusions.json').read_text(encoding='utf-8'))}
            corpus=[[] if r['evidence_id'] in held or r['evidence_id'] in self.quality_exclusions else tokenize(r['text']) for r in self.records]
            self.vectors,holds,self.encoding_parents,self.input_quality=append_inputs(input_quality_folder,self.candidate_hash,self.manifest['embedding_model_digest'],self.records,corpus,self.vectors)
            self.quality_exclusions.update(holds)
            self.record_paths=[load_path_key(r['source_path']) for r in self.records]
            self.by_path={};self.by_source={}
            for i,r in enumerate(self.records):
                self.by_path.setdefault(self.record_paths[i],[]).append(i)
                self.by_source.setdefault(r['source_id'],[]).append(i)
            self.bm25=BM25Okapi([[sys.intern(t) for t in tokens] for tokens in corpus])
        self.native_headings=None
        if native_heading_folder is not None:
            from .native_headings import apply_native_headings
            self.native_headings=apply_native_headings(native_heading_folder,self.records)
        self.body_admissions=None
        if body_admissions_folder is not None:
            from .body_admissions import append_bodies
            self.vectors,parents,bindings,self.body_admissions=append_bodies(body_admissions_folder,self.candidate_hash,self.manifest['embedding_model_digest'],self.records,self.vectors,self.documents,self.reference_only)
            self.encoding_parents.update(parents);self.reference_bindings.update(bindings)
            self.scope_documents.update({did:d for did,d in self.documents.items() if did not in self.scope_documents})
            if self.body_admissions.get('table_context_manifest_sha256'):
                from .input_quality_overlay import append_inputs
                table_folder=Path(body_admissions_folder)/'table_context'
                held={r['evidence_id'] for r in json.loads((table_folder/'exclusions.json').read_text(encoding='utf-8'))}
                corpus=[[] if r['evidence_id'] in held or r['evidence_id'] in self.quality_exclusions or load_path_key(r['source_path']) in self.reference_only else tokenize(r['text']) for r in self.records]
                self.vectors,holds,parents,self.table_context=append_inputs(table_folder,self.candidate_hash,self.manifest['embedding_model_digest'],self.records,corpus,self.vectors)
                self.quality_exclusions.update(holds);self.encoding_parents.update(parents)
                self.body_admissions['native_table_context']=self.table_context
            for r in self.records:
                if (r.get('location',{}).get('native_xlsx_row') or {}).get('sheet_role')=='LOOKUP_OPTIONS_NOT_PROJECT_FACTS':self.quality_exclusions[r['evidence_id']]='LOOKUP_OPTIONS_NOT_PROJECT_FACTS'
            body_paths={p:load_path_key(p) for p in {r['source_path'] for r in self.records}}
            self.record_paths=[body_paths[r['source_path']] for r in self.records];self.by_path={};self.by_source={}
            for i,r in enumerate(self.records):
                self.by_path.setdefault(self.record_paths[i],[]).append(i);self.by_source.setdefault(r['source_id'],[]).append(i)
            from .work_summary_dedup import apply_manifest
            self.work_summary_dedup=apply_manifest(self.candidate_hash,self.records,self.quality_exclusions)
            self.bm25=BM25Okapi([[] if r['evidence_id'] in self.quality_exclusions or self.record_paths[i] in self.reference_only else (corpus[i] if self.body_admissions.get('table_context_manifest_sha256') else [sys.intern(t) for t in tokenize(r['text'])]) for i,r in enumerate(self.records)])
            body_docs={};note_docs={}
            for did,doc in self.documents.items():
                p=load_path_key(doc['source_path']);body_docs[(p,declared_version(doc))]=doc;note_docs.setdefault(p,[]).append((did,doc))
            for binding in bindings.values():
                body=body_docs[(load_path_key(binding['body_path']),binding['body_version'])]
                for did,doc in note_docs.get(load_path_key(binding['note_path']),[]):self.scope_documents[did]={**body,'file_name':doc['file_name'],'reference_note_path':doc['source_path']}
        self.focused=FocusedCandidate(sections,SectionTitleIndex(sections),reranker,documents=self.scope_documents,
            records=[r for r in self.records if load_path_key(r['source_path']) not in self.reference_only and r['evidence_id'] not in self.quality_exclusions and not r.get('reviewed_table_row')],candidate_limit=self.retrieval_policy["rerank_limit"],window_limit=self.retrieval_policy["window_limit"])
        self.reviewed_flow_relations=None
        if flow_relations_folder is not None:
            from app.retrieval.reviewed_flow_relations import load_index
            self.reviewed_flow_relations=load_index(flow_relations_folder,(self.flowcharts or {}).get('manifest_sha256'),self.records)
            self.flowcharts={**self.flowcharts,'original_drawn_arrows':self.flowcharts['drawn_arrows'],'drawn_arrows':self.reviewed_flow_relations['direct_relations'],
                'original_arrows_held':self.flowcharts['arrows_held'],'arrows_held':0,'direct_drawn_relations_used_for_answers':True}
        self.screening=None
        if screening_folder is not None:
            screen=json.loads((Path(screening_folder)/'manifest.json').read_text(encoding='utf-8'))
            if screen.get('base_candidate_hash')!=self.candidate_hash:raise ValueError('Screening belongs to another candidate')
            excluded_keys={str(p).lower().replace('/','\\') for p in screen.get('excluded_path_keys',[])}
            hits=0
            for i,r in enumerate(self.records):
                key=load_path_key(r['source_path'])
                if key in excluded_keys and r['evidence_id'] not in self.quality_exclusions:
                    self.quality_exclusions[r['evidence_id']]=screen.get('reason','R25_SCREENED_IDLE_DUPLICATE')
                    hits+=1
            self.screening={**screen,'excluded_path_keys':sorted(excluded_keys),'excluded_record_hits':hits}
        from app.retrieval.complete_lists import build_catalog
        self.complete_lists=build_catalog([r for r in self.records if load_path_key(r['source_path']) not in self.reference_only and r['evidence_id'] not in self.quality_exclusions and not r.get('reviewed_table_row')])
        self.load_ms=round((time.perf_counter()-started)*1000,2)

    def sources(self,query='',file_type='',offset=0,limit=50):
        rows=[]
        for sid,indices in self.by_source.items():
            r=self.records[indices[0]]
            if query.casefold() not in (r['file_name']+' '+r['source_path']).casefold():continue
            if file_type and r.get('file_type')!=file_type:continue
            personnel_count=sum(p['source_id']==sid for p in self.personnel.records) if self.personnel else 0
            binding=self.reference_bindings.get(sid);current=bool(binding and binding_current(binding))
            rows.append({'source_id':sid,'file_name':r['file_name'],'source_path':r['source_path'],'file_type':r.get('file_type') or Path(r['source_path']).suffix,
                         'source_type':'离线候选来源','body_status':'仅原件链接' if path_key(r['source_path']) in self.reference_only else 'PARSED','index_status':'离线候选','current_hash':r['source_version'],'chunk_count':len(indices)+personnel_count,
                         'approval_status':'ISOLATED_READ_ONLY','version_note':'该Markdown只有来源链接与关联导航，本候选尚未取得该文件正文，不能作为业务回答依据。' if path_key(r['source_path']) in self.reference_only else '候选索引版本，建包时已核对原件；后续变更须重核，事实与效力未验收'})
            if binding:
                linked_count=len(self.by_source[binding['body_source_id']])+(sum(p['source_id']==binding['body_source_id'] for p in self.personnel.records) if self.personnel else 0)
                rows[-1].update(body_status='已关联原件 · 正文待核' if current else '关联版本待核对',linked_source_id=binding['body_source_id'],chunk_count=linked_count,
                                version_note=f'本条是登记卡，已关联原件《{Path(binding["body_path"]).name}》，正文版本{binding["body_version"][:12]}。预览和问答引用来自原件；不代表正文质量与业务内容已经验收。' if current else '登记卡、链接目标或候选原件版本已变；暂不沿用旧关联正文。')
        rows.sort(key=lambda r:(r['file_name'],r['source_id']))
        return {'items':rows[offset:offset+limit],'total':len(rows),'candidate_hash':self.candidate_hash,**({'personnel_index_sha256':self.personnel.manifest['records_sha256']} if self.personnel else {})}

    def source_evidence(self,source_id,limit=12):
        binding=self.reference_bindings.get(source_id)
        if binding:
            if not binding_current(binding):return {'items':[],'candidate_hash':self.candidate_hash,'reference_resolution':binding,'failure_message':'关联版本已变，不能沿用旧原件正文。'}
            return {**self.source_evidence(binding['body_source_id'],limit),'reference_resolution':binding}
        rows=[r for r in self.personnel.records if r['source_id']==source_id] if self.personnel else []
        from app.retrieval.native_flowcharts import is_flow_record
        structured=lambda r:bool(r.get('native_pdf_table') or r.get('native_pdf_table_note') or is_flow_record(r) or r.get('reviewed_table_row'))
        native=[self.records[i] for i in self.by_source.get(source_id,[]) if structured(self.records[i])]
        rows += native+[self.records[i] for i in self.by_source.get(source_id,[]) if not structured(self.records[i])]
        rows.sort(key=lambda r:r['evidence_id'] in self.quality_exclusions)
        return {'items':[{'evidence_id':r['evidence_id'],'source_version':r['source_version'],'heading_path':r.get('heading_path'),'location':r.get('location') or {},'raw_text':('[旧混排片段已停用，请查结构化字段或原页]' if r['evidence_id'] in self.reviewed_flat_ids else r['text']),'excerpt':('[旧混排片段已停用，请查结构化字段或原页]' if r['evidence_id'] in self.reviewed_flat_ids else r['text']),**({'text_cleanup':r['text_cleanup']} if r.get('text_cleanup') else {}),**({'paragraph_completion':r['paragraph_completion']} if r.get('paragraph_completion') else {}),**({'answer_exclusion_reason':self.quality_exclusions[r['evidence_id']]} if r['evidence_id'] in self.quality_exclusions else {})} for r in rows[:limit]], 'candidate_hash':self.candidate_hash,**({'text_cleanup':self.text_cleanup} if self.text_cleanup else {}),**({'paragraph_repair':self.paragraph_repair} if self.paragraph_repair else {}),**({'personnel_index_sha256':self.personnel.manifest['records_sha256']} if self.personnel else {})}

    def retrieve(self,question,query_vector=None,*,source_versions=None):
        from .query_planner_v1 import plan_query
        plan=plan_query(question,self.scope_documents)
        result=self._retrieve(question,query_vector,source_versions=source_versions,query_plan=plan)
        result['query_plan']=plan.to_dict()
        if self.encoding_parents:
            from .input_quality_overlay import restore_parents
            result['candidate_evidence']=restore_parents(result.get('candidate_evidence',[]),self.encoding_parents)
            result['input_quality_audit']=self.input_quality
        return result

    def _retrieve(self,question,query_vector=None,*,source_versions=None,query_plan=None):
        start=time.perf_counter()
        named_paths={path_key(self.documents[did]['source_path']) for title in named_titles(question) or [] for did in named_document_ids(self.documents,title)}
        bindings=[b for b in self.reference_bindings.values() if path_key(b['note_path']) in named_paths]
        reference_meta={'reference_resolution':bindings} if bindings else {}
        if any(not binding_current(b) for b in bindings):return {'candidate_evidence':[],'bundle_status':'SOURCE_SCOPE_MISSING','candidate_hash':self.candidate_hash,**reference_meta,'selection_notes':['登记卡、链接目标或原件版本已变，停止使用旧关联；不能据此认为原库没有资料。']}
        preferred=None
        if self.additional_paragraph_repair:
            from app.retrieval.contract_context import project_contract_selector
            preferred=project_contract_selector(question,self.records)
        route=preferred or route_project_question(question,self.scope_documents);routed=route['question']
        if route['status'] in {'AMBIGUOUS_PROJECT_SELECTOR','SOURCE_SCOPE_MISSING','CONFLICTING_EVIDENCE'}:
            return {'candidate_evidence':[],'bundle_status':'CONFLICTING_EVIDENCE' if route['status']=='CONFLICTING_EVIDENCE' else 'SOURCE_SCOPE_MISSING','scope_resolution':route,'candidate_hash':self.candidate_hash,'scope_mismatch_message':route.get('scope_mismatch_message',''),'selection_notes':[route['scope_mismatch_message']] if route.get('scope_mismatch_message') else []}
        scope=resolve_named_scope(routed,self.scope_documents);allowed=scope['allowed_paths']
        if allowed is not None and not allowed:return {'candidate_evidence':[],'bundle_status':scope['status'],'source_scope':scope,'candidate_hash':self.candidate_hash}
        allowed_versions=None
        if source_versions is not None:
            allowed_versions=set()
            if not source_versions:raise ValueError('限定资料清单为空，未回退到全库。')
            for sid,version in source_versions.items():
                indices=self.by_source.get(sid,[])
                record=self.records[indices[0]] if indices else None
                if not record or record['source_version']!=version or file_sha(record['source_path'])!=version:
                    return {'candidate_evidence':[],'bundle_status':'SOURCE_SCOPE_MISSING','candidate_hash':self.candidate_hash,
                            'selection_notes':['限定资料不存在或版本已变化，未回退到其他资料。']}
                allowed_versions.add((path_key(record['source_path']),version))
            paths={p for p,_ in allowed_versions}
            allowed=sorted(paths if allowed is None else paths.intersection(allowed))
            reference_meta['retrieval_source_filter']={'status':'EXACT_SOURCE_VERSIONS','source_versions':source_versions}
            if not allowed:
                return {'candidate_evidence':[],'bundle_status':'SOURCE_SCOPE_MISSING','candidate_hash':self.candidate_hash,
                        'scope_resolution':route,'source_scope':scope,**reference_meta,
                        'selection_notes':['本题指定资料不在当前批准的资料范围内，未改用其他项目或文件代答。']}
        mask=list(range(len(self.records))) if allowed is None else sorted({i for p in allowed for i in self.by_path.get(p,[])})
        if not mask:return {'candidate_evidence':[],'bundle_status':'SOURCE_SCOPE_MISSING','candidate_hash':self.candidate_hash}
        reference_rows={i for i in mask if self.record_paths[i] in self.reference_only or self.records[i]['evidence_id'] in self.quality_exclusions}
        if len(reference_rows)==len(mask):
            notes=['所指定资料只有来源链接，或片段解析质量尚未通过核对；本候选没有可用的正文证据。仍可查阅来源线索，不能据此认定原件不存在。']
            if self.screening:
                for i in sorted(reference_rows):
                    hint=self.screening.get('named_copy_hints',{}).get(path_key(self.records[i]['source_path']))
                    if hint and hint not in notes:notes.append(hint)
            return {'candidate_evidence':[{**self.records[i],'role':'DIRECT','answer_usage':'BACKGROUND'} for i in sorted(reference_rows)[:8]],'bundle_status':'SOURCE_SCOPE_MISSING','candidate_hash':self.candidate_hash,
                    'selection_notes':notes,'scope_mismatch_message':'；'.join(notes)}
        mask=[i for i in mask if i not in reference_rows]
        if not re.search(r'题库|试题|考试|选择题|判断题|正确答案',question):
            mask=[i for i in mask if not re.search(r'题库|试题|考试题',self.records[i].get('file_name',''))]
            if not mask:return {'candidate_evidence':[],'bundle_status':'SOURCE_SCOPE_MISSING','candidate_hash':self.candidate_hash,
                'selection_notes':['当前限定资料是题库或试题；未把选项、干扰项或考试答案直接当作业务依据。请限定所需的正式正文或明确要查试题。']}
        if self.reviewed_tables:
            from app.retrieval.reviewed_table_fields import bundle
            table=bundle(question,[self.records[i] for i in mask],allowed is not None and len(set(allowed))==1)
            if table is not None:return {**table,'candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':scope,**reference_meta}
        mask=[i for i in mask if not self.records[i].get('reviewed_table_row')]
        from .scoped_fact_spans import (contract_project, contract_cell,
            foundation_quantity_question, foundation_quantity_rows)
        if ask := foundation_quantity_question(question):
            rows = foundation_quantity_rows(ask, (self.records[i] for i in mask))
            return {'candidate_evidence': rows, 'candidate_hash': self.candidate_hash,
                    'bundle_status': 'PRIMARY_SECTION_CANDIDATE' if rows else 'SOURCE_SCOPE_MISSING',
                    'scope_resolution': route, 'source_scope': scope, **reference_meta}
        if project := contract_project(question):
            candidates = {}
            for i in mask:
                row = self.records[i]
                if not row['source_path'].lower().endswith('.xlsx'):
                    continue
                if value := contract_cell(project, row['text'], row.get('location')):
                    candidates.setdefault((row['source_path'], row['source_version'], value), row)
            rows = [{**row, 'role': 'DIRECT', 'answer_usage': 'PRIMARY'}
                    for row in candidates.values()] if len(candidates) == 1 else []
            return {'candidate_evidence': rows, 'candidate_hash': self.candidate_hash,
                    'bundle_status': 'PRIMARY_SECTION_CANDIDATE' if rows else 'SOURCE_SCOPE_MISSING',
                    'scope_resolution': route, 'source_scope': scope, **reference_meta}
        if self.additional_paragraph_repair:
            from app.retrieval.contract_context import context_bundle,paragraph_bundle
            contract=context_bundle(question,[self.records[i] for i in mask],source_scoped=allowed is not None and len(set(allowed))==1)
            if contract is not None:
                linked_scope={**scope,'allowed_paths':sorted({path_key(r['source_path']) for r in contract['candidate_evidence']})}
                return {**contract,'candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':linked_scope,**reference_meta}
            paragraph=paragraph_bundle(question,[self.records[i] for i in mask],source_scoped=allowed is not None and len(set(allowed))==1)
            if paragraph is not None:return {**paragraph,'candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':scope,**reference_meta}
        if self.reviewed_flow_relations:
            from app.retrieval.reviewed_flow_relations import relation_bundle
            relation=relation_bundle(question,[self.records[i] for i in mask],self.reviewed_flow_relations)
            if relation is not None:return {**relation,'candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':scope,**reference_meta}
        from app.retrieval.native_flowcharts import frame_bundle,is_flow_record
        flow=frame_bundle(question,[self.records[i] for i in mask])
        if flow is not None:return {**flow,'candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':scope,**reference_meta}
        mask=[i for i in mask if not is_flow_record(self.records[i])]
        from app.retrieval.native_pdf_tables import scoped_indices
        native_scope=scoped_indices(question,self.records,mask)
        if native_scope is not None:
            mask=native_scope
            if not mask:return {'candidate_evidence':[],'bundle_status':'SOURCE_SCOPE_MISSING','candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':scope,
                'scope_mismatch_message':'已定位所选原表，但问句中的业务或评价范围与原表不一致。请核对附件号及“建造/地产、建设/执行”范围；本次未改用其他表代答。',
                'selection_notes':['所问附件的业务或评价范围不一致，未改用其他表。']}
        from app.retrieval.native_pdf_tables import direct_bundle
        direct=direct_bundle(question,[self.records[i] for i in mask],allowed)
        if direct is not None:return {**direct,'candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':scope,**reference_meta}
        from app.retrieval.native_pdf_tables import purpose_supported
        mask=[i for i in mask if purpose_supported(question,self.records[i])]
        if not mask:return {'candidate_evidence':[],'bundle_status':'SOURCE_SCOPE_MISSING','candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':scope,'selection_notes':['已定位的表格用途或业务范围尚未匹配本题，未用评分表替代一般职责规定。']}
        from app.retrieval.table_schema import schema_bundle
        schema=schema_bundle(question,[self.records[i] for i in mask],self.complete_lists)
        if schema is not None:return {**schema,'candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':scope,**reference_meta,
                                     'retrieval_audit':{'method':'NATIVE_PDF_HEADER_GEOMETRY','new_document_embeddings':0,'total_ms':round((time.perf_counter()-start)*1000,2)}}
        from app.retrieval.complete_lists import list_bundle
        from app.retrieval.native_pdf_tables import overview_bundle
        overview=overview_bundle(question,[self.records[i] for i in mask],allowed)
        if overview is not None:return {**overview,'candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':scope,**reference_meta}
        complete=list_bundle(question,self.complete_lists,{self.records[i]['evidence_id'] for i in mask})
        list_notice=None
        if complete is not None:
            if complete.get('bundle_status')=='COMPLETE_LIST_VERIFIED':
                return {**complete,'candidate_hash':self.candidate_hash,'scope_resolution':route,'source_scope':scope,**reference_meta,
                        'retrieval_audit':{'method':'VERSIONED_EXPLICIT_GROUPED_LIST','new_document_embeddings':0,'total_ms':round((time.perf_counter()-start)*1000,2)}}
            # v8 F-A1：没核到完整清单时不能短路整条检索，否则问到的纪要永远进不了候选。
            # 保留核对说明继续正常召回，由作答层逐块判可答性并带出说明。
            list_notice=complete.get('complete_list_audit')
        from app.retrieval.scalar_bridge import matching_links,scope_paths,scalar_bundle
        scalar_links=matching_links(question,self.scalar_links)
        if scalar_links:
            scalar_paths=scope_paths(scalar_links)
            mask=[i for i in mask if self.record_paths[i] in scalar_paths]
            if not mask:return {'candidate_evidence':[],'bundle_status':'SOURCE_SCOPE_MISSING','candidate_hash':self.candidate_hash}
        task=ranking_question(routed,self.scope_documents)
        scoped=self.personnel.lookup(task,allowed) if self.personnel else None
        uncovered=bool(scoped is not None and allowed and len(set(allowed))==1 and allowed[0] not in self.personnel.by_path)
        if scoped is not None and not uncovered:
            scoped.update(candidate_hash=self.candidate_hash,scope_resolution=route,answer_grounding_policy='STRICT_SOURCE_UNITS',retrieval_audit={'method':'NATIVE_PERSONNEL_SCOPE_FIELDS','new_embeddings':0,'total_ms':round((time.perf_counter()-start)*1000,2)},**reference_meta)
            return scoped
        vector=np.asarray(query_vector if query_vector is not None else self.encoder.embed_query(task),dtype=np.float32)
        if vector.shape!=(1024,) or not np.isfinite(vector).all() or np.linalg.norm(vector)==0:raise ValueError('Invalid query vector')
        vector=vector/np.linalg.norm(vector);dense=self.vectors@vector;fusion={}
        queries=[task,*[q for q in (query_plan.search_queries if query_plan else []) if q and q!=task]]
        queries=list(dict.fromkeys(queries))[:4]
        branches=[(self.bm25.get_scores(tokenize(q)),1/len(queries)) for q in queries]+[(dense,1)]
        for values,weight in branches:
            for rank,i in enumerate(sorted(mask,key=lambda i:(-values[i],i)),1):fusion[i]=fusion.get(i,0)+weight/(60+rank)
        order=sorted(fusion,key=lambda i:(-fusion[i],i))[:60 if scalar_links else self.retrieval_policy['coarse_limit']]
        # v8 F-A1：问纪要／督办／评审会具体内容时，通用制度文档不能把这些来源整体挤出候选。
        from app.retrieval.v8_repairs import minutes_intent,minutes_source
        if minutes_intent(question):
            minute=sorted((i for i in mask if i not in order and minutes_source(self.records[i])),key=lambda i:(-fusion.get(i,0),i))[:12]
            if minute:order=list(dict.fromkeys(minute+order))[:len(order)]
        recalled=[{**self.records[i],'role':'DIRECT','score':fusion[i]} for i in order]
        if scalar_links:
            bundle=scalar_bundle(question,recalled,scalar_links)
            bundle.update(candidate_hash=self.candidate_hash,scope_resolution=route,**reference_meta,
                          retrieval_audit={'method':'EXISTING_VERSIONED_TEXT_SCALAR','eligible_rows':len(mask),'recalled_ids':[r['evidence_id'] for r in recalled],'new_document_embeddings':0,'total_ms':round((time.perf_counter()-start)*1000,2)})
            return bundle
        bundle=self.focused.rank(routed,recalled,allowed_versions=allowed_versions)
        if self.additional_paragraph_repair and not uncovered:
            from app.retrieval.contract_context import context_bundle
            contract=context_bundle(question,[r for r in bundle.get('candidate_evidence',[]) if r.get('answer_usage')=='PRIMARY'],cited_only=True)
            if contract is not None:
                bundle=contract;scope={**scope,'allowed_paths':sorted({path_key(r['source_path']) for r in contract['candidate_evidence']})}
        if bundle.get('facet_coverage'):bundle['facet_coverage']['question_sha256']=hashlib.sha256(question.encode()).hexdigest()
        if uncovered:
            bundle.update(bundle_status='SOURCE_SCOPE_MISSING',personnel_scope_audit=scoped['personnel_scope_audit'],selection_notes=scoped['selection_notes'])
            for r in bundle['candidate_evidence']:r['answer_usage']='BACKGROUND'
        bundle.update(candidate_hash=self.candidate_hash,scope_resolution=route,answer_grounding_policy='STRICT_SOURCE_UNITS',**reference_meta,
                      **({'complete_list_audit':list_notice} if list_notice else {}),
                      retrieval_audit={'eligible_rows':len(mask),'recalled_ids':[r['evidence_id'] for r in recalled],'query_text_sha256':hashlib.sha256(task.encode()).hexdigest(),'query_variants':queries,'retrieval_policy':self.retrieval_policy,'total_ms':round((time.perf_counter()-start)*1000,2)})
        return bundle
