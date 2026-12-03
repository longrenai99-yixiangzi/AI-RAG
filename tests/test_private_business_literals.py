import hashlib
import json

import pytest

from app.private_business_literals import business_text


def test_business_text_requires_configuration(monkeypatch):
    monkeypatch.delenv('RAG_BUSINESS_GOLD_TEXTS', raising=False)
    with pytest.raises(RuntimeError, match='RAG_BUSINESS_GOLD_TEXTS'):
        business_text('key')


def test_business_text_uses_private_configuration(tmp_path, monkeypatch):
    path = tmp_path / 'texts.json'
    key = hashlib.sha256(b'example').hexdigest()
    path.write_text(json.dumps({key: 'example'}), encoding='utf-8')
    monkeypatch.setenv('RAG_BUSINESS_GOLD_TEXTS', str(path))
    assert business_text(key) == 'example'
    with pytest.raises(ValueError, match='Missing private'):
        business_text('unknown')


def test_business_text_rejects_modified_content(tmp_path, monkeypatch):
    path = tmp_path / 'altered.json'
    path.write_text(json.dumps({hashlib.sha256(b'original').hexdigest(): 'changed'}), encoding='utf-8')
    monkeypatch.setenv('RAG_BUSINESS_GOLD_TEXTS', str(path))
    with pytest.raises(ValueError, match='integrity'):
        business_text(hashlib.sha256(b'original').hexdigest())
