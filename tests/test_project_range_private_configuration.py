import hashlib
import json

import pytest

from app.retrieval import project_range_rules as rules


def test_project_ranges_use_private_configuration_and_validate_sources(tmp_path, monkeypatch):
    source = tmp_path / "source.txt"
    source.write_text("synthetic evidence", encoding="utf-8")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest = tmp_path / "ranges.json"
    manifest.write_text(json.dumps({
        "candidate_hash": "test-candidate",
        "rows": [{"family": "sample", "scope": "1标段", "path": str(source), "version": digest}],
    }), encoding="utf-8")
    config = tmp_path / "families.json"
    config.write_text(json.dumps({
        "families": {"sample": ["示例项目", "示例项目"], "period": ["另一项目", "另一项目"]},
        "contract_sheet": "合成表",
        "contract_project_marker": "示例项目一标段",
        "period_family": "period",
        "special_period_segment": {"pattern": "特殊区段|999\\s*m", "label": "特殊区段"},
        "contract_binding": {"family": "sample", "scope": "1标段", "lookup_scope": "contract_row", "row": 16, "coordinate": "C16"},
    }, ensure_ascii=False), encoding="utf-8")

    original_families = rules.FAMILIES.copy()
    original_sources = rules.SOURCES.copy()
    original_contract = rules.CONTRACT_SCOPE.copy()
    try:
        monkeypatch.delenv("RAG_PROJECT_FAMILIES_FILE", raising=False)
        with pytest.raises(ValueError, match="configuration is required"):
            rules.configure(manifest, "test-candidate")

        monkeypatch.setenv("RAG_PROJECT_FAMILIES_FILE", str(config))
        rules.configure(manifest, "test-candidate")
        row = {"source_path": str(source), "source_version": digest}
        kept, audit = rules.filter_rows("示例项目一标段资料", [row])
        assert kept == [row]
        assert audit["decision"] == "MATCHED_PROJECT_RANGE"

        source.write_text("changed", encoding="utf-8")
        with pytest.raises(ValueError, match="source version mismatch"):
            rules.configure(manifest, "test-candidate")
    finally:
        rules.FAMILIES.clear()
        rules.FAMILIES.update(original_families)
        rules.SOURCES.clear()
        rules.SOURCES.update(original_sources)
        rules.CONTRACT_SCOPE.clear()
        rules.CONTRACT_SCOPE.update(original_contract)


def test_period_segment_and_contract_row_remain_explicit(tmp_path, monkeypatch):
    monkeypatch.setattr(rules, 'FAMILIES', {'period': ['演示项目', '演示项目'], 'bid': ['另一项目', '另一项目']})
    monkeypatch.setattr(rules, 'CONTRACT_SCOPE', {
        'period_family': 'period', 'special_period_segment': {'pattern': '特殊区段|999\\s*m', 'label': '特殊区段'},
        'contract_sheet': '合成表', 'contract_project_marker': '另一项目一标段',
        'contract_binding': {'family': 'bid', 'scope': '1标段', 'lookup_scope': 'contract_row', 'row': 7, 'coordinate': 'B7'},
    })
    assert rules.request_scope('演示项目999m区段') == ('period', {'特殊区段'})
    path = tmp_path / 'synthetic.xlsx'
    pair = (rules.path_key(path), 'version')
    monkeypatch.setattr(rules, 'SOURCES', {('bid', 'contract_row'): {pair}})
    row = {'source_path': str(path), 'source_version': 'version', 'location': {'native_xlsx_row': {
        'sheet_name': '合成表', 'row': 7, 'cells': [{'coordinate': 'B7', 'value': '另一项目一标段'}]}}}
    assert rules.is_scoped(row, 'bid', '1标段')
    row['location']['native_xlsx_row']['row'] = 8
    assert not rules.is_scoped(row, 'bid', '1标段')
