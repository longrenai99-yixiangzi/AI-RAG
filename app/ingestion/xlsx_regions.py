"""Read version-bound spreadsheet regions into the existing V2 table contract."""
import json
import re
from collections import Counter
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries

from app.document_intelligence.v2 import _cell_with_merge, _is_summary_row, _table_row, clean_text, document_id, json_value, sha256, stable_id


def sparse_workbook_rows(path):
    """Ignore style-only dimensions; retain native addresses, merges and formula caches."""
    import zipfile,xml.etree.ElementTree as ET
    from openpyxl.utils.cell import coordinate_from_string,column_index_from_string
    path=Path(path);formulas=load_workbook(path,read_only=True,data_only=False,keep_links=False)
    cached=load_workbook(path,read_only=True,data_only=True,keep_links=False)
    output=[]
    try:
        with zipfile.ZipFile(path) as archive:
            for sheet in formulas:
                part=sheet._worksheet_path.lstrip('/')
                if archive.getinfo(part).file_size>256*1024*1024:raise ValueError('Worksheet XML exceeds the explicit read budget')
                bottom=right=actual=0;merges=[]
                with archive.open(part) as stream:
                    for _,node in ET.iterparse(stream,events=('end',)):
                        tag=node.tag.rsplit('}',1)[-1]
                        if tag=='mergeCell':merges.append(node.attrib['ref'])
                        if tag=='c':
                            present=any(child.tag.rsplit('}',1)[-1]=='f' or child.tag.rsplit('}',1)[-1]=='v' and child.text is not None
                                or child.tag.rsplit('}',1)[-1]=='is' and any(t.text for t in child.iter() if t.tag.rsplit('}',1)[-1]=='t') for child in node)
                            if present:
                                col,row=coordinate_from_string(node.attrib['r']);right=max(right,column_index_from_string(col));bottom=max(bottom,row);actual+=1
                            node.clear()
                        elif tag=='row':node.clear()
                if actual>500000:raise ValueError('Worksheet actual cells exceed the explicit read budget')
                if not actual:continue
                values=cached[sheet.title];merge_bounds=[(v,range_boundaries(v)) for v in merges];origins={};headers=[]
                labels={'序号','名称','字段','内容','单位','数量','项目','题型','题干','题目','答案','单价','金额','合价','人员','岗位','责任人','完成时限'}
                left=formulas[sheet.title].iter_rows(min_row=1,max_row=bottom,max_col=right)
                other=values.iter_rows(min_row=1,max_row=bottom,max_col=right)
                for row_number,(native_row,cached_row) in enumerate(zip(left,other,strict=True),1):
                    cells=[]
                    for col,(cell,cache) in enumerate(zip(native_row,cached_row,strict=True),1):
                        if cell.value is None:continue
                        address=f'{get_column_letter(col)}{row_number}';is_formula=cell.data_type=='f'
                        value=cache.value if is_formula else cell.value
                        item={'coordinate':address,'value':json_value(value),'formula':cell.value if is_formula else None,
                            'cached_value':json_value(cache.value) if is_formula else None,'number_format':cell.number_format,
                            'value_status':'FORMULA_CACHE_MISSING' if is_formula and value is None else 'CELL_ERROR' if cell.data_type=='e' or cache.data_type=='e' else 'NATIVE_VALUE'}
                        cells.append(item);origins[address]=str(cell.value)
                    if not cells:continue
                    merged=[]
                    for area,(a,b,c,d) in merge_bounds:
                        origin=f'{get_column_letter(a)}{b}'
                        if b<=row_number<=d and origin in origins:merged.append({'range':area,'origin':origin,'text':origins[origin]})
                    texts=[str(c['value']).strip() for c in cells if isinstance(c['value'],str)]
                    compact=lambda value:re.sub(r'\s+','',str(value))
                    words=[compact(v) for v in texts]
                    short_text=bool(len(texts)>=2 and len(texts)==len(cells) and all(0<len(v)<=100 for v in words) and not any(c['formula'] for c in cells))
                    label=lambda value:bool(value in labels or re.search(r'(?:名称|金额|单价|合价|比例|利润率|工程量|面积|状态|模式|时限|编号|单位|负责人|联系人|电话|性别|姓名|年龄|职称|岗位|类型|业态|字段|内容|备注|选项[A-Z]|题干内容|正确答案)(?:[（(].*?[）)])?$',value))
                    starts_header=bool(short_text and (words[0] in {'序号','字段','题目类型（必填）','题目类型(必填)'} or sum(label(v) for v in words)>=max(2,.65*len(words))))
                    unit_line=bool(short_text and all(re.fullmatch(r'[（(]?(?:万元|亿元|元|元/[㎡m2²]+|m[2²3³]?|㎡|%|万元/[㎡m2²]+|元/平米)[）)]?',v) for v in words))
                    previous=bool(headers and row_number==headers[-1]['row']+1)
                    structural_child=bool(previous and short_text and any(b<=headers[0]['row']<=d and row_number<=d<=headers[0]['row']+6 for _,(a,b,c,d) in merge_bounds))
                    parent_spans=bool(previous and short_text and any(b==headers[-1]['row'] and c>a and sum(a<=column_index_from_string(coordinate_from_string(cell['coordinate'])[0])<=c for cell in cells)>=2 for _,(a,b,c,d) in merge_bounds))
                    header=starts_header or previous and (unit_line or structural_child or parent_spans)
                    if starts_header and not (previous and (unit_line or structural_child or parent_spans)):headers=[{'row':row_number,'cells':cells}]
                    elif header:headers=[*headers,{'row':row_number,'cells':cells}]
                    header_fields=[]
                    if headers and not header:
                        for cell in cells:
                            column=column_index_from_string(coordinate_from_string(cell['coordinate'])[0]);chain=[];refs=[]
                            for head in headers:
                                for hcell in head['cells']:
                                    hcolumn=column_index_from_string(coordinate_from_string(hcell['coordinate'])[0])
                                    area=next((bounds for _,bounds in merge_bounds if bounds[0]==hcolumn and bounds[1]==head['row']),None)
                                    if hcolumn==column or area and area[0]<=column<=area[2]:
                                        value=str(hcell['value']).strip()
                                        if value not in chain:chain.append(value);refs.append(hcell['coordinate'])
                            if chain:header_fields.append({'coordinate':cell['coordinate'],'labels':chain,'header_origins':refs})
                    lines=['工作表：'+sheet.title]
                    if headers and not header:
                        lines+=['原表多层表头及单位（逐格定位，不推断业务规则）：'+' | '.join(c['coordinate']+'='+' > '.join(c['labels']) for c in header_fields)]
                    if merged:lines+=['原生合并格：'+' | '.join(m['range']+'='+m['text'] for m in merged)]
                    lines+=['原表第'+str(row_number)+'行：'+' | '.join(c['coordinate']+'='+str(c['value'])+(('（公式：'+str(c['formula'])+'；'+c['value_status']+'）') if c['formula'] else '') for c in cells)]
                    output.append({'sheet_name':sheet.title,'row':row_number,'text':'\n'.join(lines),'cells':cells,'header_candidates':headers.copy(),
                                   'merged_context':merged,'header_semantics_verified':False,'native_header_candidate':header,'header_bindings':header_fields,
                                   'sheet_role':'LOOKUP_OPTIONS_NOT_PROJECT_FACTS' if re.search(r'数据选取|下拉|选项|字典|数据源|样例|示例',sheet.title) else 'SOURCE_CONTENT','sheet_actual_value_cells':actual,
                                   'sheet_actual_last_row':bottom,'sheet_actual_last_column':right})
    finally:formulas.close();cached.close()
    return output


