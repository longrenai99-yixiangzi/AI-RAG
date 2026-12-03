"""Resolve explicitly configured local paths for administrative V2 scripts."""
import os
from pathlib import Path


def configured_path(name: str) -> Path:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f'{name} must point to the approved local input')
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f'{name} must be an absolute path')
    return path
