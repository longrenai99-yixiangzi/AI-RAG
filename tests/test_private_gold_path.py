from pathlib import Path

from app.private_gold_path import private_gold_path


def test_gold_path_uses_local_private_configuration(tmp_path, monkeypatch):
    default = Path('default.yaml')
    monkeypatch.delenv('RAG_PRIVATE_GOLD_QUESTIONS', raising=False)
    assert private_gold_path(default) == default
    monkeypatch.setenv('RAG_PRIVATE_GOLD_QUESTIONS', str(tmp_path / 'private.yaml'))
    assert private_gold_path(default) == tmp_path / 'private.yaml'


def test_different_question_sets_use_distinct_environment_variables(tmp_path, monkeypatch):
    monkeypatch.setenv('RAG_PRIVATE_BUSINESS_QUESTIONS', str(tmp_path / 'business.yaml'))
    monkeypatch.setenv('RAG_PRIVATE_RETRIEVAL_QUESTIONS', str(tmp_path / 'retrieval.yaml'))
    assert private_gold_path(Path('default'), env='RAG_PRIVATE_BUSINESS_QUESTIONS') == tmp_path / 'business.yaml'
    assert private_gold_path(Path('default'), env='RAG_PRIVATE_RETRIEVAL_QUESTIONS') == tmp_path / 'retrieval.yaml'
