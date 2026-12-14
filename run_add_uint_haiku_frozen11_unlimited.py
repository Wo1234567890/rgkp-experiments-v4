#!/usr/bin/env python3
"""Batch1 only: embedded PyTorch adapter; original HEAD retrieval, original image/dev execution.
Generation-only; never invokes verifier. No dollar cap for this task only. Frozen nominal budget field remains 0.5, not an enforced cap. Adapted metadata explicitly records retrieval commit.
"""
import argparse, hashlib, json, os, subprocess, sys, tempfile, uuid, fcntl, inspect, textwrap, ast
from pathlib import Path
from types import SimpleNamespace
import run_remaining40_haiku_frozen11_parallel as a
ROOT=a.ROOT; SELF=Path(__file__).resolve(); TASK='add-uint-support'; TAG='v5_dev_guard12_frozen11_haiku_add_uint_unlimited_v1'
PREVIOUS_ADAPTER_SHA='ab0ecd91a876b519eafa9fd6f52fa4a90655691e64fd249f2a4bab1e9808498f'
COMMIT='f7de554f77da7767be9d991cbc456aac873fbd40'
IMAGE='zhangyiiiiii/swe-skills-bench-pytorch@sha256:4bd2ea5e2aec9aaa100b91660fc7e3da59b0755d9c8070454143f11a75e6a8a2'
REPO=ROOT/'repositories'/('embedded_pytorch_head__'+COMMIT)
STATE=ROOT/'results'/'embedded_pytorch_batch1'; RECORD=STATE/'snapshot.json'
require=a.require; read=a.read; save=a.save; sha=a.sha; run=a.run

def original():
    rows=read(ROOT/'metadata/batch1.json'); require(len(rows)==49,'Wrong batch')
    t=next(t for t in rows if t['task_id']==TASK)
    require(t['repo_source']=='docker_image' and t['repo_commit'] is None and t['embedded_repo_commit']==COMMIT and t['docker_image']==IMAGE and t['repo_path']=='/workspace/pytorch','Unexpected metadata')
    return t

def adapted():
    return {**original(),'repo_commit':COMMIT,'retrieval_commit_origin':'embedded_repo_commit','original_repo_commit':None,'retrieval_scope':'superproject_HEAD_only'}

def image_id():
    i=json.loads(run('docker','image','inspect',IMAGE))[0]
    require(i['Architecture']=='amd64' and i['Os']=='linux','Wrong image platform'); return i['Id']

# Read-only Git checks in the disposable execution container. No changes to repository.
CHECK="""set -eu
 test "$(id -u)" -ne 0
 test -w .
 test "$(git rev-parse HEAD)" = f7de554f77da7767be9d991cbc456aac873fbd40
 git diff --cached --quiet
 git diff --ignore-submodules=dirty --ignore-cr-at-eol --exit-code -- . >/dev/null
 test -z "$(git ls-files --others --exclude-standard)"
 git rev-parse HEAD
 git status --porcelain
"""

def check_result(r):
    require(r['exit_code']==0,'Embedded repository check failed: '+r.get('stderr',''))
    lines=r['stdout'].splitlines(); require(lines and lines[0]==COMMIT and len(lines)-1==11444,'Unexpected original image working tree')
    return hashlib.sha256(r['stdout'].encode()).hexdigest()

def env_class():
    from docker.environment import DockerEnvironment
    class EmbeddedDev(DockerEnvironment):
        def docker(self,*args,**kw):
            if args and args[0]=='create': args=('create','--user','dev',*args[1:])
            return super().docker(*args,**kw)
    return EmbeddedDev

def security(env):
    info=json.loads(run('docker','inspect',env.name))[0]; h=info['HostConfig']
    require(not h['Privileged'] and not info['Mounts'] and h.get('NetworkMode')!='host' and h.get('PidMode')!='host','Unsafe container')
    require(run('docker','exec',env.name,'id','-u')!='0','Root user')
    require(subprocess.run(['docker','exec',env.name,'test','!','-S','/var/run/docker.sock']).returncode==0,'Docker socket exposed')
    require(env.image_id==image_id(),'Image mismatch')