def _bounds(value):
    bounds = range_boundaries(value)
    left, top, right, bottom = bounds
    if not all(isinstance(item, int) and item > 0 for item in bounds) or right < left or bottom < top or right>16384 or bottom>1048576 or (right-left+1)*(bottom-top+1) > 500_000:
        raise ValueError(f"Invalid or oversized region: {value}")
    return bounds


def _cell(sheet, cached, row, column):
    native = _cell_with_merge(sheet, cached, row, column)
    value = native['display']
    status = 'NATIVE_VALUE'
    if str(native['formula'] or '').startswith('=') and native['cached'] is None:
        status = 'FORMULA_CACHE_MISSING'
    elif str(value) in {'#REF!', '#DIV/0!', '#VALUE!', '#NAME?', '#N/A', '#NUM!', '#SPILL!', '#CALC!'}:
        status = 'CELL_ERROR'
    origin = f'{get_column_letter(column)}{row}'
    if native['inherited_from_merged']:
        left, top, _, _ = range_boundaries(native['inherited_from_merged'])
        origin = f'{get_column_letter(left)}{top}'
    number_format=sheet[origin].number_format
    return {'sheet_name':sheet.title,'column': get_column_letter(column), 'row': row, 'value': json_value(value), 'formula': json_value(native['formula']), 'cached_value': json_value(native['cached']), 'inherited_from_merged': native['inherited_from_merged'], 'cell_reference': f"'{sheet.title}'!{get_column_letter(column)}{row}", 'value_origin': f"'{sheet.title}'!{origin}", 'origin_coordinate':origin,'value_status': status,'number_format':number_format,'display_required':isinstance(value,(int,float)) and not isinstance(value,bool) and '%' in number_format}


