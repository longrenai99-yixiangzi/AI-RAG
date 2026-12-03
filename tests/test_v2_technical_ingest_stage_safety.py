import hashlib
import json
import sqlite3

import numpy as np
import pytest

from rag_v2 import ingest_tech_md_zip as module


def staged_data(tmp_path, *, rows=1):
    db = tmp_path / 'synthetic.sqlite'
    conn = sqlite3.connect(db)
    try:
        conn.execute('CREATE TABLE documents (source_id TEXT PRIMARY KEY)')
        conn.execute('CREATE TABLE chunks (row_idx INTEGER PRIMARY KEY)')
        conn.executemany('INSERT INTO chunks VALUES (?)', [(0,), (1,)])
        conn.commit()
    finally:
        conn.close()
    vectors = tmp_path / 'vectors.npy'
    np.save(vectors, np.zeros((2, 4), dtype=np.float16))
    stage = tmp_path / 'stage'; stage.mkdir()
    (stage / 'staged_docs.jsonl').write_text(json.dumps({'source_id': 'new'}) + '\n', encoding='utf-8')
    (stage / 'staged_chunks.jsonl').write_text(json.dumps({'source_id': 'new'}) + '\n', encoding='utf-8')
    np.save(stage / 'staged_vecs.f16.npy', np.zeros((rows, 4), dtype=np.float16))
    return db, vectors, stage


def test_vector_stage_failure_does_not_commit_database(tmp_path, monkeypatch):
    db, vectors, stage = staged_data(tmp_path)
    before = hashlib.sha256(vectors.read_bytes()).hexdigest()
    def fail(*args, **kwargs):
        raise OSError('synthetic write failure')
    monkeypatch.setattr(module.np, 'save', fail)
    with pytest.raises(OSError, match='synthetic write failure'):
        module.commit(db, vectors, stage)
    conn = sqlite3.connect(db)
    try:
        assert conn.execute('SELECT COUNT(*) FROM chunks').fetchone()[0] == 2
        assert conn.execute('SELECT COUNT(*) FROM documents').fetchone()[0] == 0
    finally:
        conn.close()
    assert hashlib.sha256(vectors.read_bytes()).hexdigest() == before


def test_mismatched_staged_rows_fail_before_database_write(tmp_path):
    db, vectors, stage = staged_data(tmp_path, rows=0)
    with pytest.raises(ValueError, match='count mismatch'):
        module.commit(db, vectors, stage)
    conn = sqlite3.connect(db)
    try:
        assert conn.execute('SELECT COUNT(*) FROM chunks').fetchone()[0] == 2
    finally:
        conn.close()