def verify_snapshot():
    r=read(RECORD); require(r['image_id']==image_id() and r['commit']==COMMIT and r['adapter_sha256'] in (PREVIOUS_ADAPTER_SHA,sha(SELF)),'Snapshot provenance mismatch')
    require(run('git','-C',str(REPO),'rev-parse','HEAD')==COMMIT,'Snapshot HEAD mismatch')
    require(not run('git','-C',str(REPO),'status','--porcelain'),'Retrieval snapshot not clean')
    require(run('git','-C',str(REPO),'rev-parse','HEAD^{tree}')==r['tree'],'Snapshot tree mismatch')
    return r

def prepare():
    if RECORD.exists(): return verify_snapshot()
    require(not REPO.exists(),'Unregistered snapshot exists; do not overwrite')
    STATE.mkdir(parents=True,exist_ok=True); REPO.parent.mkdir(parents=True,exist_ok=True)
    with env_class()(original()) as env:
        security(env)
        before=env.execute(CHECK,timeout=600); status_hash=check_result(before)
        tree=env.execute('git rev-parse HEAD^{tree}'); require(tree['exit_code']==0,'Tree query failed')
        with tempfile.TemporaryDirectory(prefix='pytorch_head_',dir=REPO.parent) as temp:
            src=Path(temp)/'source.git'; dest=Path(temp)/'checkout'
            subprocess.run(['docker','cp',env.name+':/workspace/pytorch/.git',str(src)],check=True)
            # Local clone of the Git object database, never the dirty image worktree.
            subprocess.run(['git','-c','core.hooksPath=/dev/null','clone','--no-hardlinks','--no-checkout',str(src),str(dest)],check=True)
            subprocess.run(['git','-C',str(dest),'config','core.autocrlf','false'],check=True)
            subprocess.run(['git','-C',str(dest),'-c','core.hooksPath=/dev/null','checkout','--detach',COMMIT],check=True)
            require(not run('git','-C',str(dest),'status','--porcelain'),'Extracted HEAD not clean')
            require(run('git','-C',str(dest),'rev-parse','HEAD^{tree}')==tree['stdout'].strip(),'Tree mismatch')
            subprocess.run(['git','-C',str(dest),'remote','remove','origin'],check=True)
            dest.rename(REPO)
        save(STATE/'image_initial_repository.json',before)
        save(RECORD,{'image_id':env.image_id,'commit':COMMIT,'tree':tree['stdout'].strip(),'initial_status_sha256':status_hash,'adapter_sha256':sha(SELF),'retrieval_scope':'superproject HEAD; CRLF normalized by reading original Git objects; dirty submodule contents not included','container_user':'dev','original_metadata':original(),'formal_evaluation_approved':False})
    return verify_snapshot()

def base(rid): return a.base(TASK,rid)

