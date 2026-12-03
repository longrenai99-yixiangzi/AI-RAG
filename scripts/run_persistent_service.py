"""Windows scheduled-task entry; never depends on Codex process lifetime."""
import os,subprocess,sys,traceback
from pathlib import Path
repo=Path(__file__).resolve().parents[1]
access_home=os.environ.get('RAG_ACCESS_HOME')
if not access_home or not Path(access_home).is_absolute() or not Path(access_home).is_dir():
    raise RuntimeError('RAG_ACCESS_HOME must point to an existing absolute local access directory')
home=Path(access_home)
if len(sys.argv)!=2 or sys.argv[1] not in {'knowledge','viewer','tls'}:
    raise ValueError('Unknown persistent service role')
role=sys.argv[1]
commands={
 'knowledge':[repo/'.venv-gpu/Scripts/python.exe','-m','uvicorn','app.trial.candidate_platform:trial_app','--factory','--host','127.0.0.1','--port','8898','--workers','1','--no-proxy-headers'],
 'viewer':[repo/'.venv/Scripts/python.exe','-m','uvicorn','app.trial.lan_access:app','--host','127.0.0.1','--port','8890','--workers','1','--no-proxy-headers','--no-access-log'],
 'tls':[home/'caddy.exe','run','--config',home/'Caddyfile','--adapter','caddyfile'],
}
try:
    with (home/(role+'.stdout.log')).open('ab') as out,(home/(role+'.stderr.log')).open('ab') as err:
        result=subprocess.run([str(x) for x in commands[role]],cwd=repo,stdout=out,stderr=err,creationflags=subprocess.CREATE_NO_WINDOW)
    sys.exit(result.returncode)
except Exception:
    (home/(role+'.launcher_error.log')).write_text(traceback.format_exc(),encoding='utf-8')
    sys.exit(1)
