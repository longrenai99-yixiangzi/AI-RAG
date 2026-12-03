"""Read project-specific strings from an optional local configuration."""
from functools import lru_cache
import hashlib
import hmac
import json
import os
from pathlib import Path


@lru_cache(maxsize=4)
def _load(path: str, expected: str) -> dict[str, str]:
    content = Path(path).read_bytes()
    if not hmac.compare_digest(hashlib.sha256(content).hexdigest(), expected):
        raise ValueError('Private project marker configuration changed')
    values = json.loads(content.decode('utf-8'))
    if not isinstance(values, dict) or any(not isinstance(k, str) or not isinstance(v, str) or not v or '\x00' in v for k, v in values.items()):
        raise ValueError('Invalid private project marker configuration')
    return values


def project_marker(key: str, *, fallback: str | None = None) -> str:
    path = os.environ.get('RAG_PRIVATE_PROJECT_MARKERS')
    if not path:
        return fallback if fallback is not None else '\x00PRIVATE_PROJECT_MARKER_' + key + '\x00'
    expected = os.environ.get('RAG_PRIVATE_PROJECT_MARKERS_SHA256', '').lower()
    if len(expected) != 64 or any(char not in '0123456789abcdef' for char in expected):
        raise RuntimeError('RAG_PRIVATE_PROJECT_MARKERS_SHA256 must contain the approved file hash')
    values = _load(path, expected)
    if key not in values:
        raise ValueError('Missing private project marker')
    return values[key]


def required_project_marker(key: str) -> str:
    if not os.environ.get('RAG_PRIVATE_PROJECT_MARKERS'):
        raise RuntimeError('RAG_PRIVATE_PROJECT_MARKERS is required')
    return project_marker(key)
