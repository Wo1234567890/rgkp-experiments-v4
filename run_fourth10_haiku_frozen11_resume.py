#!/usr/bin/env python3
"""Generation-only local Haiku batch. Frozen core and launcher stay byte-identical.
Uses a separate legacy/base-image source protocol, not the old development lock.
Does not invoke a benchmark verifier or a with-skill solver. Embedded repos blocked.
"""
import argparse, hashlib, importlib.util, json, os, re, subprocess, sys, uuid
from pathlib import Path
from types import SimpleNamespace
ROOT=Path.cwd().resolve(); SELF=Path(__file__).resolve()
CORE=ROOT/'rgkp/v5_unified_core_frozen11.py'; LAUNCHER=Path.home()/'Downloads/run_rgkp_frozen11.py'
CORE_SHA='74e9be5c9fffaa7fccee04bf55eacf8b349335c168db7937b231b166fb5754b8'
MODEL='claude-haiku-4-5-20251001'; TAG='v5_dev_guard12_frozen11_haiku_fourth10_base_v1'
SOURCE_RE=re.compile(r'pilot_[a-f0-9]{8}')
def require(ok,msg):
    if not ok: raise RuntimeError(msg)
def read(p): return json.loads(Path(p).read_text())
def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def tsha(t): return hashlib.sha256(t.encode()).hexdigest()
def save(p,v):
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True); tmp=p.with_suffix('.tmp'); tmp.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n'); tmp.replace(p)
def run(*args): return subprocess.check_output(list(args),text=True).strip()
def rows():
    ts=read(ROOT/'metadata/batch1.json')
    require(len(ts)==49 and len({t['task_id'] for t in ts})==49,'Unexpected batch1 membership')
    selected=read(ROOT/'metadata/haiku_fourth10_tasks.json')
    expected=['prompt-engineering-patterns', 'istio-traffic-management', 'python-packaging', 'python-observability', 'xlsx', 'llm-evaluation', 'risk-metrics-calculation', 'k8s-manifest-generator', 'python-resilience', 'turborepo']
    require(selected==expected,'Fourth10 selection changed')
    by_id={t['task_id']:t for t in ts}
    require(all(tid in by_id for tid in selected),'Selected task missing from batch1')
    return [by_id[tid] for tid in selected]
def configure():
    sys.path.insert(0,str(ROOT)); os.environ['RGKP_MODEL_CONFIG']='models.yaml'; os.environ['RGKP_INFRA_REVISION']='legacy'
    from dotenv import load_dotenv
    load_dotenv(ROOT/'.env'); require(os.getenv('ANTHROPIC_API_KEY'),'Missing Anthropic API key')
    from utils.model_config import load_model_config
    m=load_model_config()['models']; require(m['target_agent']['model_id']==MODEL,'Wrong target model')
    for role in ('candidate_generator','auxiliary_model'): require(m[role]['model_id']=='claude-sonnet-4-6','Wrong '+role)
    require(LAUNCHER.is_file(),'Missing frozen launcher')
    if not CORE.exists(): subprocess.run([sys.executable,str(LAUNCHER),'--install'],check=True)
    require(sha(CORE)==CORE_SHA,'Frozen core mismatch')
    return m

def check_task(t):
    require(t['repo_source']=='git','Embedded repository: separate adaptation required')
    owner,repo=t['repo_url'].rstrip('/').split('/')[-2:]; p=ROOT/'repositories'/f"{owner}__{repo.removesuffix('.git')}__{t['repo_commit']}"
    require(p.is_dir(),'Missing repository '+str(p)); require(run('git','-C',str(p),'rev-parse','HEAD')==t['repo_commit'],'Repository commit mismatch'); require(not run('git','-C',str(p),'status','--porcelain'),'Repository not clean')
    require((ROOT/t['task_file']).is_file(),'Missing task file')
    image=json.loads(run('docker','image','inspect',t['docker_image']))[0]
    require(image.get('Architecture')=='amd64','Expected amd64 benchmark image')
    return image['Id']
def base(tid,rid):
    require(SOURCE_RE.fullmatch(rid),'Invalid run ID'); return ROOT/'trajectories/no_skill/batch1'/tid/rid

