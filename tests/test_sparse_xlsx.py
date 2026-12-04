from openpyxl import Workbook
from app.ingestion.xlsx_regions import sparse_workbook_rows

def test_formatted_empty_columns_do_not_become_thousands_of_headers(tmp_path):
    w=Workbook();s=w.active;s.title='原表'
    s.append(['名称','数量','单位']);s.append(['设备',12,'台']);s['XFD20'].number_format='0.00'
    p=tmp_path/'native.xlsx';w.save(p)
    rows=sparse_workbook_rows(p)
    assert len(rows)==2 and rows[-1]['sheet_actual_last_column']==3
    assert 'XFD' not in rows[-1]['text'] and 'B2=12' in rows[-1]['text']
    assert rows[-1]['header_candidates'][0]['cells'][1]['coordinate']=='B1'

def test_vertical_merges_conditions_and_missing_formula_caches_are_explicit(tmp_path):
    w=Workbook();s=w.active;s.append(['类别','项目','金额']);s.append(['条件甲','事项一','=2*3']);s.append([None,'事项二',7]);s.merge_cells('A2:A3')
    p=tmp_path/'merged.xlsx';w.save(p);rows=sparse_workbook_rows(p)
    assert rows[1]['cells'][-1]['value_status']=='FORMULA_CACHE_MISSING' and rows[1]['cells'][-1]['value'] is None
    assert rows[2]['merged_context']==[{'range':'A2:A3','origin':'A2','text':'条件甲'}]
    assert rows[2]['cells'][-1]['coordinate']=='C3' and not rows[2]['header_semantics_verified']