def extract_xlsx_regions(path: Path, expected_hash: str, definitions: list[dict]) -> dict:
    path = Path(path)
    if len(expected_hash)!=64 or sha256(path) != expected_hash:
        raise ValueError('Source version changed; region coordinates require review')
    formulas = load_workbook(path, data_only=False)
    cached = None
    did = document_id(path)
    tables, rows, contexts, coverage = [], [], [], []
    occupied = {}
    assigned = {}
    try:
        cached = load_workbook(path, data_only=True)
        for spec in definitions:
            sheet = formulas[spec['sheet_name']]
            values = cached[sheet.title]
            bounds = _bounds(spec['range'])
            left, top, right, bottom = bounds
            for old in occupied.setdefault(sheet.title, []):
                if max(left, old[0]) <= min(right, old[2]) and max(top, old[1]) <= min(bottom, old[3]):
                    raise ValueError('Overlapping data regions; preserve context links separately')
            occupied[sheet.title].append(bounds)
            used = assigned.setdefault(sheet.title, set())
            used.update((r,c) for r in range(top,bottom+1) for c in range(left,right+1))
            orientation = spec.get('orientation', 'rows')
            if orientation not in {'rows', 'columns'}:
                raise ValueError('Unknown region orientation')
            section = stable_id('section', did, 'sheet', sheet.title)
            tid = stable_id('region-table', did, expected_hash, json.dumps(spec,sort_keys=True,ensure_ascii=False))
            context_id = stable_id('region-context', tid)
            context_cells = []
            for area in spec.get('context_ranges', []):
                a,b,c,d = _bounds(area)
                context_cells.extend(_cell(sheet,values,r,col) for r in range(b,d+1) for col in range(a,c+1) if sheet.cell(r,col).value not in (None,''))
                used.update((r,col) for r in range(b,d+1) for col in range(a,c+1))
            contexts.append({'context_id': context_id, 'source_path': str(path), 'source_version': expected_hash, 'sheet_name': sheet.title, 'region': spec['range'], 'cells': context_cells, 'review_status': 'PENDING_CONTENT_REVIEW'})
            title = clean_text(sheet[spec['caption_cell']].value) if spec.get('caption_cell') else f"{sheet.title} · {spec['range']}"
            header_refs, groups = [], []
            if orientation == 'rows':
                header_rows = spec['header_rows']
                if not header_rows or sorted(set(header_rows)) != list(range(min(header_rows),max(header_rows)+1)) or min(header_rows)<top or max(header_rows)>bottom:
                    raise ValueError('Header rows must be contiguous and inside the region')
                if any(m.min_row<=max(header_rows) and m.max_row>=min(header_rows) and m.min_col<=right and m.max_col>=left and sheet.cell(m.min_row,m.min_col).value not in (None,'') and not (left<=m.min_col<=m.max_col<=right) for m in sheet.merged_cells.ranges):
                    raise ValueError('Region cuts a merged header')
                labels = []
                for col in range(left,right+1):
                    parts = list(dict.fromkeys(clean_text(_cell_with_merge(sheet,values,r,col)['display']) for r in header_rows if clean_text(_cell_with_merge(sheet,values,r,col)['display'])))
                    labels.append(' > '.join(parts) or f'列{col}')
                    header_refs.append([_cell(sheet,values,r,col)['value_origin'] for r in header_rows])
                for col in range(left,right+1):
                    shared = next((m for m in sheet.merged_cells.ranges if m.min_row<=min(header_rows) and m.max_row>=max(header_rows) and m.min_col<=col<=m.max_col and left<=m.min_col<=m.max_col<=right and len(set(labels[m.min_col-left:m.max_col-left+1]))==1),None)
                    group = list(range(shared.min_col,shared.max_col+1)) if shared else [col]
                    if not groups or groups[-1]!=group:
                        groups.append(group)
                labels = [labels[group[0]-left] for group in groups]
                header_refs = [list(dict.fromkeys(ref for col in group for ref in header_refs[col-left])) for group in groups]
                records = [(r, [_group_cells([_cell(sheet,values,r,c) for c in group], label) for group,label in zip(groups,labels)]) for r in range(max(header_rows)+1,bottom+1)]
            else:
                header_rows = []
                labels = [clean_text(sheet.cell(r,left).value) or f'列{r}' for r in range(top,bottom+1)]
                header_refs = [[_cell(sheet,values,r,left)['cell_reference']] for r in range(top,bottom+1)]
                records = [(c, [dict(_cell(sheet,values,r,c),header=label) for r,label in zip(range(top,bottom+1),labels)]) for c in range(left+1,right+1)]
            table = {'table_id':tid,'document_id':did,'section_id':section,'sheet_name':sheet.title,'sheet_state':sheet.sheet_state,'table_title':title,'header':labels,'header_rows':header_rows,'header_cell_references':header_refs,'context_id':context_id,'orientation':orientation,'source_location':{'sheet_name':sheet.title,'range':spec['range'],'row_start':top,'row_end':bottom,'column_start':left,'column_end':right},'row_count':0,'column_count':len(labels),'semantic':{'title':title,'header':labels},'structured':{'rows':[]},'region_role':spec.get('role','TABLE_CANDIDATE')}
            tables.append(table)
            table['field_columns']=[get_column_letter(group[0]) if len(group)==1 else f'{get_column_letter(group[0])}:{get_column_letter(group[-1])}' for group in groups] if orientation=='rows' else []
            table['field_groups']=spec.get('field_groups') or []
            for ordinal,cells in records:
                if not any(cell['value'] not in (None,'') for cell in cells):
                    continue
                location = dict(table['source_location'])
                if orientation=='rows':
                    location.update(row_start=ordinal,row_end=ordinal)
                else:
                    location.update(column_start=ordinal,column_end=ordinal,record_column=get_column_letter(ordinal))
                row = _table_row(tid,section,ordinal if orientation=='rows' else top,[cell['value'] for cell in cells],labels,location)
                row.update(table_row_id=stable_id('region-record',tid,ordinal),record_number=ordinal,cells=cells,is_header=False,is_summary=_is_summary_row(row['values'],cells),context_evidence_ids=[context_id])
                row_context = [_cell(sheet,values,ordinal,sheet[f'{col}1'].column) for col in spec.get('row_context_columns',[])] if orientation=='rows' else []
                if orientation=='rows':
                    for rule in spec.get('row_context_rules',[]):
                        if rule['rows'][0]<=ordinal<=rule['rows'][1]:
                            a,b,c,d=_bounds(rule['range'])
                            row_context.extend(_cell(sheet,values,r,col) for r in range(b,d+1) for col in range(a,c+1) if sheet.cell(r,col).value not in (None,''))
                    for merged in sheet.merged_cells.ranges:
                        if merged.min_row<=ordinal<=merged.max_row and merged.max_col>merged.min_col and sum(any(merged.min_col<=col<=merged.max_col for col in group) for group in groups)>1:
                            row_context.append(_cell(sheet,values,merged.min_row,merged.min_col))
                            for group,cell in zip(groups,cells):
                                if any(merged.min_col<=col<=merged.max_col for col in group):
                                    cell['value_status']='BODY_MERGE_CROSSES_FIELDS'
                row['row_context'] = [cell for cell in row_context if cell['value'] not in (None,'')]
                for cell in row['row_context']:
                    used.add((cell['row'],sheet[f"{cell['column']}1"].column))
                rows.append(row)
                table['structured']['rows'].append(ordinal)
                table['row_count']+=1
        for name,used in assigned.items():
            populated={(cell.row,cell.column) for cell in formulas[name]._cells.values() if cell.value not in (None,'')}
            coverage.append({'sheet_name':name,'populated_cells':len(populated),'assigned_cells':len(populated&used),'unassigned_cells':[f'{get_column_letter(c)}{r}' for r,c in sorted(populated-used)]})
    finally:
        formulas.close()
        if cached is not None:
            cached.close()
    if sha256(path)!=expected_hash:
        raise ValueError('Source changed during extraction')
    return _split_field_groups({'tables':tables,'table_rows':rows,'context_records':contexts,'coverage':coverage,'source_hash_unchanged':True})