def admit(args,p,t,task_text,m):
    require(args.batch=='batch1','Wrong batch'); current=next(x for x in rows() if x['task_id']==args.task)
    require(t==current and task_text==(ROOT/t['task_file']).read_text(),'Task metadata/text mismatch'); require(Path(p).resolve()==base(args.task,args.source_run).resolve(),'Wrong source folder')
    image=check_task(t); e=read(p/'environment.json'); before=read(p/'initial_repository.json')
    require(before.get('exit_code')==0 and before['stdout'].splitlines()==[t['repo_commit']],'Missing clean pinned source repository evidence')
    require(e.get('image_id')==image,'Source image mismatch'); require(m.get('requested_model')==m.get('actual_model')==MODEL,'Source model mismatch')
    require(m.get('execution_completed') is True and not m.get('timed_out') and not m.get('is_error'),'Source incomplete/error')
    require(e.get('infra_revision')=='legacy' and e.get('permission_mode')=='dontAsk','Unexpected environment permission protocol')
    raw_events = [
        json.loads(line)
        for line in (p/'trajectory.jsonl').read_text().splitlines()
        if line.strip()
    ]
    init_modes = {
        event.get('permissionMode')
        for event in raw_events
        if event.get('type') == 'system'
        and event.get('subtype') == 'init'
        and event.get('permissionMode') is not None
    }
    require(init_modes == {'dontAsk'}, 'Actual trajectory permission mode not verified: '+str(init_modes))
    require(m.get('infra_revision') in (None,'legacy'),'Conflicting infrastructure revision')
    require(m.get('actual_permission_mode') in (None,'dontAsk'),'Conflicting actual permission mode')
    require(isinstance(m.get('permission_denials'),list),'Missing permission denial record')
    require(e.get('budget_usd')==args.budget,'Missing/mismatched source budget record')
    path=p/'trajectory.jsonl'; raw=[json.loads(l) for l in path.read_text().splitlines() if l.strip()]; require(bool(raw),'Empty trajectory')
    from rgkp.gap_discovery import load_trajectory
    ev=load_trajectory(path); require(bool(ev) and any(x.get('type')!='result' for x in ev),'No analyzable trajectory')
    return {'scope':'generation_only_base_image_legacy','formal_evaluation_approved':False,'source_environment_sha256':sha(p/'environment.json'),'source_metrics_sha256':sha(p/'metrics.json'),'source_initial_repository_sha256':sha(p/'initial_repository.json'),'source_trajectory_sha256':sha(path),'image_id':image,'provenance':{'model':MODEL,'permission_mode':'dontAsk','infra_revision':'legacy','budget_usd':args.budget,'verifier_executed':e.get('verifier_executed'),'adapter_sha256':sha(SELF),'model_config_sha256':sha(ROOT/'configs/models.yaml'),'agent_sha256':sha(ROOT/'agents/claude_agent.py'),'docker_sha256':sha(ROOT/'docker/environment.py')}}

def fresh(t,budget):
    from agents.factory import create_agent
    from docker.environment import DockerEnvironment
    from evaluation_private.evaluator import ensure_tests_empty
    image=check_task(t); rid='pilot_'+uuid.uuid4().hex[:8]; p=base(t['task_id'],rid); p.mkdir(parents=True,exist_ok=False); text=(ROOT/t['task_file']).read_text(); (p/'task.md').write_text(text); save(p/'metadata.json',t)
    print('NEW NO SKILL',t['task_id'],rid,flush=True)
    with DockerEnvironment(t) as env:
        require(env.image_id==image,'Container image mismatch'); info=json.loads(run('docker','inspect',env.name))[0]; hc=info['HostConfig']; require(not hc['Privileged'] and not info['Mounts'] and hc.get('NetworkMode')!='host' and hc.get('PidMode')!='host','Unsafe container')
        require(run('docker','exec',env.name,'id','-u')!='0','Container user is root'); require(subprocess.run(['docker','exec',env.name,'test','!','-S','/var/run/docker.sock']).returncode==0,'Docker socket exposed')
        ensure_tests_empty(env,t) # only absence check; no evaluate() call
        before=env.execute('git rev-parse HEAD && git status --short'); save(p/'initial_repository.json',before); require(before['exit_code']==0 and before['stdout'].splitlines()==[t['repo_commit']],'Container repo not clean/pinned')
        save(p/'environment.json',{'image':env.image,'image_id':env.image_id,'platform':env.platform,'repo_path':env.repo_path,'budget_usd':budget,'infra_revision':'legacy','permission_mode':'dontAsk','verifier_executed':False})
        m=create_agent(MODEL).run(environment=env,prompt=text,output_dir=p,timeout=t.get('timeout_sec') or 1800,budget=budget)
        require(isinstance(m,dict),'Agent returned no metrics'); m=dict(m); m['verifier_executed']=False; save(p/'metrics.json',m)
    return rid

def core_module():
    import rgkp.v5_unified_core_frozen11 as g
    require(Path(g.__file__).resolve()==CORE and sha(CORE)==CORE_SHA,'Wrong core'); g.check_dev_source=admit; return g

def dispatch(kind,argv):
    configure(); g=core_module()
    if kind=='__core__': sys.argv=[str(CORE),*argv]; g.main(); return
    spec=importlib.util.spec_from_file_location('frozen11_launcher',LAUNCHER); l=importlib.util.module_from_spec(spec); spec.loader.exec_module(l); require(l.CORE_SHA==CORE_SHA,'Launcher mismatch')
    class Dispatch:
        def __getattr__(self,k): return getattr(subprocess,k)
        def run(self,args,*a,**kw):
            args=list(args)
            if args[:4]==[sys.executable,'-u','-m','rgkp.v5_unified_core_frozen11']: args=[sys.executable,'-u',str(SELF),'__core__',*args[4:]]
            return subprocess.run(args,*a,**kw)
    l.subprocess=Dispatch(); sys.argv=[str(LAUNCHER),*argv]; l.main()