def unlimited_agent():
    # Adapt only this instance of the original run method, without editing shared files.
    from agents.factory import create_agent
    agent=create_agent(a.MODEL)
    method=agent.run
    src=textwrap.dedent(inspect.getsource(method))
    original_tree=ast.parse(src)
    matches=[]
    for node in ast.walk(original_tree):
        if isinstance(node, ast.List):
            for i, item in enumerate(node.elts[:-1]):
                if isinstance(item, ast.Constant) and item.value=='--max-budget-usd':
                    nxt=node.elts[i+1]
                    require(isinstance(nxt,ast.Call) and isinstance(nxt.func,ast.Name) and nxt.func.id=='str' and len(nxt.args)==1 and isinstance(nxt.args[0],ast.Name) and nxt.args[0].id=='budget' and not nxt.keywords,'Unexpected budget argument')
                    matches.append((node,i))
    require(len(matches)==1,'Expected exactly one CLI budget flag; no paid run started')
    node,i=matches[0]; del node.elts[i:i+2]
    require(not any(isinstance(n,ast.Name) and n.id=='budget' and isinstance(n.ctx,ast.Load) for n in ast.walk(original_tree)),'Other budget use requires review')
    require(len(original_tree.body)==1 and isinstance(original_tree.body[0],ast.FunctionDef) and original_tree.body[0].name=='run' and not original_tree.body[0].decorator_list,'Unexpected run method structure')
    namespace=dict(method.__func__.__globals__)
    exec(compile(ast.fix_missing_locations(original_tree),'<add_uint_unlimited_run>','exec'),namespace)
    fingerprint={'original_run_sha256':hashlib.sha256(src.encode()).hexdigest(),'adapted_ast_sha256':hashlib.sha256(ast.dump(original_tree,include_attributes=False).encode()).hexdigest(),'removed_cli_flag':'--max-budget-usd'}
    return agent,namespace['run'],fingerprint

def fresh():
    from evaluation_private.evaluator import ensure_tests_empty
    agent,run_unlimited,run_fingerprint=unlimited_agent()
    r=verify_snapshot(); t=original(); rid='pilot_'+uuid.uuid4().hex[:8]; p=base(rid); p.mkdir(parents=True,exist_ok=False)
    save(p/'original_metadata.json',t); save(p/'metadata.json',adapted()); text=(ROOT/t['task_file']).read_text(); (p/'task.md').write_text(text)
    print('NEW NO SKILL',TASK,rid,flush=True)
    with env_class()(t) as env:
        security(env); ensure_tests_empty(env,t)
        before=env.execute(CHECK,timeout=600); require(check_result(before)==r['initial_status_sha256'],'Initial working tree status mismatch'); save(p/'initial_repository.json',before)
        save(p/'environment.json',{'image':env.image,'image_id':env.image_id,'platform':env.platform,'repo_path':env.repo_path,'budget_usd':None,'budget_cap_enforced':False,'frozen_nominal_budget_parameter':.5,'agent_run_adaptation':run_fingerprint,'infra_revision':'legacy','permission_mode':'dontAsk','verifier_executed':False,'container_user':'dev','snapshot_record_sha256':sha(RECORD)})
        m=run_unlimited(agent,environment=env,prompt=text,output_dir=p,timeout=t.get('timeout_sec') or 1800,budget=None)
        require(isinstance(m,dict),'No metrics'); save(p/'metrics.json',{**m,'verifier_executed':False})
    return rid

