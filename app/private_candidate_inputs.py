"""Load business-specific candidate selectors from a private file."""
import json
import os
from pathlib import Path


def load_candidate_inputs(env: str, keys: tuple[str, ...]) -> dict:
    path = os.environ.get(env)
    if not path:
        raise RuntimeError(f'{env} must point to private candidate inputs')
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(data, dict) or set(data) != set(keys):
        raise ValueError('Invalid private candidate inputs')
    if not isinstance(data.get('SELECTED'), list) or not data['SELECTED'] or any(not isinstance(x, str) or not x for x in data['SELECTED']):
        raise ValueError('Invalid candidate selection')
    for key in set(keys) - {'SELECTED'}:
        if not isinstance(data[key], dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in data[key].items()):
            raise ValueError('Invalid private candidate mapping')
    return data
