from types import ModuleType, SimpleNamespace
import json
import sqlite3
import sys

import numpy as np

import pytest

from rag_v2.export_from_r25 import export_corpus


def test_export_refuses_existing_directory_before_reading_or_writing(tmp_path):
    existing = tmp_path / 'data'
    existing.mkdir()
    original = existing / 'corpus.sqlite'
    original.write_bytes(b'existing-data')
    settings = SimpleNamespace(data_dir=existing, ensure_dirs=lambda: pytest.fail('must fail before initialization'))
    with pytest.raises(FileExistsError):
        export_corpus(settings)
    assert original.read_bytes() == b'existing-data'


def test_export_writes_a_new_complete_pair_with_synthetic_inputs(tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    prepared = repo / 'evaluation/platform_490_quality_20261024/candidate_compatibility_01/platform_trial_01/prepared.json'
    prepared.parent.mkdir(parents=True)
    prepared.write_text(json.dumps({'candidate_hash': 'synthetic'}), encoding='utf-8')
    scopes = repo / 'evaluation/platform_closeout_20261022/source_scopes.json'
    scopes.parent.mkdir(parents=True)
    scopes.write_text('[]', encoding='utf-8')
    class Candidate:
        def __init__(self, *args, **kwargs):
            self.records = [{'evidence_id': 'E1', 'source_id': 'S1', 'document_id': 'D1', 'source_path': 'synthetic/demo.md', 'file_name': 'demo.md', 'text': '合成正文'}]
            self.vectors = [np.ones(1024, dtype=np.float32)]
            self.quality_exclusions = set()
            self.reference_only = set()
            self.encoding_parents = {}
            self.documents = {}
            self.candidate_hash = 'synthetic'

    retrieval = ModuleType('app.retrieval')
    retrieval.__path__ = []
    modules = {
        'institution_canonical': SimpleNamespace(MANIFEST_PATH=None),
        'project_range_rules': SimpleNamespace(configure=lambda *_: None),
        'work_summary_dedup': SimpleNamespace(MANIFEST_PATH=None),
        'named_source_scope': SimpleNamespace(path_key=lambda value: value),
        'unified_candidate': SimpleNamespace(UnifiedCandidate=Candidate),
    }
    monkeypatch.setitem(sys.modules, 'app.retrieval', retrieval)
    for name, module in modules.items():
        setattr(retrieval, name, module)
        monkeypatch.setitem(sys.modules, 'app.retrieval.' + name, module)
    directory = tmp_path / 'new-export'
    settings = SimpleNamespace(data_dir=directory, repo_root=repo, corpus_db_path=directory / 'corpus.sqlite', embeddings_path=directory / 'embeddings.f16.npy', export_manifest_path=directory / 'export_manifest.json', ensure_dirs=lambda: None)
    result = export_corpus(settings)
    assert result['chunks'] == 1
    assert np.load(settings.embeddings_path).shape == (1, 1024)
    with sqlite3.connect(settings.corpus_db_path) as connection:
        assert connection.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert connection.execute('SELECT count(*) FROM chunks').fetchone() == (1,)
    assert not list(directory.glob('*.tmp'))
    before = settings.corpus_db_path.read_bytes()
    with pytest.raises(FileExistsError):
        export_corpus(settings)
    assert settings.corpus_db_path.read_bytes() == before
