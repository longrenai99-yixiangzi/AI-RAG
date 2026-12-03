import hashlib
import json
from zipfile import ZipFile

import pytest

from app.trial import reviewed_evidence_recovery as recovery


def test_historical_override_requires_matching_plan_and_question(tmp_path, monkeypatch):
    rows = [{'id': f'R{i:02}', 'question': f'合成问题{i}'} for i in range(1, 24)]
    plan = tmp_path / 'plan.jsonl'
    plan.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows), encoding='utf-8')
    monkeypatch.setattr(recovery, 'MANIFEST_PATH', plan)
    monkeypatch.delenv('RAG_R22_OVERRIDE_PATH', raising=False)
    with pytest.raises(ValueError, match='RAG_R22_OVERRIDE_PATH'):
        recovery.plan()
    override = tmp_path / 'override.json'
    payload = {'expected_plan_sha256': hashlib.sha256(plan.read_bytes()).hexdigest(), 'row': rows[21]}
    override.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setenv('RAG_R22_OVERRIDE_PATH', str(override))
    assert len(recovery.plan()) == 23
    payload['row'] = {**rows[21], 'question': '不同问题'}
    override.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    with pytest.raises(ValueError, match='preserve the question'):
        recovery.plan()


def test_private_expert_marker_is_checked_against_original(tmp_path, monkeypatch):
    markers = tmp_path / 'markers.json'
    markers.write_text(json.dumps({'m0192': '合成人名'}, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setenv('RAG_PRIVATE_PROJECT_MARKERS', str(markers))
    monkeypatch.setenv('RAG_PRIVATE_PROJECT_MARKERS_SHA256', hashlib.sha256(markers.read_bytes()).hexdigest())
    source = tmp_path / 'synthetic.docx'
    with ZipFile(source, 'w') as archive:
        archive.writestr('word/document.xml', '合成人名')
    row = {'id': 'R03', 'reader': 'none', 'original': str(source), 'read_path': str(source),
           'version': hashlib.sha256(source.read_bytes()).hexdigest()}
    with pytest.raises(ValueError, match='Expert name found'):
        recovery.checked_units(row)