def _split_field_groups(parsed):
    tables,rows=[],[]
    for table in parsed['tables']:
        source_rows=[row for row in parsed['table_rows'] if row['table_id']==table['table_id']]
        groups=table.get('field_groups') or []
        if not groups:
            tables.append(table)
            rows.extend(source_rows)
            continue
        columns=table['field_columns']
        if table['orientation']!='rows' or any(not group or len(group)!=len(set(group)) or not set(group)<=set(columns) for group in groups) or set().union(*map(set,groups))!=set(columns):
            raise ValueError('Field groups must cover the original row fields without cutting merged fields')
        repeated=[header for header,count in Counter(table['header']).items() if count>1]
        for group_index,group in enumerate(groups):
            indices=[columns.index(column) for column in group]
            projected=deepcopy(table)
            projected.update(table_id=stable_id('region-field-group',table['table_id'],','.join(group)),source_table_id=table['table_id'],original_header=table['header'],header=[table['header'][i] for i in indices],header_cell_references=[table['header_cell_references'][i] for i in indices],field_columns=group,field_groups=[],field_group_index=group_index+1,field_group_count=len(groups),requires_column_scope=bool(repeated),table_title=table['table_title']+' · 原列 '+','.join(group))
            projected['column_count']=len(group)
            projected['semantic'].update(title=projected['table_title'],header=projected['header'])
            projected['source_location']['field_columns']=group
            tables.append(projected)
            for original in source_rows:
                row=deepcopy(original)
                row.update(table_id=projected['table_id'],table_row_id=stable_id('field-group-row',original['table_row_id'],projected['table_id']),source_table_row_id=original['table_row_id'],values=[original['values'][i] for i in indices],cells=[deepcopy(original['cells'][i]) for i in indices])
                row['source_location']['field_columns']=group
                rows.append(row)
    return dict(parsed,tables=tables,table_rows=rows)


