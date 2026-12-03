import hashlib
import json

import numpy as np
import pytest

from app.retrieval.body_admissions import append_bodies
from app.retrieval.named_source_scope import path_key


def make_bundle(tmp_path, vector):
    folder = tmp_path / 'candidate'
    folder.mkdir()
    note, source = tmp_path / 'note.md', tmp_path / 'body.md'
    note.write_text('synthetic note', encoding='utf-8')
    source.write_text('synthetic body', encoding='utf-8')
    sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    contract = 'BGE_M3_1024_FULL_TEXT_NO_HEADING_V1'
    body = {'source_id': 'S1', 'document_id': 'D1', 'source_path': str(source), 'source_version': sha(source)}
    row = {**body, 'evidence_id': 'E1', 'text': 'synthetic body', 'encoding_contract': contract,
           'encoding_input_sha256': hashlib.sha256(b'synthetic body').hexdigest(), 'location': {'encoding_token_count': 2}}
    binding = {'note_source_id': 'N1', 'body_source_id': 'S1', 'note_path': str(note), 'note_version': sha(note),
               'linked_path': str(source), 'linked_version': sha(source), 'body_path': str(source), 'body_version': sha(source)}
    payload = {'records.json': [row], 'documents.json': [body], 'parents.json': {},
               'source_receipts.json': [{**body, 'cards': ['N1']}], 'held.json': [], 'bindings.json': [binding]}
    for name, value in payload.items():
        (folder / name).write_text(json.dumps(value), encoding='utf-8')
    np.save(folder / 'vectors.npy', vector)
    files = [*payload, 'vectors.npy']
    (folder / 'manifest.json').write_text(json.dumps({'base_candidate_hash': 'base', 'embedding_model_digest': 'model',
        'encoding_contract': contract, 'artifact_sha256': {name: sha(folder / name) for name in files}}), encoding='utf-8')
    note_record = {'source_id': 'N1', 'source_path': str(note), 'source_version': sha(note), 'evidence_id': 'N-EVIDENCE'}
    return folder, note_record, path_key(note)


def test_valid_new_body_is_bound_after_all_checks(tmp_path):
    vector = np.zeros((1, 1024), dtype=np.float32); vector[0, 0] = 1
    folder, note, reference = make_bundle(tmp_path, vector)
    records, documents = [note], {}
    matrix, parents, bindings, summary = append_bodies(folder, 'base', 'model', records, vector.copy(), documents, {reference})
    assert matrix.shape == (2, 1024) and len(records) == 2 and 'D1' in documents
    assert not parents and set(bindings) == {'N1'} and summary['added_sources'] == 1


def test_invalid_vectors_do_not_modify_candidate(tmp_path):
    folder, note, reference = make_bundle(tmp_path, np.ones((1, 2), dtype=np.float32))
    records, documents = [note], {}
    with pytest.raises(ValueError, match='Body vector alignment differs'):
        append_bodies(folder, 'base', 'model', records, np.zeros((1, 1024)), documents, {reference})
    assert records == [note] and documents == {}


def test_invalid_base_vectors_do_not_modify_candidate(tmp_path):
    vector = np.zeros((1, 1024), dtype=np.float32); vector[0, 0] = 1
    folder, note, reference = make_bundle(tmp_path, vector)
    records, documents = [note], {}
    with pytest.raises(ValueError):
        append_bodies(folder, 'base', 'model', records, np.zeros((1, 2)), documents, {reference})
    assert records == [note] and documents == {}
