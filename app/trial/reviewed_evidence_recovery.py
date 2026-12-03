"""Review and read only version-pinned evidence for the inventoried historical cases."""
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import BadZipFile,ZipFile
from app.private_project_markers import required_project_marker as _private_value

HERE=Path(__file__).resolve().parent
WORD='{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
DRAWING='{http://schemas.openxmlformats.org/drawingml/2006/main}'
HANDLED={'answer','gap','scope_gap','admission_gap','admission_partial'}
RESCUABLE={'SOURCES_ONLY','RELATED_EVIDENCE_ONLY','EVIDENCE_INSUFFICIENT','SCOPE_CLARIFICATION_REQUIRED'}
CONVERSIONS=None
MANIFEST_PATH=None
ELIGIBLE=set()


def key(text):
    return re.sub(r'[\s？?。]+','',unicodedata.normalize('NFKC',text))


def compact(text):
    return re.sub(r'\s+','',unicodedata.normalize('NFKC',text))


def digest(path):
    with Path(path).open('rb') as fp:
        return hashlib.file_digest(fp,'sha256').hexdigest()


def plan():
    if MANIFEST_PATH is None:
        return {}
    rows=[json.loads(s) for s in Path(MANIFEST_PATH).read_text(encoding='utf-8').splitlines()]
    override_path = os.environ.get('RAG_R22_OVERRIDE_PATH')
    if not override_path:
        raise ValueError('RAG_R22_OVERRIDE_PATH is required for the historical repair plan')
    override = json.loads(Path(override_path).read_text(encoding='utf-8'))
    if digest(Path(MANIFEST_PATH)) != override['expected_plan_sha256']:
        raise ValueError('R22 overlay belongs to another historical repair plan')
    replacement = override['row']
    before, = (row for row in rows if row['id'] == 'R22')
    if replacement['id'] != 'R22' or replacement['question'] != before['question']:
        raise ValueError('R22 overlay must preserve the question')
    rows = [replacement if row['id'] == 'R22' else row for row in rows]
    items={key(x['question']):x for x in rows}
    if not len(items)==len(rows)==23:
        raise ValueError('Expected 23 distinct reviewed question records')
    return items


def source_material(row):
    p=Path(row['original'])
    if digest(p)!=row['version']:
        raise ValueError('Original source version changed')
    found=Path(row['read_path'])
    if found != p:
        receipts=json.loads(Path(CONVERSIONS).read_text(encoding='utf-8'))
        matches=[x for x in receipts if x['source_version']==row['version'] and Path(x.get('converted_path',''))==found]
        if len(matches)!=1 or digest(found)!=matches[0].get('converted_sha256'):
            raise ValueError('Converted source is not tied to this original version')
    return found


def checked_units(row):
    p=source_material(row)
    mode=row['reader']
    if mode=='none':
        if row['id']!='R03':
            return []
        protected_name = _private_value('m0192').encode('utf-8')
        with ZipFile(p) as z:
            hit=any(protected_name in z.read(name) for name in z.namelist()
                    if name.startswith('word/') and name.endswith('.xml'))
        if hit:
            raise ValueError('Expert name found in the selected version; manually review')
        return []
    lo,hi=row['span']
    if mode=='pdf':
        import pymupdf
        with pymupdf.open(p) as doc:
            units=[doc[i].get_text() for i in range(lo-1,hi)]
    elif mode=='md':
        units=p.read_text(encoding='utf-8-sig').splitlines()[lo-1:hi]
    elif mode=='word':
        with ZipFile(p) as z:
            root=ET.fromstring(z.read('word/document.xml'))
        units=[''.join(n.text or '' for n in part.iter(WORD+'t'))
               for part in list(root.iter(WORD+'p'))[lo-1:hi]]
    elif mode=='pptx':
        with ZipFile(p) as z:
            units=['\n'.join(n.text or '' for n in ET.fromstring(z.read(
                f'ppt/slides/slide{i}.xml')).iter(DRAWING+'t')) for i in range(lo,hi+1)]
    else:
        raise ValueError('Unknown source reader')
    if len(units)!=hi-lo+1:
        raise ValueError('Stored source range is incomplete')
    if row['id']=='R01' and list(map(compact,units))!=json.loads(_private_value('m0194')):
        raise ValueError('Expected labeled empty duration field')
    aggregate=compact(''.join(units))
    if not all(compact(anchor) in aggregate for anchor in row['anchors']):
        raise ValueError('Reviewed text no longer matches the source range')
    return units


def recover(question,result):
    if result.get('answer_status') not in RESCUABLE:
        return None
    row=plan().get(key(question))
    if not row or row['handling'] not in HANDLED:
        return None
    debug=result.get('debug',{})
    route=debug.get('scope_resolution',{}).get('status')
    if route in {'AMBIGUOUS_PROJECT_SELECTOR','CONFLICTING_EVIDENCE'} or result.get('retrieval_source_versions'):
        return None
    scope=debug.get('source_scope',{})
    if scope.get('status') in {'SOURCE_SCOPE_MISSING','CONFLICTING_EVIDENCE','SOURCE_VERSION_CHANGED','SOURCE_VERSION_UNCONFIRMED'}:
        return None
    if row['handling'] == 'admission_partial' and not any(
        c.get('source_id') == _private_value('m0193') and
        c.get('source_version') == row['version'] for c in result.get('citations', [])
    ):
        return None
    card=row['card']
    if row['handling']=='answer' and (card['source_id'],card['source_path'],row['version']) not in ELIGIBLE:
        return None
    try:
        checked_units(row)
        if digest(row['original'])!=row['version']:
            return None
    except (OSError,ValueError,RuntimeError,IndexError,KeyError,BadZipFile,ET.ParseError):
        return None
    kind=row['handling']
    complete=kind=='answer'
    cards=[]
    # For a project mismatch the adjacent source must not appear as evidence for the requested subject.
    if row['card'] and kind not in {'scope_gap','admission_gap'} and row['reader']!='none':
        c=dict(row['card'])
        c.update(citation_id='S1',answer_usage='PRIMARY' if complete else 'BACKGROUND',
                 excerpt='\n'.join(row['anchors']),model_context_eligible=False)
        cards=[c]
    if kind == 'admission_partial':
        cards = [{**c, 'answer_usage':'BACKGROUND', 'model_context_eligible': False}
                 for c in result.get('citations', [])
                 if c.get('source_id') == _private_value('m0193')
                 and c.get('source_version') == row['version']]
    answer=row['answer']+(' [S1]' if complete else '')
    audit={'case_id':row['id'],'handling':kind,'basis':row['basis'],'source_version':row['version'],
           'reader':row['reader'],'range':row['span']}
    return {**result,'answer':answer,'citations':cards,'claims':[],'model_context_only':False,
            'answer_status':'SOURCE_EXTRACT' if complete else 'SCOPE_CLARIFICATION_REQUIRED' if kind=='scope_gap' else 'EVIDENCE_INSUFFICIENT',
            'status_label':'同版原文核对' if complete else '所需证据范围不足',
            'generation_mode':'SOURCE_BOUND_SPAN_NO_MODEL' if complete else 'NO_GENERATION',
            'answer_completeness':'SOURCE_BOUND' if complete else 'UNANSWERED',
            'notice':'按本次核对的原件版本答复，材料效力及是否适用于其他项目须另核。',
            'evidence_scope_audit':{'decision':'REVIEWED_HISTORICAL_EVIDENCE' if complete else 'REVIEWED_SPECIFIC_EVIDENCE_GAP'},
            'historical_repair_audit':audit}