def _group_cells(cells, label):
    if len(cells)==1:
        return dict(cells[0],header=label)
    members=[cell for cell in cells if cell['value'] not in (None,'')]
    origins={cell['value_origin']:cell for cell in members}
    return {'column':f"{cells[0]['column']}:{cells[-1]['column']}",'header':label,'value':' / '.join(str(cell['value']) for cell in origins.values()) if members else None,'formula':None,'cached_value':None,'native_cells':cells,'cell_reference':f"{cells[0]['cell_reference']}:{cells[-1]['column']}{cells[-1]['row']}",'value_status':next((cell['value_status'] for cell in members if cell['value_status']!='NATIVE_VALUE'),'NATIVE_VALUE'),'display_required':any(cell['display_required'] for cell in members)}


def apply_native_display(cell,lookup):
    if cell.get('native_cells'):
        for member in cell['native_cells']:
            apply_native_display(member,lookup)
        members={member['value_origin']:member for member in cell['native_cells'] if member['value'] not in (None,'')}
        if cell.get('display_required') and all(not member.get('display_required') or member.get('display_text') for member in members.values()):
            cell['display_text']=' / '.join(str(member.get('display_text',member['value'])) for member in members.values())
    elif cell.get('display_required') and cell['value_status']=='NATIVE_VALUE':
        item=lookup.get(f"/{cell['sheet_name']}/{cell['origin_coordinate']}",{})
        properties=item.get('format',{})
        basis=properties.get('cachedValue',properties.get('value'))
        try:
            computed=properties.get('computedValue')
            compatible=basis is not None and (computed is None or abs(Decimal(str(computed))-Decimal(str(basis)))<=Decimal('1e-12'))
            if compatible and Decimal(str(cell['value']))==Decimal(str(basis)):
                cell.update(display_text=item['text'],display_source='OfficeCLI_NATIVE_FORMAT',display_source_value=str(basis))
        except InvalidOperation:
            pass
