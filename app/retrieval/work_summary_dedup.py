"""Validate the reviewed pairs after all evidence has been loaded."""
import json
from pathlib import Path

from app.retrieval.named_source_scope import path_key


MANIFEST_PATH=None


def apply_manifest(candidate_hash,records,excluded):
    if MANIFEST_PATH is None:
        return None
    manifest=json.loads(Path(MANIFEST_PATH).read_text(encoding='utf-8'))
    if manifest['base_candidate_hash']!=candidate_hash:
        raise ValueError('Work summary dedup candidate hash mismatch')
    rows=manifest['exclusions']
    drop_ids={r['evidence_id'] for r in rows}
    keep_ids={r['kept_evidence_id'] for r in rows}
    if not len(rows)==len(drop_ids)==len(keep_ids)==13 or drop_ids & keep_ids:
        raise ValueError('Work summary dedup mapping is not one-to-one')
    checked={}
    for r in records:
        eid=r['evidence_id']
        if eid in drop_ids or eid in keep_ids:
            if eid in checked:
                raise ValueError(f'Work summary dedup ambiguous evidence ID: {eid}')
            checked[eid]=r
    additions={}
    already=0
    for e in rows:
        eid=e['evidence_id']
        keeper=e['kept_evidence_id']
        if eid not in checked or keeper not in checked:
            raise ValueError(f'Work summary dedup missing evidence pair: {eid}')
        a,b=checked[eid],checked[keeper]
        key=path_key(e['source_path']),e['source_version']
        if any((path_key(x['source_path']),x['source_version'])!=key for x in (a,b)) or a['text']!=b['text']:
            raise ValueError(f'Work summary dedup path / version / text mismatch: {eid}')
        if eid in excluded:
            if keeper not in excluded:
                raise ValueError(f'Work summary dedup parent eligibility mismatch: {eid}')
            already+=1
            continue
        if keeper in excluded:
            raise ValueError(f'Work summary dedup keeper already held: {keeper}')
        additions[eid]=e['reason']
    excluded.update(additions)
    return {'pairs':len(rows),'already_excluded':already,'newly_excluded':len(additions),
            'newly_excluded_ids':sorted(additions)}
