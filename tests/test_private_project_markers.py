import json
import hashlib

import pytest

from app.private_project_markers import project_marker, required_project_marker


def test_missing_project_marker_is_not_an_empty_match(monkeypatch):
    monkeypatch.delenv('RAG_PRIVATE_PROJECT_MARKERS', raising=False)
    assert project_marker('missing') not in '合成业务内容'
    assert project_marker('missing', fallback='目标项目') == '目标项目'
    with pytest.raises(RuntimeError, match='RAG_PRIVATE_PROJECT_MARKERS'):
        required_project_marker('missing')


def test_project_marker_requires_complete_config(tmp_path, monkeypatch):
    path = tmp_path / 'markers.json'
    path.write_text(json.dumps({'sample': '合成标记'}, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setenv('RAG_PRIVATE_PROJECT_MARKERS', str(path))
    monkeypatch.setenv('RAG_PRIVATE_PROJECT_MARKERS_SHA256', hashlib.sha256(path.read_bytes()).hexdigest())
    assert project_marker('sample') == '合成标记'
    with pytest.raises(ValueError, match='Missing private project marker'):
        project_marker('missing')


def test_marker_config_requires_an_approved_hash(tmp_path, monkeypatch):
    path = tmp_path / 'markers.json'
    path.write_text('{"sample":"synthetic"}', encoding='utf-8')
    monkeypatch.setenv('RAG_PRIVATE_PROJECT_MARKERS', str(path))
    monkeypatch.delenv('RAG_PRIVATE_PROJECT_MARKERS_SHA256', raising=False)
    with pytest.raises(RuntimeError, match='RAG_PRIVATE_PROJECT_MARKERS_SHA256'):
        required_project_marker('sample')
    monkeypatch.setenv('RAG_PRIVATE_PROJECT_MARKERS_SHA256', '0' * 64)
    with pytest.raises(ValueError, match='configuration changed'):
        required_project_marker('sample')
