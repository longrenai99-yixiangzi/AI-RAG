import json
import sqlite3

import pytest

from rag_v2.sync_metadata_patch import apply_patch, export_patch


def database(path, *, fail_update=False):
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE documents (source_id TEXT PRIMARY KEY, display_name TEXT)')
        conn.execute("INSERT INTO documents VALUES ('synthetic', 'before')")
        if fail_update:
            conn.execute("CREATE TRIGGER stop_update BEFORE UPDATE ON documents BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")


def test_export_refuses_existing_file(tmp_path):
    db = tmp_path / 'data.sqlite'; database(db)
    patch = tmp_path / 'patch.json'; patch.write_text('keep', encoding='utf-8')
    with pytest.raises(FileExistsError):
        export_patch(db, patch)
    assert patch.read_text(encoding='utf-8') == 'keep'


def test_invalid_record_leaves_schema_and_data_unchanged(tmp_path):
    db = tmp_path / 'data.sqlite'; database(db)
    patch = tmp_path / 'patch.json'; patch.write_text(json.dumps([{'source_id': 'synthetic'}]), encoding='utf-8')
    with pytest.raises(ValueError, match='Invalid metadata'):
        apply_patch(db, patch)
    with sqlite3.connect(db) as conn:
        assert [r[1] for r in conn.execute('PRAGMA table_info(documents)')] == ['source_id', 'display_name']
        assert conn.execute('SELECT display_name FROM documents').fetchone()[0] == 'before'


def test_failed_update_rolls_back_schema_and_data(tmp_path):
    db = tmp_path / 'data.sqlite'; database(db, fail_update=True)
    patch = tmp_path / 'patch.json'; patch.write_text(json.dumps([{'source_id': 'synthetic', 'asset_scope': 'demo'}]), encoding='utf-8')
    with pytest.raises(sqlite3.IntegrityError):
        apply_patch(db, patch)
    with sqlite3.connect(db) as conn:
        assert [r[1] for r in conn.execute('PRAGMA table_info(documents)')] == ['source_id', 'display_name']
        assert conn.execute('SELECT display_name FROM documents').fetchone()[0] == 'before'


def test_valid_patch_remains_idempotent(tmp_path):
    db = tmp_path / 'data.sqlite'; database(db)
    patch = tmp_path / 'patch.json'; patch.write_text(json.dumps([{'source_id': 'synthetic', 'asset_scope': 'demo'}]), encoding='utf-8')
    apply_patch(db, patch)
    apply_patch(db, patch)
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT asset_scope FROM documents').fetchone()[0] == 'demo'
