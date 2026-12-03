"""Only the three reviewed project families in the isolated repair."""
import json
import re
from pathlib import Path
import unicodedata

from app.retrieval.named_source_scope import path_key


SOURCES = {}
FAMILIES = {}
CONTRACT_SCOPE = {}
ORDINAL = r'(?<![\d一二三四五六七八九十])(?:第\s*)?(\d{1,3}|[一二三四五六七八九十]{1,3})\s*'
CN_DIGIT = dict(zip('一二三四五六七八九',range(1,10)))


def ordinal(text):
    if text.isdecimal():
        return str(int(text))
    if text in CN_DIGIT:
        return str(CN_DIGIT[text])
    tens, sep, ones = text.partition('十')
    if sep and (not tens or tens in CN_DIGIT) and (not ones or ones in CN_DIGIT):
        return str(10*CN_DIGIT.get(tens,1)+CN_DIGIT.get(ones,0))
    return text


def request_scope(question):
    text = unicodedata.normalize('NFKC',question)
    task = re.sub(r'《[^《》]*》','',text)
    families = [k for k,(term,_) in FAMILIES.items() if term in task]
    if len(families)!=1 or re.search(r'各标段|各期|跨项目|对比|比较',task):
        return None
    family = families[0]
    if family==CONTRACT_SCOPE.get('period_family'):
        scopes = {ordinal(x)+'期' for x in re.findall(ORDINAL+'期',task)}
        special=CONTRACT_SCOPE.get('special_period_segment') or {}
        if re.search(special.get('pattern',r'(?!)'),task,re.I):
            scopes.add(special['label'])
    else:
        scopes = {ordinal(x)+'标段' for x in re.findall(ORDINAL+'标段',task)}
    return (family,scopes) if scopes else None


def is_scoped(row,family,scope):
    p, version = row.get('source_path'), row.get('source_version')
    if not p or not version:
        return False
    pair = path_key(p),version
    if pair in SOURCES.get((family,scope),()):
        return True
    binding=CONTRACT_SCOPE.get('contract_binding') or {}
    if family==binding.get('family') and scope==binding.get('scope') and pair in SOURCES.get((family,binding.get('lookup_scope')),()):
        native = (row.get('location') or {}).get('native_xlsx_row') or {}
        return (native.get('sheet_name')==CONTRACT_SCOPE.get('contract_sheet') and native.get('row')==binding.get('row')
                and any(c.get('coordinate')==binding.get('coordinate') and CONTRACT_SCOPE.get('contract_project_marker', '') in str(c.get('value',''))
                        for c in native.get('cells',())))
    return False


def filter_rows(question,rows):
    if not SOURCES:
        return rows,None
    requested = request_scope(question)
    if requested is None:
        return rows,None
    family,scopes=requested
    name=FAMILIES[family][1]
    if len(scopes)>1:
        return [],{'decision':'CONFLICTING_PROJECT_RANGE','requested':sorted(scopes),
                   'message':f'问题同时指定了{name}的不同工程范围。请明确要核对的期次、标段或区段。'}
    scope=next(iter(scopes))
    kept=[r for r in rows if is_scoped(r,family,scope)]
    return kept,{'decision':'MATCHED_PROJECT_RANGE' if kept else 'PROJECT_RANGE_UNVERIFIED',
                 'requested':[scope],'removed':len(rows)-len(kept),
                 'message':'' if kept else f'当前证据未核实{name}的{scope}范围，请核对所问范围或提供对应原件。'}


def guard_bundle(question,bundle):
    kept,audit=filter_rows(question,bundle.get('candidate_evidence',[]))
    if audit is None:
        return bundle
    out={**bundle,'candidate_evidence':kept,'project_range_audit':audit}
    if not kept:
        out.update(bundle_status='SOURCE_SCOPE_MISSING',scope_mismatch_message=audit['message'])
    return out


def guard_cards(question,cards,base):
    kept,audit=filter_rows(question,cards)
    if audit:
        base.setdefault('debug',{})['project_range_audit']=audit
        if not kept:
            clarification=audit['decision']=='CONFLICTING_PROJECT_RANGE'
            base.update(answer_status='SCOPE_CLARIFICATION_REQUIRED' if clarification else 'EVIDENCE_INSUFFICIENT',
                        status_label='需明确工程范围' if clarification else '证据范围不足',
                        answer=audit['message'],generation_mode='NO_GENERATION',claims=[],selected_units=[],
                        model_context_only=False)
    return kept



def configure(path,candidate_hash):
    entries={}
    families={}
    contract_scope={}
    if path is not None:
        import os
        config_path = os.environ.get('RAG_PROJECT_FAMILIES_FILE')
        if not config_path:
            raise ValueError('Project family configuration is required for the configured range manifest')
        config = json.loads(Path(config_path).read_text(encoding='utf-8'))
        families = config.get('families') or {}
        contract_scope = config
        special=config.get('special_period_segment') or {}
        binding=config.get('contract_binding') or {}
        if not isinstance(special,dict) or not isinstance(binding,dict):
            raise ValueError('Project family configuration is incomplete')
        if (not isinstance(families,dict) or not families or any(not isinstance(key,str) or not isinstance(value,list) or len(value)!=2 or any(not isinstance(item,str) or not item for item in value) for key,value in families.items())
                or any(not isinstance(config.get(key),str) or not config[key] for key in ('contract_project_marker','contract_sheet','period_family'))
                or config.get('period_family') not in families or any(not isinstance(special.get(key),str) or not special[key] for key in ('pattern','label'))
                or any(not isinstance(binding.get(key),str) or not binding[key] for key in ('family','scope','lookup_scope','coordinate'))
                or binding.get('family') not in families or type(binding.get('row')) is not int or binding['row']<1):
            raise ValueError('Project family configuration is incomplete')
        re.compile(special['pattern'])

        from .unified_candidate import file_sha
        manifest=json.loads(Path(path).read_text(encoding='utf-8'))
        if manifest['candidate_hash']!=candidate_hash or not manifest['rows']:
            raise ValueError('Invalid project range manifest')
        for r in manifest['rows']:
            if r['family'] not in families or file_sha(r['path'])!=r['version']:
                raise ValueError('Project range manifest source version mismatch: '+r['path'])
            entries.setdefault((r['family'],r['scope']),set()).add((path_key(r['path']),r['version']))
    FAMILIES.clear()
    FAMILIES.update(families)
    CONTRACT_SCOPE.clear()
    CONTRACT_SCOPE.update(contract_scope)
    SOURCES.clear()
    SOURCES.update(entries)
