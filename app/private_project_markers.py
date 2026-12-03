"""Read project-specific strings from an optional local configuration."""
from functools import lru_cache
import json
import os
from pathlib import Path


@lru_cache(maxsize=4)
def _load(path: str) -> dict[str, str]:
    values = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(values, dict) or any(not isinstance(k, str) or not isinstance(v, str) or not v or '\x00' in v for k, v in values.items()):
        raise ValueError('Invalid private project marker configuration')
    return values


def project_marker(key: str, *, fallback: str | None = None) -> str:
    path = os.environ.get('RAG_PRIVATE_PROJECT_MARKERS')
    if not path:
        return fallback if fallback is not None else '\x00PRIVATE_PROJECT_MARKER_' + key + '\x00'
    values = _load(path)
    if key not in values:
        raise ValueError('Missing private project marker')
    return values[key]


def required_project_marker(key: str) -> str:
    if not os.environ.get('RAG_PRIVATE_PROJECT_MARKERS'):
        raise RuntimeError('RAG_PRIVATE_PROJECT_MARKERS is required')
    return project_marker(key)
