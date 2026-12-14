#!/usr/bin/env python3
"""GPT-5.4 generation-only adapter for the unmodified Frozen RGKP V1.1.
Run from the local project with its virtualenv. No benchmark verifier is invoked.
The original core and launcher remain unchanged; source admission,
child-process dispatch and auxiliary model routing are adapted in memory. Embedded dirty repos are blocked.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SELF = Path(__file__).resolve()
CORE_SHA = '74e9be5c9fffaa7fccee04bf55eacf8b349335c168db7937b231b166fb5754b8'
MODEL = 'gpt-5.4-2026-03-05'
CONFIG = ROOT / 'configs/models_gpt54_local_frozen11.yaml'
IMAGES = ROOT / 'configs/gpt54_images_local_frozen11.json'
CORE = ROOT / 'rgkp/v5_unified_core_frozen11.py'
LAUNCHER = ROOT / 'run_rgkp_frozen11.py'
TAG = 'v5_dev_guard12_frozen11_gpt54_local_fresh_hybrid_v1'
HAIKU = 'claude-haiku-4-5-20251001'
SONNET = 'claude-sonnet-4-6'
ROUTING = {'atomic_decomposition': HAIKU, 'baseline_grades': HAIKU, 'paired_grades': HAIKU, 'default_auxiliary': SONNET, 'candidate_generator': SONNET, 'target_agent': MODEL}

def route_model(folder, model):
    parts = Path(folder).parts
    if model == SONNET and (Path(folder).name == 'atomic_decomposition' or 'baseline_grades' in parts or Path(folder).name == 'paired_grades'):
        return HAIKU
    return model

SOURCE_RE = re.compile(r'pilot_[a-f0-9]{8}')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def read(path):
    return json.loads(Path(path).read_text())


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text_digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n')
    tmp.replace(path)


def cmd(*args):
    return subprocess.check_output(list(args), text=True).strip()


def configure():
    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from dotenv import load_dotenv
    load_dotenv(ROOT / '.env')
    os.environ['RGKP_MODEL_CONFIG'] = 'models_gpt54_local_frozen11.yaml'
    os.environ['RGKP_INFRA_REVISION'] = 'legacy'
    require(CORE.is_file() and digest(CORE) == CORE_SHA, 'Frozen core hash mismatch')
    require(LAUNCHER.is_file() and digest(LAUNCHER)=='b2480be84c8d11a13ff6ef015207ec51b4e1dafa26ebb81fe2a8c12c02066737', 'Frozen1.1 launcher hash mismatch')
    require((ROOT/'runner/run_no_skill_gpt54_local_frozen11.py').is_file(), 'Missing GPT-5.4 no-skill runner')
    require(os.getenv('OPENAI_API_KEY') and os.getenv('ANTHROPIC_API_KEY'), 'API keys not loaded')
    import yaml
    import utils.model_config as mc
    # Local model config loader, without editing the existing project whitelist.
    def local_model_config():
        return yaml.safe_load(CONFIG.read_text())
    mc.load_model_config = local_model_config
    mc.model_config_path = lambda: CONFIG
    models = local_model_config()['models']
    t = models['target_agent']
    require(t['model_id'] == MODEL and t['provider'] == 'openai' and t.get('harness') == 'codex' and t.get('reasoning_effort') == 'medium', 'Unexpected target config')
    for role in ('candidate_generator', 'auxiliary_model'):
        require(models[role]['model_id'] == 'claude-sonnet-4-6' and models[role]['provider'] == 'anthropic', 'Unexpected '+role)
    from rgkp.gap_discovery import load_trajectory
    import tempfile
    with tempfile.TemporaryDirectory() as temp:
        sample=Path(temp)/'trajectory.jsonl'
        sample.write_text(json.dumps({'type':'item.started','item':{'type':'command_execution','id':'fixture','command':'pwd'}})+'\n'+json.dumps({'type':'item.completed','item':{'type':'command_execution','id':'fixture','command':'pwd','aggregated_output':'/workspace','exit_code':0}})+'\n'+json.dumps({'type':'turn.completed','usage':{'input_tokens':1,'output_tokens':1}})+'\n')
        ev=load_trajectory(sample)
        require(any(e.get('type')!='result' for e in ev),'Local gap_discovery lacks Codex support; stop before paid execution')
    return models


def tasks():
    rows = read(ROOT / 'metadata/batch1.json')
    require(len(rows) == 49 and len({t['task_id'] for t in rows}) == 49, 'Unexpected Batch 1 membership')
    return rows


def repo_path(task):
    owner, repo = task['repo_url'].rstrip('/').split('/')[-2:]
    return ROOT / 'repositories' / f"{owner}__{repo.removesuffix('.git')}__{task['repo_commit']}"


def prepare_images(rows):
    """Pin local base/derived image IDs and verify filesystem ancestry; no pulls."""
    old = read(IMAGES) if IMAGES.exists() else {'codex_version':'0.172.0','images':{}}
    for t in rows:
        if t['repo_source'] != 'git': continue
        base=t['docker_image']
        if base in old['images']: continue
        name=base.rsplit('/',1)[-1].split(':')[0].removeprefix('swe-skills-bench-')
        derived='rgkp-codex-'+name+':0.172.0'
        try:
            b=json.loads(cmd('docker','image','inspect',base))[0]
            d=json.loads(cmd('docker','image','inspect',derived))[0]
            bl=b['RootFS']['Layers']; dl=d['RootFS']['Layers']
            require(dl[:len(bl)]==bl,'Derived image does not match local base layers: '+derived)
            require((b['Os'],b['Architecture'])==(d['Os'],d['Architecture']),'Image platform mismatch')
            old['images'][base]={'base_image_id':b['Id'],'image':derived,'image_id':d['Id'],'codex_version':'codex-cli 0.172.0','platform':d['Os']+'/'+d['Architecture']}
        except Exception as e:
            print('IMAGE BLOCKED',base,str(e),flush=True)
    write_json(IMAGES,old)


def check_task(task, check_image=True):
    require(task['repo_source'] == 'git', 'Embedded repository requires separate adaptation; do not silently substitute a clean Git snapshot')
    p = ROOT / task['task_file']
    require(p.is_file() and p.read_text().strip(), 'Missing/empty task text')
    repo = repo_path(task)
    require(repo.is_dir(), 'Missing repo: '+str(repo))
    require(cmd('git','-C',str(repo),'rev-parse','HEAD') == task['repo_commit'], 'Wrong repository commit')
    require(not cmd('git','-C',str(repo),'status','--porcelain'), 'Repository not clean')
    rec = read(IMAGES)['images'][task['docker_image']]
    require(rec['codex_version'] == 'codex-cli 0.172.0', 'Unexpected Codex version')
    if check_image:
        require(cmd('docker','image','inspect','--format','{{.Id}}',rec['image']) == rec['image_id'], 'Derived image mismatch')
        require(cmd('docker','image','inspect','--format','{{.Id}}',task['docker_image']) == rec['base_image_id'], 'Base image mismatch')
    return rec


def source_dir(task_id, run_id):
    require(isinstance(run_id, str) and SOURCE_RE.fullmatch(run_id), 'Invalid source run ID')
    return ROOT / 'trajectories/no_skill/batch1' / task_id / run_id


def admit_source(args, base, task, task_text, metrics):
    """New generation-only source admission; never invent actual model or budget evidence."""
    require(args.batch == 'batch1', 'Batch must be batch1')
    require(os.environ.get('RGKP_MODEL_CONFIG') == 'models_gpt54_local_frozen11.yaml', 'Wrong model config')
    current = next(t for t in tasks() if t['task_id'] == args.task)
    require(task == current and task_text == (ROOT / task['task_file']).read_text(), 'Task metadata/text mismatch')
    require(Path(base).resolve() == source_dir(args.task, args.source_run).resolve(), 'Wrong trajectory directory')
    rec = check_task(task)
    env = read(base / 'environment.json')
    require(env['image_id'] == rec['image_id'] and env['image'] == rec['image'] and env['base_image_id'] == rec['base_image_id'], 'Source image provenance mismatch')
    require(env['task_sha256'] == text_digest(task_text), 'Source task hash mismatch')
    require(env['requested_model'] == MODEL and env['reasoning_effort'] == 'medium', 'Source model configuration mismatch')
    require(env['codex_version'] == rec['codex_version'] and metrics['codex_version'] == rec['codex_version'], 'Source Codex version mismatch')
    require(env['budget_usd'] == args.budget and metrics['requested_budget_usd'] == args.budget, 'Source budget parameter mismatch')
    require(env.get('verifier_executed') is False and metrics.get('verifier_executed') is False, 'Verifier must not have run')
    require(metrics.get('execution_completed') is True and metrics.get('exit_code') == 0 and metrics.get('timed_out') is False and metrics.get('is_error') is False, 'No Skill execution incomplete')
    require(metrics.get('requested_model') == MODEL and metrics.get('provider') == 'openai' and metrics.get('agent_harness') == 'codex' and metrics.get('reasoning_effort') == 'medium', 'Source metrics mismatch')
    require(metrics.get('invalid_jsonl_lines') == 0, 'Malformed JSONL source')
    actual = metrics.get('actual_model')
    require(actual is None or actual == MODEL, 'Different actual model reported')
    verified = actual == MODEL and metrics.get('model_identity_verified') is True
    if not verified:
        require(os.environ.get('RGKP_GPT54_ALLOW_REQUESTED_ONLY') == '1', 'Codex actual model not independently verified; explicit requested-only opt-in required')
    before = read(base / 'initial_repository.json')
    require(before['exit_code'] == 0 and before['stdout'].splitlines() == [task['repo_commit']], 'Source initial repository not clean/pinned')
    path = base / 'trajectory.jsonl'
    raw = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    require(any(e.get('type') == 'turn.completed' for e in raw) and not any(e.get('type') == 'turn.failed' for e in raw), 'No successful terminal turn in source')
    from rgkp.gap_discovery import load_trajectory
    events = load_trajectory(path)
    require(bool(events) and any(e.get('type') != 'result' for e in events), 'No analyzable execution events')
    return {
        'scope': 'generation_only_requested_model' if not verified else 'generation_only_verified_model',
        'formal_evaluation_approved': False,
        'requested_model': MODEL,
        'actual_model': actual,
        'model_identity_verified': verified,
        'budget_parameter_usd': args.budget,
        'budget_enforced': metrics.get('budget_enforced'),
        'image_id': rec['image_id'],
        'source_environment_sha256': digest(base / 'environment.json'),
        'source_metrics_sha256': digest(base / 'metrics.json'),
        'source_initial_repository_sha256': digest(base / 'initial_repository.json'),
        'source_trajectory_sha256': digest(path),
        'model_config_sha256': digest(CONFIG),
        'image_record_sha256': text_digest(json.dumps(rec,sort_keys=True)),
        'metadata_sha256': digest(ROOT / 'metadata/batch1.json'),
        'adapter_sha256': digest(SELF),
        'auxiliary_model_routing': ROUTING,
        'no_skill_runner_sha256': digest(ROOT / 'runner/run_no_skill_gpt54_local_frozen11.py'),
        'codex_agent_sha256': digest(ROOT / 'agents/codex_agent_local_frozen11.py'),
        'docker_environment_sha256': digest(ROOT / 'docker/environment.py'),
        'core_sha256': CORE_SHA,
        'verifier_executed': False,
    }


def core_module():
    import rgkp.v5_unified_core_frozen11 as core
    require(Path(core.__file__).resolve() == CORE and digest(CORE) == CORE_SHA, 'Unexpected core module')
    core.check_dev_source = admit_source
    if not getattr(core, '_hybrid_routing_installed', False):
        original_llm = core.llm
        def routed_llm(folder, model, prompt, payload, validator):
            selected = route_model(folder, model)
            print(f'[MODEL ROUTE] {folder}: {selected}', flush=True)
            return original_llm(folder, selected, prompt, payload, validator)
        core.llm = routed_llm
        core._hybrid_routing_installed = True
    return core


def adapted_core(argv):
    configure()
    core = core_module()
    sys.argv = [str(CORE), *argv]
    core.main()


def adapted_launcher(argv):
    configure()
    core_module()
    spec = importlib.util.spec_from_file_location('frozen_rgkp_original_launcher', LAUNCHER)
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    require(launcher.CORE_SHA == CORE_SHA, 'Original launcher expects a different core')

    class Dispatch:
        def __getattr__(self, name):
            return getattr(subprocess, name)

        def run(self, args, *extra, **kwargs):
            # Only redirect the exact core subprocess to the in-memory adapter.
            a = list(args)
            if a[:4] == [sys.executable, '-u', '-m', 'rgkp.v5_unified_core_frozen11']:
                a = [sys.executable, '-u', str(SELF), '__core__', *a[4:]]
            return subprocess.run(a, *extra, **kwargs)

    launcher.subprocess = Dispatch()
    sys.argv = [str(LAUNCHER), *argv]
    launcher.main()


def launcher_cmd(task_id, run_id, tag, budget, execute=False):
    return [sys.executable, '-u', str(SELF), '__launcher__', '--batch', 'batch1', '--task', task_id, '--source-run', run_id, '--tag', tag, '--budget', str(budget)] + (['--execute'] if execute else [])


def pick_source(task, tag, budget, state, execute, retry_source):
    tid=task['task_id']
    from types import SimpleNamespace
    pstate=state.get(tid,{})
    run=pstate.get('source_run')
    if not run:
        return None, 'Fresh source required'
    p=source_dir(tid,run)
    a=SimpleNamespace(batch='batch1',task=tid,source_run=run,budget=budget)
    return run,admit_source(a,p,read(p/'metadata.json'),(p/'task.md').read_text(),read(p/'metrics.json'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tasks', nargs='+', default=['add-admin-api-endpoint'], help='Explicit task subset; default first task only')
    parser.add_argument('--execute', action='store_true', help='Run paid generation (default: offline preflight)')
    parser.add_argument('--allow-requested-only-model', action='store_true', help='Explicitly allow Codex sources with actual_model=None; never treat them as model-verified')
    parser.add_argument('--ack-unenforced-budget', action='store_true', help='Acknowledge that the $0.5 parameter is NOT a hard cap on Codex or RGKP charges')
    parser.add_argument('--retry-failed-source', action='store_true', help='Allow new paid trajectory only if previous attempts are unusable')
    parser.add_argument('--continue-on-error', action='store_true', help='Continue after task errors; default stops on first unexpected error')
    parser.add_argument('--tag', default=TAG)
    parser.add_argument('--budget', type=float, default=.5)
    args = parser.parse_args()
    require(re.fullmatch(r'v5_dev_guard12_frozen11_[A-Za-z0-9_-]+',args.tag) and not args.tag.endswith('_core'),'Invalid frozen tag')
    require(args.tag.startswith('v5_dev_guard12_frozen11_gpt54_local_fresh_'), 'Use a local fresh experiment tag')
    require(not args.retry_failed_source, 'Use a new experiment tag for a failed fresh source')
    require(0 < args.budget <= .5, 'Budget parameter out of frozen range')
    if args.execute:
        require(args.ack_unenforced_budget and args.allow_requested_only_model, 'Paid run requires explicit unenforced-budget and requested-model acknowledgements')
    os.environ['RGKP_GPT54_ALLOW_REQUESTED_ONLY'] = '1' if args.allow_requested_only_model else '0'
    configure()
    # Never run on a different project or launch a verifier from this adapter.
    rows = tasks()
    if args.tasks:
        require(set(args.tasks) <= {t['task_id'] for t in rows}, 'Unknown task ID')
        rows = [t for t in rows if t['task_id'] in args.tasks]
    prepare_images(rows)
    state_path = ROOT/'results/gpt54_batch1'/args.tag/'state.json'
    state = read(state_path) if state_path.exists() else {}
    ready = []
    blocked = []
    print(f'=== Batch 1 generation-only preflight: {len(rows)} selected tasks ===',flush=True)
    for t in rows:
        tid=t['task_id']
        try:
            check_task(t)
            ready.append(t)
        except Exception as e:
            blocked.append((tid,str(e)))
            print('BLOCKED',tid,str(e),flush=True)
    print(f'READY {len(ready)}/{len(rows)}; BLOCKED {len(blocked)}/{len(rows)}',flush=True)
    if args.execute:
        require(all(tid=='add-uint-support' for tid,_ in blocked), 'Unexpected infrastructure blockers; refusing paid launch')
    if not args.execute:
        for t in ready:
            if not state.get(t['task_id'],{}).get('source_run'):
                subprocess.run([sys.executable,'-u','-m','runner.run_no_skill_gpt54_local_frozen11','--task',t['task_id'],'--run-id','pilot_00000000','--budget',str(args.budget)],cwd=ROOT,check=True)
            run, info = pick_source(t,args.tag,args.budget,state,False,False)
            if run:
                print('REUSE SOURCE',t['task_id'],run,'model_verified=',info['model_identity_verified'],flush=True)
                subprocess.run(launcher_cmd(t['task_id'],run,args.tag,args.budget),cwd=ROOT,check=True)
            elif info:
                print('UNUSABLE SOURCE',t['task_id'],info,flush=True)
            else:
                print('NEEDS SOURCE',t['task_id'],flush=True)
        print('OFFLINE PREFLIGHT COMPLETE. No model API calls.',flush=True)
        if blocked: sys.exit(2)
        return
    import fcntl
    state_path.parent.mkdir(parents=True,exist_ok=True)
    with (state_path.parent/'batch.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state = read(state_path) if state_path.exists() else {}
        for tid,reason in blocked:
            state[tid] = {'status':'blocked','reason':reason}
        write_json(state_path,state)
        for index,t in enumerate(ready,1):
            tid=t['task_id']
            print(f'\n=== {index}/{len(ready)} {tid} ===',flush=True)
            try:
                if not state.get(tid,{}).get('source_run'):
                    import uuid
                    run='pilot_'+uuid.uuid4().hex[:8]
                    require(not source_dir(tid,run).exists(),'Run ID collision')
                    require(not (ROOT/'results/v4'/args.tag/'batch1'/tid).exists() and not (ROOT/'results/v4'/(args.tag+'_core')/'batch1'/tid).exists(),'Existing output without fresh source record; choose a new tag')
                    state[tid]={'status':'generating_fresh_source','source_run':run}
                    write_json(state_path,state)
                    print('NEW NO SKILL',tid,run,flush=True)
                    subprocess.run([sys.executable,'-u','-m','runner.run_no_skill_gpt54_local_frozen11','--task',tid,'--run-id',run,'--budget',str(args.budget),'--execute'],cwd=ROOT,check=True)
                run,prov = pick_source(t,args.tag,args.budget,state,True,args.retry_failed_source)
                state[tid] = {'status':'source_ready','source_run':run,'model_identity_verified':prov['model_identity_verified']}
                write_json(state_path,state)
                # The original launcher validates existing final outputs and reuses same-tag caches.
                subprocess.run(launcher_cmd(tid,run,args.tag,args.budget,True),cwd=ROOT,check=True)
                out = ROOT/'results/v4'/args.tag/'batch1'/tid
                mf = read(out/'manifest.json')
                require(mf['initial_sha']==text_digest((out/'initial.md').read_text()) and mf['refined_sha']==text_digest((out/'refined.md').read_text()),'Final output hash mismatch')
                state[tid].update(status='complete',final_skill=str(out/'refined.md'),mode=mf.get('mode'))
                print('COMPLETE',tid,out/'refined.md',flush=True)
            except Exception as e:
                state.setdefault(tid,{}) .update(status='error',reason=str(e))
                traceback.print_exc()
                write_json(state_path,state)
                if not args.continue_on_error:
                    print('STOPPED on unexpected error; rerun same tag after correction.',flush=True)
                    break
            write_json(state_path,state)
        n = sum(state.get(t['task_id'],{}).get('status')=='complete' for t in rows)
        print(f'\nFINAL SKILLS: {n}/{len(rows)} selected; status: {state_path}',flush=True)
        if n != len(ready):
            sys.exit(2)


if __name__ == '__main__':
    if len(sys.argv)>1 and sys.argv[1]=='__core__':
        adapted_core(sys.argv[2:])
    elif len(sys.argv)>1 and sys.argv[1]=='__launcher__':
        adapted_launcher(sys.argv[2:])
    else:
        main()
