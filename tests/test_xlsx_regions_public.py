import hashlib

import pytest
from openpyxl import Workbook

from app.ingestion.xlsx_regions import extract_xlsx_regions


def test_region_read_checks_source_version_and_preserves_zero(tmp_path):
    path = tmp_path / 'synthetic.xlsx'
    book = Workbook()
    sheet = book.active
    sheet.title = '示例'
    sheet.append(['名称', '数量'])
    sheet.append(['设备', 0])
    book.save(path)
    book.close()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    spec = [{'sheet_name': '示例', 'range': 'A1:B2', 'header_rows': [1]}]
    result = extract_xlsx_regions(path, digest, spec)
    assert result['table_rows'][0]['cells'][1]['value'] == 0
    with pytest.raises(ValueError, match='Source version changed'):
        extract_xlsx_regions(path, '0' * 64, spec)
