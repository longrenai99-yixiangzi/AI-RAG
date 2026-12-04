from openpyxl import Workbook

from app.ingestion.loaders.xlsx_loader import XLSXLoader


def test_native_row_mode_is_explicit_and_keeps_cell_provenance(tmp_path, monkeypatch):
    path = tmp_path / 'synthetic.xlsx'
    book = Workbook()
    sheet = book.active
    sheet.append(['名称', '数量'])
    sheet.append(['设备', 0])
    book.save(path)
    book.close()
    monkeypatch.setenv('RAG_XLSX_NATIVE_ROWS', '1')
    result = XLSXLoader().load(path, 'synthetic')
    assert result.status == 'parsed'
    assert len(result.blocks) == 2
    assert result.blocks[1].location['native_xlsx_row']['cells'][1]['value'] == 0
