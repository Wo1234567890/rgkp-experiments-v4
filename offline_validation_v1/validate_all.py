#!/usr/bin/env python3
"""Offline, task-specific evidence screening. Python 3.9+ host, local Docker images only."""
import argparse, collections, concurrent.futures, csv, hashlib, json, os, shutil, subprocess, tempfile, time, uuid
from pathlib import Path
import restoration_reference as rr

HERE=Path(__file__).resolve().parent
PROFILES=json.loads((HERE/'acceptance_criteria.json').read_text())
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def dump(p,x): p.write_text(json.dumps(x,ensure_ascii=False,indent=2)+'\n')
def require(ok,msg):
    if not ok: raise ValueError(msg)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root',type=Path,default=Path.cwd())
    ap.add_argument('--condition',choices=['rgkp','no_skill','initial'],default='rgkp')
    ap.add_argument('--results-dir',type=Path,help='Condition-specific batch1 evidence directory; required for non-RGKP conditions')
    ap.add_argument('--workers',type=int,default=2)
    ap.add_argument('--tasks',nargs='+',choices=sorted(PROFILES),help='Optional subset; never silently exclude a task from full runs')
    ap.add_argument('--execute',action='store_true',help='Run local Docker tests; otherwise preflight only')
    ap.add_argument('--memory',default='4g',help='Per-container RAM cap')
    ap.add_argument('--cpus',default='2',help='Per-container CPU cap')
    a=ap.parse_args(); root=a.root.resolve()
    require(1<=a.workers<=4,'Use 1 to 4 workers')
    if a.condition!='rgkp' and not a.results_dir: ap.error('--results-dir required for historical conditions')
    evidence=(a.results_dir or root/'results/frozen11_with_skill_review_v1/batch1').resolve()
    restored=root/'offline_validation/restored_v2'/a.condition
    tasks=sorted(set(a.tasks or PROFILES))
    if not a.tasks: require(len(tasks)==47,'Expected all 47 registered task IDs')
    # Docker image IDs are pinned at the beginning of each run; no pull permitted.
    images={}
    for image in sorted({PROFILES[t]['docker_image'] for t in tasks}):
        try:
            r=subprocess.run(['docker','image','inspect',image],capture_output=True,text=True,timeout=30)
            if r.returncode: raise RuntimeError(r.stderr.strip())
            info=json.loads(r.stdout)[0]
            require(info.get('Architecture')=='amd64' and info.get('Os')=='linux','Image not linux/amd64')
            images[image]={'id':info['Id'],'repo_digests':info.get('RepoDigests',[]),'architecture':info.get('Architecture')}
        except Exception as e: images[image]={'error':str(e)}
    def inspect(t,replay=False):
        p=PROFILES[t]; src=evidence/t; ws=restored/t
        d={'task_id':t,'condition':a.condition,'commit':p['repo_commit'],'image':p['docker_image'],'image_info':images[p['docker_image']],'workspace':str(ws),'execution_complete':(src/'complete.json').is_file(),'screening_verdict':'UNVERIFIED','final_verdict':'NOT_ADJUDICATED','checks':[]}
        try:
            require(src.is_dir() and ws.is_dir() and not ws.is_symlink(),'Missing evidence or restored workspace')
            require(sha(src/'task.md')==p['task_sha256'],'Task description hash mismatch')
            spec=json.loads((src/'spec.json').read_text()); require(spec['task']==t and spec['task_sha']==p['task_sha256'],'Spec mismatch')
            before=json.loads((src/'initial_repository.json').read_text()); require(before['exit_code']==0 and before['stdout'].splitlines()==[p['repo_commit']],'Initial commit evidence mismatch')
            e=json.loads((src/'evidence.json').read_text()); d['evidence']=e
            require(not(e.get('truncated') or e.get('binary_diff_present') or e.get('omitted_untracked')),'Saved patch incomplete')
            patch=(src/'changes.diff').read_bytes(); d['patch_sha256']=hashlib.sha256(patch).hexdigest(); d['no_diff']=not bool(patch.strip())
            d['source_patch_hash_verified']=False
            if d['execution_complete']:
                require(json.loads((src/'complete.json').read_text())['evidence_sha']==d['patch_sha256'],'Source patch hash mismatch'); d['source_patch_hash_verified']=True
            require(rr.git('-C',ws,'rev-parse','HEAD').decode().strip()==p['repo_commit'],'Restored commit mismatch')
            require('id' in d['image_info'],'Local image unavailable: '+str(d['image_info']))
            if replay: rr.verify(ws,p['repo_commit'],patch,d)
            d['status']='READY'
        except Exception as e: d.update(status='BLOCKED',reason=str(e))
        return d
    if not a.execute:
        rows=[inspect(t) for t in tasks]
        for d in rows: print(d['task_id'],d['status'],d.get('reason',''),flush=True)
        print('SUMMARY:',dict(collections.Counter(d['status'] for d in rows)))
        print('Preflight only. No task verdicts, no agent/verifier/API calls.'); return
    # Each invocation gets an immutable, separate report directory. Never overwrite previous runs.
    runid=f'{time.time_ns()}-{uuid.uuid4().hex[:8]}'
    out=root/'offline_validation/validation_results'/a.condition/runid; out.mkdir(parents=True)
    scratch=root/'offline_validation/validation_runs'; scratch.mkdir(parents=True,exist_ok=True)
    dump(out/'run_manifest.json',{'condition':a.condition,'tasks':tasks,'full_cohort':not bool(a.tasks),'profile_sha256':sha(HERE/'acceptance_criteria.json'),'worker_sha256':sha(HERE/'worker.py'),'runner_sha256':sha(Path(__file__)),'restoration_reference_sha256':sha(HERE/'restoration_reference.py'),'images':images,'resources':{'memory':a.memory,'cpus':a.cpus,'workers':a.workers},'network':'none','verifier_executed':False,'llm_api_executed':False,'mode':'partial evidence screening, not final task evaluation'})
    def execute(t):
        d=inspect(t,replay=True); p=PROFILES[t]; name='rgkp-offline-'+uuid.uuid4().hex[:16]
        if d['status']!='READY': return d
        try:
            with tempfile.TemporaryDirectory(prefix=t+'-',dir=scratch) as temp:
                work=Path(temp)/'work'
                # Symlinks are preserved, not traversed. No shared .git object references enter the container.
                shutil.copytree(d['workspace'],work,symlinks=True,ignore=shutil.ignore_patterns('.git'))
                cmd=['docker','run','--rm','--name',name,'--pull=never','--platform','linux/amd64','--network','none','--cap-drop','ALL','--security-opt','no-new-privileges','--read-only','--pids-limit','256','--memory',a.memory,'--cpus',a.cpus,'--init','--user',f'{os.getuid()}:{os.getgid()}','--tmpfs','/tmp:rw,exec,nosuid,nodev,size=1g','--mount',f'type=bind,src={work},dst=/work','--mount',f'type=bind,src={HERE},dst=/validator,readonly','--workdir','/work','--entrypoint','/bin/sh',d['image_info']['id'],'-c','exec env -i PATH="$PATH" HOME=/tmp TMPDIR=/tmp LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 python3 -I -B /validator/worker.py "$1"','offline-validation',t]
                # Container is explicitly stopped on timeout; subprocess timeout alone is insufficient.
                d['docker_command']=cmd
                try:
                    r=subprocess.run(cmd,capture_output=True,text=True,errors='replace',timeout=p['timeout_sec'])
                    d['container_exit_code']=r.returncode; d['container_stderr']=r.stderr[-64000:]
                    if r.returncode!=0: raise RuntimeError('Docker/worker exit '+str(r.returncode)+': '+r.stderr[-1500:])
                    result=json.loads(r.stdout); require(result['task_id']==t,'Worker task ID mismatch')
                    d.update(result); d['status']='SCREENED'
                except subprocess.TimeoutExpired:
                    d.update(status='INFRA_ERROR',reason='Container timeout')
                finally:
                    subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
        except Exception as e: d.update(status='INFRA_ERROR',reason=str(e))
        return d
    rows=[]
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
        futures={ex.submit(execute,t):t for t in tasks}
        for f in concurrent.futures.as_completed(futures):
            t=futures[f]
            try: d=f.result()
            except Exception as e: d={'task_id':t,'condition':a.condition,'status':'INFRA_ERROR','reason':str(e),'screening_verdict':'UNVERIFIED','final_verdict':'NOT_ADJUDICATED','checks':[]}
            rows.append(d); dump(out/(t+'.json'),d)
            c=collections.Counter(x['status'] for x in d.get('checks',[]))
            print(t,d['status'],d.get('screening_verdict'),dict(c),d.get('reason',''),flush=True)
    rows.sort(key=lambda x:x['task_id']); dump(out/'task_results.json',rows)
    fields=['task_id','condition','status','screening_verdict','final_verdict','execution_complete','no_diff','source_patch_hash_verified','patch_content_verified','pass_checks','fail_checks','unverified_checks','reason']
    with (out/'summary.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fields); w.writeheader()
        for d in rows:
            c=collections.Counter(x['status'] for x in d.get('checks',[])); r={k:d.get(k,'') for k in fields}; r.update(pass_checks=c['PASS'],fail_checks=c['FAIL'],unverified_checks=c['UNVERIFIED']); w.writerow(r)
    with (out/'criterion_results.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,['task_id','criterion','kind','status','detail']); w.writeheader()
        for d in rows:
            for c in d.get('checks',[]): w.writerow({'task_id':d['task_id'],**{k:c.get(k,'') for k in ('criterion','kind','status','detail')}})
    summary={'total_tasks':len(tasks),'statuses':dict(collections.Counter(d['status'] for d in rows)),'screening_verdicts':dict(collections.Counter(d.get('screening_verdict','UNVERIFIED') for d in rows)),'criterion_statuses':dict(collections.Counter(c['status'] for d in rows for c in d.get('checks',[]))),'tasks_with_independent_checks':sum(any(c.get('kind')=='independent' for c in d.get('checks',[])) for d in rows),'final_task_pass_rate':None,'additional_llm_api_calls':0,'note':'No final PASS verdicts: remaining requirements require independent adjudication. Do not report screening counts as benchmark pass rate.'}
    dump(out/'summary.json',summary); print('\nSUMMARY:',json.dumps(summary,ensure_ascii=False),flush=True); print('REPORT:',out)
if __name__=='__main__': main()
