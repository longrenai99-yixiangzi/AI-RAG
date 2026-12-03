from dataclasses import replace
import sqlite3

import pytest

from rag_v2 import config
from rag_v2.store import AppStore


def test_new_database_requires_explicit_initial_passwords(tmp_path, monkeypatch):
    monkeypatch.setattr(config, '_user_environment_value', lambda name: None)
    monkeypatch.delenv('RAG_V2_ADMIN_PASSWORD', raising=False)
    monkeypatch.delenv('RAG_V2_USER_PASSWORD', raising=False)
    monkeypatch.setenv('RAG_API_KEY', 'LOCAL_TEST_ONLY')
    settings = config.Settings.load(data_dir=tmp_path)
    with pytest.raises(RuntimeError, match='passwords must be configured'):
        AppStore(settings)
    with sqlite3.connect(settings.app_db_path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM users').fetchone()[0] == 0


def test_existing_users_do_not_need_bootstrap_passwords(tmp_path, monkeypatch):
    monkeypatch.setattr(config, '_user_environment_value', lambda name: None)
    monkeypatch.setenv('RAG_API_KEY', 'LOCAL_TEST_ONLY')
    settings = config.Settings.load(data_dir=tmp_path)
    provisioned = replace(settings, admin_default_password='synthetic-admin', user_default_password='synthetic-user')
    AppStore(provisioned)
    existing = replace(settings, admin_default_password='', user_default_password='')
    AppStore(existing)
    with sqlite3.connect(existing.app_db_path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM users').fetchone()[0] == 2
