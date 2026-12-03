import hashlib
import json

import numpy as np
import pytest

from app.ingestion import pdf_text_recovery
from app.retrieval.clean_text_overlay import apply_text_cleanup


def test_cleanup_checks_loaded_and_current_private_profile(tmp_path, monkeypatch):
    profile = tmp_path / 'profile.json'
    profile.write_text('{}', encoding='utf-8')
    digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(pdf_text_recovery, 'PROFILE_PATH', profile)
    monkeypatch.setattr(pdf_text_recovery, 'PROFILE_SHA256', digest(profile))
    monkeypatch.setattr(pdf_text_recovery, 'PROFILES', {})
    folder = tmp_path / 'candidate'; folder.mkdir()
    (folder / 'records.json').write_text('[]', encoding='utf-8')
    np.save(folder / 'vectors.npy', np.zeros((0, 1024), dtype=np.float32))
    manifest = {'base_candidate_hash': 'base', 'embedding_model_digest': 'model', 'profile_sha256': digest(profile),
                'artifact_sha256': {name: digest(folder / name) for name in ('records.json', 'vectors.npy')}}
    (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    original = np.zeros((0, 1024), dtype=np.float32)
    assert apply_text_cleanup(folder, 'base', 'model', [], [], original)[0].shape == (0, 1024)
    profile.write_text('{"changed": true}', encoding='utf-8')
    with pytest.raises(ValueError, match='Text cleanup profile changed'):
        apply_text_cleanup(folder, 'base', 'model', [], [], original)
