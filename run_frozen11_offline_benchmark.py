#!/usr/bin/env python3
"""Replay saved patches and run existing private evaluator; no agent, no network."""
import argparse, collections, concurrent.futures, hashlib, json, os, re, shlex, subprocess, sys, tempfile, time, uuid
from pathlib import Path


def require(ok,msg):
    if not ok: raise RuntimeError(msg)
def read(p): return json.loads(p.read_text())
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def save(p,d): p.write_text(json.dumps(d,indent=2,ensure_ascii=False)+'\n')

class OfflineEnvironment:
    def __init__(self, task, image, snapshot, memory, cpus):
        self.task=task; self.image_id=image; self.snapshot=snapshot
        self.repo_path='/workspace/'+task['repo_url'].rstrip('/').split('/')[-1].removesuffix('.git')
        self.name='rgkp-benchmark-'+uuid.uuid4().hex[:16]; self.created=False
        self.memory=memory; self.cpus=cpus
    def docker(self,*args,timeout=600):
        r=subprocess.run(['docker',*args],capture_output=True,text=True,errors='replace',timeout=timeout)
        if r.returncode: raise RuntimeError('Docker '+str(args[:2])+': '+(r.stderr or r.stdout)[-4000:])
        return r.stdout.strip()
    def execute(self,command,timeout=300):
        r=subprocess.run(['docker','exec','-w',self.repo_path,self.name,'/bin/sh','-c',command],capture_output=True,text=True,errors='replace',timeout=timeout)
        return dict(command=command,exit_code=r.returncode,stdout=r.stdout,stderr=r.stderr)
    def start(self):
        self.docker('create','--name',self.name,'--pull=never','--platform','linux/amd64','--network','none','--security-opt','no-new-privileges','--cap-drop','NET_RAW','--pids-limit','512','--memory',self.memory,'--cpus',self.cpus,'--init','--entrypoint','/bin/sh',self.image_id,'-c','while :; do sleep 3600; done')
        self.created=True
        info=json.loads(self.docker('inspect',self.name))[0]; h=info['HostConfig']
        require(not h['Privileged'] and not info['Mounts'] and h['NetworkMode']=='none','Unsafe container configuration')
        for var in info['Config'].get('Env',[]):
            key,_,value=var.partition('=')
            require(not(value and re.search(r'API_KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL',key,re.I)),'Credential-like image environment variable: '+key)
        self.docker('start',self.name)
        uid=self.docker('exec',self.name,'id','-u'); gid=self.docker('exec',self.name,'id','-g')
        require(uid!='0','Image defaults to root; refusing candidate execution')
        self.docker('exec',self.name,'test','!','-S','/var/run/docker.sock')
        self.docker('exec','-u','0',self.name,'mkdir','-p','/workspace')
        self.docker('exec',self.name,'test','!','-e',self.repo_path)
        self.docker('cp',str(self.snapshot),self.name+':'+self.repo_path,timeout=1800)
        self.docker('exec','-u','0',self.name,'chown','-R',uid+':'+gid,self.repo_path,timeout=1800)
        require(self.execute('git rev-parse HEAD')['stdout'].strip()==self.task['repo_commit'],'Container commit mismatch')
        return self
    def stop(self):
        if self.created:
            self.docker('rm','-f',self.name,timeout=120); self.created=False


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root',type=Path,default=Path.cwd()); ap.add_argument('--condition',choices=['rgkp','initial','no_skill'],default='rgkp')
    ap.add_argument('--results-dir',type=Path); ap.add_argument('--tasks',nargs='+'); ap.add_argument('--workers',type=int,default=2)
    ap.add_argument('--execute',action='store_true'); ap.add_argument('--diagnose-incomplete',action='store_true',help='Run tests on incomplete execution artifacts, but keep original not_evaluated status')
    ap.add_argument('--memory',default='4g'); ap.add_argument('--cpus',default='2'); a=ap.parse_args()
    root=a.root.resolve(); require(1<=a.workers<=4,'workers must be 1..4')
    if a.condition!='rgkp' and not a.results_dir: ap.error('--results-dir required for other conditions')
    src=(a.results_dir or root/'results/frozen11_with_skill_review_v1/batch1').resolve()
    restored=root/'offline_validation/restored_v2'/a.condition
    sys.path.insert(0,str(root)); import restore_frozen11_offline_v2_1 as rr
    # The original review runner used legacy infrastructure. Do not load .env or any agent factory.
    os.environ['RGKP_INFRA_REVISION']='legacy'
    for key in ('ANTHROPIC_API_KEY','OPENAI_API_KEY','CLAUDE_CODE_OAUTH_TOKEN','OPENAI_API_TOKEN'):
        os.environ.pop(key,None)
    from evaluation_private import evaluator as ev
    # The supplied source omitted these imports. Supply missing globals in memory only;
    # leave original file and verdict semantics untouched.
    injected=[]
    for mod in (hashlib,json,re,shlex,uuid):
        if not hasattr(ev,mod.__name__): setattr(ev,mod.__name__,mod); injected.append(mod.__name__)
    meta={t['task_id']:t for t in read(root/'metadata/batch1.json')}
    cohort=sorted(p.name for p in src.iterdir() if p.is_dir()); require(len(cohort)==47 if a.condition=='rgkp' and not a.results_dir else bool(cohort),'Unexpected cohort')
    tasks=sorted(set(a.tasks or cohort)); require(set(tasks)<=set(cohort),'Task not in cohort')
    out=root/'offline_validation/benchmark_results'/a.condition/(str(time.time_ns())+'-'+uuid.uuid4().hex[:8]); out.mkdir(parents=True)
    scratch=root/'offline_validation/validation_runs'; scratch.mkdir(parents=True,exist_ok=True)
    images={}; rows=[]
    for tid in tasks:
        t=meta[tid]; p=src/tid; ws=restored/tid; d=dict(task_id=tid,status='READY',execution_complete=(p/'complete.json').is_file()); rows.append(d)
        try:
            require(t['repo_source']=='git','Embedded repo not supported'); spec=read(p/'spec.json'); e=read(p/'evidence.json'); before=read(p/'initial_repository.json'); patch=p/'changes.diff'
            require(spec['task']==tid and sha(p/'task.md')==spec['task_sha']==sha(root/t['task_file']),'Task mismatch')
            require(before['exit_code']==0 and before['stdout'].splitlines()==[t['repo_commit']],'Base mismatch')
            require(not(e.get('truncated') or e.get('binary_diff_present') or e.get('omitted_untracked')),'Incomplete patch evidence')
            d.update(patch_sha256=sha(patch),artifact_completeness='UNKNOWN_IGNORED_FILES' if e.get('ignored_files_not_collected') else 'UNKNOWN_OTHER_ARTIFACTS',commit=t['repo_commit'])
            if d['execution_complete']: require(read(p/'complete.json')['evidence_sha']==d['patch_sha256'],'Patch hash mismatch')
            require(ws.is_dir() and not ws.is_symlink(),'Missing restored workspace'); rr.verify(ws,t['repo_commit'],patch.read_bytes(),d)
            ev.check_config(t); cfg=ev.get_config(t); require(bool(cfg),'No configured checks')
            v=ev.get_verifier(t); d['verifier_sha256']={f.name:sha(f) for f in [v]+sorted(x for x in v.parent.glob('*.py') if not x.name.startswith('test_'))}; d['evaluation_config']=cfg
            image=t['docker_image']
            if image not in images:
                info=json.loads(subprocess.check_output(['docker','image','inspect',image],text=True,timeout=30))[0]; require(info['Os']=='linux' and info['Architecture']=='amd64','Wrong image architecture'); images[image]=info['Id']
            d['image_id']=images[image]
        except Exception as ex: d.update(status='evaluation_error',reason=str(ex))
        print(tid,d['status'],d.get('reason',''),flush=True)
    save(out/'preflight.json',rows)
    save(out/'run_manifest.json',dict(condition=a.condition,tasks=tasks,full_cohort=tasks==cohort,network='none',additional_llm_api_calls=0,images=images,evaluator_sha256=sha(root/'evaluation_private/evaluator.py'),config_sha256=sha(root/'evaluation_private/configs/benchmark_batch1_final.yaml'),runner_sha256=sha(Path(__file__)),in_memory_missing_imports=injected,infra_revision='legacy',original_execution_image_ids_not_proven=True,resources=dict(memory=a.memory,cpus=a.cpus,workers=a.workers)))
    if not a.execute:
        print('PREFLIGHT:',dict(collections.Counter(d['status'] for d in rows)),'REPORT:',out); return
    def run(d):
        tid=d['task_id']; t=meta[tid]; p=src/tid; target=out/tid; target.mkdir(); env=None
        try:
            if d['status']!='READY': return d
            if not d['execution_complete'] and not a.diagnose_incomplete:
                d.update(status='not_evaluated',reason='Agent execution incomplete (original evaluator policy)'); return d
            with tempfile.TemporaryDirectory(prefix='benchmark-'+tid+'-',dir=scratch) as td:
                work=Path(td)/'repo'; owner,name=t['repo_url'].rstrip('/').split('/')[-2:]; base=root/'repositories'/f'{owner}__{name.removesuffix(".git")}__{t["repo_commit"]}'
                require(not rr.git('-C',base,'status','--porcelain'),'Original source dirty')
                rr.git('clone','--no-local','--no-checkout','--',base,work); rr.git('-C',work,'checkout','--detach',t['repo_commit'])
                patch=p/'changes.diff'; require(sha(patch)==d['patch_sha256'],'Patch changed after preflight')
                if patch.read_bytes().strip(): rr.git('-C',work,'apply','--check','--whitespace=nowarn',patch); rr.git('-C',work,'apply','--whitespace=nowarn',patch)
                rr.verify(work,t['repo_commit'],patch.read_bytes(),d)
                env=OfflineEnvironment(t,d['image_id'],work,a.memory,a.cpus)
                try:
                    env.start(); result=ev.evaluate(env,t,target,{'execution_completed':True}); d['evaluation']=result
                    require(result.get('status') in ('pass','fail','evaluation_error'),'Unknown evaluator status')
                    if result.get('verifier_sha256'): require(result['verifier_sha256']==d['verifier_sha256'],'Verifier changed after preflight')
                    d['status']=result['status'] if d['execution_complete'] else 'not_evaluated'
                    # Preserve the original verdict, but flag apparent offline dependency
                    # failures for separate human review (not proof of attribution).
                    logs='\n'.join(str(c.get(k,'')) for c in result.get('checks',[]) for k in ('stdout','stderr','reason','error_messages'))
                    d['offline_dependency_suspected']=bool(re.search(r'EAI_AGAIN|ENETUNREACH|network is unreachable|temporary failure in name resolution|could not resolve host|connection refused|no matching distribution found|ModuleNotFoundError|Could not resolve dependencies|npm ERR! code ENOTFOUND|npm error code ENOTFOUND|Could not resolve hostname',logs,re.I))
                    if not d['execution_complete']: d['diagnostic_status']=result['status']
                finally: env.stop()
        except Exception as ex: d.update(status='evaluation_error',reason=str(ex))
        finally:
            save(target/'result.json',d); print('RESULT',tid,d['status'],d.get('reason',''),flush=True)
        return d
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as pool: results=list(pool.map(run,rows))
    counts=dict(collections.Counter(d['status'] for d in results)); n=len(results); passed=counts.get('pass',0); failed=counts.get('fail',0)
    summary=dict(total_tasks=n,statuses=counts,verified_pass_fraction_all=passed/n,pass_fraction_among_adjudicated=passed/(passed+failed) if passed+failed else None,unresolved=n-passed-failed,offline_dependency_suspected=sum(bool(d.get('offline_dependency_suspected')) for d in results),additional_llm_api_calls=0,note='Reconstructed artifact evaluation; original verifier thresholds, offline network differs from original bridge. Errors and incomplete executions kept separate; not directly comparable to historical results without protocol matching.')
    save(out/'task_results.json',results); save(out/'summary.json',summary); print('SUMMARY:',json.dumps(summary)); print('REPORT:',out)
if __name__=='__main__': main()