def admit(args,p,t,task_text,m):
    r=verify_snapshot(); p=Path(p)
    require(args.batch=='batch1' and args.task==TASK and args.budget==.5,'Wrong experiment')
    require(p.resolve()==base(args.source_run).resolve() and t==adapted() and read(p/'original_metadata.json')==original(),'Metadata mismatch')
    require(task_text==(ROOT/original()['task_file']).read_text(),'Task text mismatch')
    e=read(p/'environment.json'); before=read(p/'initial_repository.json')
    require(check_result(before)==r['initial_status_sha256'],'Source tree status mismatch')
    require(e['image_id']==r['image_id'] and e['snapshot_record_sha256']==sha(RECORD) and e['container_user']=='dev' and e['budget_usd'] is None and e['budget_cap_enforced'] is False and e['frozen_nominal_budget_parameter']==.5 and e['agent_run_adaptation']==unlimited_agent()[2] and e['infra_revision']=='legacy' and e['permission_mode']=='dontAsk' and e['verifier_executed'] is False,'Source environment mismatch')
    require(m.get('requested_model')==m.get('actual_model')==a.MODEL and m.get('execution_completed') is True and not m.get('timed_out') and not m.get('is_error'),'Source incomplete or wrong model')
    require(m.get('infra_revision') in (None,'legacy') and m.get('actual_permission_mode') in (None,'dontAsk') and isinstance(m.get('permission_denials'),list),'Source protocol mismatch')
    path=p/'trajectory.jsonl'; events=[json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    require({x.get('permissionMode') for x in events if x.get('type')=='system' and x.get('subtype')=='init' and x.get('permissionMode') is not None}=={'dontAsk'},'Actual permission mode not verified')
    from rgkp.gap_discovery import load_trajectory
    require(any(x.get('type')!='result' for x in load_trajectory(path)),'No analyzable trajectory')
    return {'scope':'generation_only_embedded_head_legacy_unlimited_source','formal_evaluation_approved':False,'source_environment_sha256':sha(p/'environment.json'),'source_metrics_sha256':sha(p/'metrics.json'),'source_initial_repository_sha256':sha(p/'initial_repository.json'),'source_trajectory_sha256':sha(path),'image_id':r['image_id'],'provenance':{'model':a.MODEL,'permission_mode':'dontAsk','infra_revision':'legacy','budget_usd':None,'budget_cap_enforced':False,'frozen_nominal_budget_parameter':.5,'agent_run_adaptation':e['agent_run_adaptation'],'verifier_executed':False,'adapter_sha256':sha(SELF),'model_config_sha256':sha(ROOT/'configs/models.yaml'),'agent_sha256':sha(ROOT/'agents/claude_agent.py'),'docker_sha256':sha(ROOT/'docker/environment.py'),'snapshot_record_sha256':sha(RECORD),'original_metadata_sha256':sha(p/'original_metadata.json'),'retrieval_scope':r['retrieval_scope'],'container_user':'dev'}}

def get_repository(t):
    require(t==adapted(),'Unexpected embedded task'); verify_snapshot(); return REPO

def patch():
    # Reuse existing dispatch implementation, with explicit embedded admission/retrieval.
    a.SELF=SELF; a.admit=admit
    import rgkp.v5_unified_core_frozen11 as g
    g.get_repository=get_repository

def main():
    ap=argparse.ArgumentParser(description=__doc__); ap.add_argument('--execute',action='store_true'); ap.add_argument('--source-run'); args=ap.parse_args()
    a.configure(); STATE.mkdir(parents=True,exist_ok=True)
    with (STATE/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB); prepare(); unlimited_agent()
        out=ROOT/'results/v4'/TAG/'batch1'/TASK
        if (out/'manifest.json').exists():
            a.checked_final(TASK,TAG); print('ALREADY COMPLETE',out/'refined.md'); return
        rid=args.source_run
        if (out/'spec.json').exists():
            old=read(out/'spec.json')['source']; require(rid in (None,old),'Existing output uses another source'); rid=old
        if rid is None:
            for p in sorted((ROOT/'trajectories/no_skill/batch1'/TASK).glob('pilot_*')):
                try: admit(SimpleNamespace(batch='batch1',task=TASK,budget=.5,source_run=p.name),p,read(p/'metadata.json'),(p/'task.md').read_text(),read(p/'metrics.json')); rid=p.name; break
                except Exception as exc: print('REJECT SOURCE',p.name,str(exc),flush=True)
        print('OFFLINE PREFLIGHT PASSED; source:',rid or 'new source required',flush=True)
        if not args.execute: return
        if not rid: rid=fresh()
        p=base(rid); admit(SimpleNamespace(batch='batch1',task=TASK,budget=.5,source_run=rid),p,read(p/'metadata.json'),(p/'task.md').read_text(),read(p/'metrics.json'))
        cmd=[sys.executable,'-u',str(SELF),'__launcher__','--batch','batch1','--task',TASK,'--source-run',rid,'--tag',TAG,'--budget','0.5','--execute']
        subprocess.run(cmd,check=True); a.checked_final(TASK,TAG); print('COMPLETE',out/'refined.md',flush=True)

if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1] in ('__core__','__launcher__'):
        a.configure(); patch(); a.dispatch(sys.argv[1],sys.argv[2:])
    else: main()
