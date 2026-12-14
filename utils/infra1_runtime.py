"""Versioned infrastructure controls; never used by skill generation."""
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILE = 'infra1_edits'
OLD_PROFILE = 'infra1'

def revision():
    return os.environ.get('RGKP_INFRA_REVISION','legacy')

def permission_mode():
    return 'acceptEdits' if revision() == PROFILE else 'dontAsk'

def cohort_path():
    return ROOT/'results'/revision()/'development_cohort_lock.json'
# Noninteractive scoped allow rules, not bypassPermissions. Running interpreters and
# package scripts is still code execution: only use disposable isolated containers.
COMMANDS = ('pwd','ls','cat','head','tail','find','grep','rg','sed','awk','sort','uniq','wc','cut','tr','xargs','echo','printf','test','mkdir','touch','cp','mv','chmod','diff','which','command','cd','git status','git diff','git log','git show','git rev-parse','git ls-files','git add','python','python3','pip','pip3','pytest','node','npm','npx','pnpm','yarn','corepack','go','cargo','rustc','rustup','bun','zig','make','cmake','ninja','bash -n','kustomize','shellcheck','clojure','java','mvn','gradle','dotnet','gcc','g++','tsc')
ALLOWED = 'Read,Edit,Write,Glob,Grep,' + ','.join(f'Bash({c} *)' for c in COMMANDS)

def active():
    v=os.environ.get('RGKP_INFRA_REVISION','legacy')
    if v not in ('legacy', OLD_PROFILE, PROFILE): raise RuntimeError('Unknown RGKP_INFRA_REVISION')
    return v != 'legacy'

def manifest_path(): return ROOT/'configs'/('infra1_edits_images.json' if revision()==PROFILE else 'infra1_images.json')

def image_record(task):
    if not active(): return None
    p=manifest_path()
    if not p.exists(): raise RuntimeError('Run infra1_prepare.py before using infra1')
    row=json.loads(p.read_text()).get('tasks',{}).get(task['instance_id'])
    if not row or row.get('state')!='ready' or row['commit']!=task['repo_commit'] or row['base_image']!=task['docker_image']:
        raise RuntimeError('infra1 image not ready for '+task['instance_id'])
    return row

def assert_agent_ready(environment):
    if not active(): return
    if revision() == OLD_PROFILE:
        raise RuntimeError('Old infra1 is archived for development; set RGKP_INFRA_REVISION=infra1_edits or restore backup')
    row=image_record(environment.task)
    if revision() == PROFILE:
        lock=json.loads(cohort_path().read_text())
        if lock.get('revision')!=PROFILE or lock.get('formal_evaluation_approved') is not False or lock.get('manifest_sha256')!=hashlib.sha256(manifest_path().read_bytes()).hexdigest():
            raise RuntimeError('Invalid new development lock')
        entry=lock.get('eligible',{}).get(environment.task['task_id'])
        if not entry or entry.get('provenance')!=provenance(environment.task) or entry.get('image_id')!=environment.image_id or entry.get('commit')!=environment.task['repo_commit'] or entry.get('task_sha256')!=hashlib.sha256((ROOT/environment.task['task_file']).read_bytes()).hexdigest():
            raise RuntimeError('Task not in new frozen development cohort')
    if row.get('sanity_status') not in ('pass','fail'):
        raise RuntimeError('Pristine verifier sanity not cleared for '+environment.task['instance_id'])
    if row['image_id'] != environment.image_id: raise RuntimeError('infra1 image mismatch')
    if row.get('sanity_provenance') != provenance(environment.task):
        raise RuntimeError('Preflight provenance changed; rerun sanity with --retry')
    if os.environ.get('RGKP_INFRA1_ALLOW_AGENT')!='1':
        raise RuntimeError('Explicit infra1 Agent opt-in required; use isolated, restricted-budget project key')

def provenance(task):
    if not active(): return {}
    from evaluation_private.evaluator import get_config, get_verifier
    v=get_verifier(task)
    files=[v]+sorted(p for p in v.parent.glob('*.py') if not p.name.startswith('test_'))
    digest=lambda b:hashlib.sha256(b).hexdigest()
    return {'infra_revision':revision(),**({'permission_mode':permission_mode()} if revision()==PROFILE else {}),'permission_sha256':digest((permission_mode()+'\n'+ALLOWED).encode() if revision()==PROFILE else ALLOWED.encode()),'evaluation_config_sha256':digest(json.dumps(get_config(task),sort_keys=True).encode()),'verifier_sha256':{p.name:digest(p.read_bytes()) for p in files},'infrastructure_sha256':{p:digest((ROOT/p).read_bytes()) for p in ('docker/environment.py','agents/claude_agent.py','evaluation_private/evaluator.py','utils/infra1_runtime.py')}}
