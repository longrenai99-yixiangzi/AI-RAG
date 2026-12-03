import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_python_launcher_requires_explicit_access_directory(monkeypatch):
    monkeypatch.delenv('RAG_ACCESS_HOME', raising=False)
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/run_persistent_service.py'), 'knowledge'],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode != 0 and 'RAG_ACCESS_HOME' in result.stderr


@pytest.mark.skipif(os.name != 'nt' or not shutil.which('powershell'), reason='Windows PowerShell launcher')
def test_powershell_launcher_requires_explicit_access_directory(monkeypatch):
    monkeypatch.delenv('RAG_ACCESS_HOME', raising=False)
    result = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                             str(ROOT / 'scripts/run_persistent_access.ps1'), '-Role', 'knowledge'],
                            capture_output=True, timeout=10)
    assert result.returncode != 0 and b'RAG_ACCESS_HOME' in result.stderr
