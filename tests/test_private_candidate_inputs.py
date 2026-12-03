import json

import pytest

from app.private_candidate_inputs import load_candidate_inputs


def test_private_candidate_inputs_keep_existing_mapping(tmp_path, monkeypatch):
    path = tmp_path / 'config.json'
    data = {'SELECTED': ['demo'], 'SECTION_OVERRIDES': {'demo': 'section'}}
    path.write_text(json.dumps(data), encoding='utf-8')
    monkeypatch.setenv('TEST_PRIVATE_CANDIDATES', str(path))
    assert load_candidate_inputs('TEST_PRIVATE_CANDIDATES', tuple(data)) == data


def test_missing_private_candidate_inputs_fail(monkeypatch):
    monkeypatch.delenv('TEST_PRIVATE_CANDIDATES', raising=False)
    with pytest.raises(RuntimeError, match='TEST_PRIVATE_CANDIDATES'):
        load_candidate_inputs('TEST_PRIVATE_CANDIDATES', ('SELECTED',))
