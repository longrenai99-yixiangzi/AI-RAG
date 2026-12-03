@echo off
cd /d "%~dp0\.."
".\.venv-gpu\Scripts\python.exe" -m uvicorn rag_v2.server:app --host 127.0.0.1 --port 8899 --no-proxy-headers
