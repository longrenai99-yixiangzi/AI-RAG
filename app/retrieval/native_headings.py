"""Native title metadata improves scope; a locator alone is never a business hierarchy."""
import hashlib,json
from pathlib import Path

def apply_native_headings(folder,records):
    folder=Path(folder);manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    sha=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
    required={'records.json','source_receipts.json','summary.json'}
    if set(manifest['artifact_sha256'])!=required or any(sha(folder/name)!=h for name,h in manifest['artifact_sha256'].items()):raise ValueError('Native heading artifact changed')
    updates=json.loads((folder/'records.json').read_text(encoding='utf-8'));by_id={r['evidence_id']:r for r in records};versions=set();seen=set()
    for row in updates:
        old=by_id.get(row['evidence_id'])
        if not old:continue
        if row['evidence_id'] in seen or any(old[k]!=row[k] for k in ['source_path','source_version']) or old.get('heading_path')!=row['old_heading'] or hashlib.sha256(old['text'].encode()).hexdigest()!=row['text_sha256']:raise ValueError('Native heading source binding mismatch')
        seen.add(row['evidence_id']);versions.add((row['source_path'],row['source_version']))
    if any(sha(path)!=version for path,version in versions):raise ValueError('Native heading original changed')
    for row in updates:
        if row['evidence_id'] not in by_id:continue
        old=by_id[row['evidence_id']];old['heading_path']=row['heading_path']
        old['location']={**(old.get('location') or {}),'native_heading':row['native_heading']}
    return {'manifest_sha256':sha(folder/'manifest.json'),**json.loads((folder/'summary.json').read_text(encoding='utf-8'))}
