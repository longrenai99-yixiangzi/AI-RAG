"""Resolve a private evaluation set without including business questions in source."""
import os
from pathlib import Path


def private_gold_path(default: Path, *, env: str = 'RAG_PRIVATE_GOLD_QUESTIONS') -> Path:
    value = os.environ.get(env)
    return Path(value) if value else default