def launch(t,rid,tag,budget,execute=False):
    subprocess.run([sys.executable,'-u',str(SELF),'__launcher__','--batch','batch1','--task',t['task_id'],'--source-run',rid,'--tag',tag,'--budget',str(budget)]+(['--execute'] if execute else []),check=True)
def source(t,rid,budget):
    p=base(t['task_id'],rid); return admit(SimpleNamespace(batch='batch1',task=t['task_id'],source_run=rid,budget=budget),p,read(p/'metadata.json'),(p/'task.md').read_text(),read(p/'metrics.json'))
def select(t,budget,tag):
    dest=ROOT/'results/v4'/tag/'batch1'/t['task_id']/'spec.json'
    if dest.exists():
        rid=read(dest)['source']; source(t,rid,budget); return rid
    d=ROOT/'trajectories/no_skill/batch1'/t['task_id']
    for p in sorted(d.glob('pilot_*'),key=lambda p:p.name):
        if not SOURCE_RE.fullmatch(p.name): continue
        try:
            m=read(p/'metrics.json')
            if m.get('requested_model')!=MODEL: continue
            source(t,p.name,budget); return p.name
        except Exception as e: print('REJECT EXISTING',t['task_id'],p.name,str(e),flush=True)
    return None

def main():
    ap=argparse.ArgumentParser(description=__doc__); ap.add_argument('--execute',action='store_true'); ap.add_argument('--tag',default=TAG); ap.add_argument('--budget',type=float,default=.5); a=ap.parse_args(); require(0<a.budget<=.5,'Invalid budget'); require(re.fullmatch(r'v5_dev_guard12_frozen11_[A-Za-z0-9_-]+',a.tag) and not a.tag.endswith('_core'),'Invalid tag'); configure()
    ts=rows(); print('FOURTH 10 TASKS:',[t['task_id'] for t in ts],flush=True); ready=[]; state={}; statepath=ROOT/'results/haiku_fourth10_frozen11'/a.tag/'state.json'
    for t in ts:
        tid=t['task_id']
        try:
            check_task(t); rid=select(t,a.budget,a.tag); print('REUSE' if rid else 'NEEDS SOURCE',tid,rid or '',flush=True); ready.append((t,rid))
            if rid: launch(t,rid,a.tag,a.budget)
        except Exception as e: state[tid]={'status':'blocked','reason':str(e)}; print('BLOCKED',tid,str(e),flush=True)
    require(len(ready)==10 and not state,'Unexpected preflight blockers: '+str(state))
    if not a.execute: print('OFFLINE PREFLIGHT COMPLETE: 10 runnable. No API calls.',flush=True); return
    import fcntl
    statepath.parent.mkdir(parents=True,exist_ok=True)
    with (statepath.parent/'batch.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        for t,rid in ready:
            tid=t['task_id']; print('===',tid,'===',flush=True)
            out=ROOT/'results/v4'/a.tag/'batch1'/tid
            if (out/'manifest.json').is_file():
                mf=read(out/'manifest.json')
                require(mf['initial_sha']==tsha((out/'initial.md').read_text()),'Initial hash mismatch')
                require(mf['refined_sha']==tsha((out/'refined.md').read_text()),'Refined hash mismatch')
                print('SKIP COMPLETED',tid,flush=True)
                state[tid]={'status':'complete','source_run':rid,'final_skill':str(out/'refined.md')}
                save(statepath,state)
                continue
            if tid=='python-packaging':
                print('SKIP KNOWN FAILED',tid,flush=True)
                state[tid]={'status':'deferred','source_run':rid,'reason':'Gap inventory validation failure'}
                save(statepath,state)
                continue
            try:
                if not rid: rid=fresh(t,a.budget)
                source(t,rid,a.budget); launch(t,rid,a.tag,a.budget,True); out=ROOT/'results/v4'/a.tag/'batch1'/tid; mf=read(out/'manifest.json'); require(mf['initial_sha']==tsha((out/'initial.md').read_text()) and mf['refined_sha']==tsha((out/'refined.md').read_text()),'Final skill hash mismatch'); state[tid]={'status':'complete','source_run':rid,'final_skill':str(out/'refined.md')}
            except Exception as e:
                state[tid]={'status':'error','reason':str(e),'source_run':rid}; save(statepath,state); continue
            save(statepath,state)
        print('FINAL SKILLS:',sum(v['status']=='complete' for v in state.values()),'/10',flush=True)
if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1] in ('__core__','__launcher__'): dispatch(sys.argv[1],sys.argv[2:])
    else: main()
