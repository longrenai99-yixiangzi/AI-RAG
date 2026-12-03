"""Load private text used by historical business-specific workflows."""
from functools import lru_cache
from collections.abc import Sequence
import hashlib
import json
import os
from pathlib import Path


@lru_cache(maxsize=4)
def _load(path: str) -> dict[str, str]:
    values = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(values, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in values.items()):
        raise ValueError('Invalid private business text configuration')
    if any(hashlib.sha256(value.encode('utf-8')).hexdigest() != key for key, value in values.items()):
        raise ValueError('Private business text integrity check failed')
    return values


def business_text(key: str) -> str:
    path = os.environ.get('RAG_BUSINESS_GOLD_TEXTS')
    if not path:
        raise RuntimeError('RAG_BUSINESS_GOLD_TEXTS must point to private business text configuration')
    values = _load(path)
    if key not in values:
        raise ValueError('Missing private business text entry')
    return values[key]


def optional_business_marker(key: str) -> str:
    return business_text(key) if os.environ.get('RAG_BUSINESS_GOLD_TEXTS') else '\x00PRIVATE_CONFIGURATION_REQUIRED\x00'


class PrivateCases(Sequence):
    def __init__(self, loader):
        self._loader = loader

    def __len__(self):
        return len(self._loader())

    def __getitem__(self, index):
        return self._loader()[index]
