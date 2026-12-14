#!/usr/bin/env python3
"""47 frozen skills: one solver run each; no benchmark verifier or judge API.
Run from rgkp-experiments-v4 using the existing project virtualenv.
"""
import argparse, fcntl, json, os, subprocess, sys
from pathlib import Path
import run_remaining40_haiku_frozen11_parallel as gen

ROOT=gen.ROOT
OUT=ROOT/'results/frozen11_with_skill_review_v1'
TAGS=(gen.PRIOR_TAG,gen.TAG)
MODEL=gen.MODEL
BUDGET=.5
LIMIT=2_000_000

def inventory():
    tasks=gen.read(ROOT/'metadata/batch1.json')
    gen.require(len(tasks)==49 and len({t['task_id'] for t in tasks})==49,'Unexpected metadata')
    found={}
    for tag in TAGS:
        for p in (ROOT/'results/v4'/tag/'batch1').glob('*/manifest.json'):
            tid=p.parent.name
            gen.require(tid not in found,'Duplicate final '+tid)
            path,rid=gen.checked_final(tid,tag)
            spec=gen.read(path/'spec.json')
            found[tid]=(path,rid,spec)
    gen.require(len(found)==47,'Expected exactly 47 final skills')
    gen.require({t['task_id'] for t in tasks}-set(found)=={'linkerd-patterns','add-uint-support'},'Unexpected missing tasks')
    rows=[]
    for t in sorted(tasks,key=lambda t:t['task_id']):
        tid=t['task_id']
        if tid not in found: continue
        p,rid,spec=found[tid]
        gen.require(spec['commit']==t['repo_commit'] and spec['task_sha']==gen.tsha((ROOT/t['task_file']).read_text()),'Task provenance mismatch '+tid)
        gen.require(spec['models']['target_agent']['model_id']==MODEL,'Wrong target model '+tid)
        rows.append((t,p,rid))
    return rows

def docker(env,*args,allowed=(0,)):
    r=subprocess.run(['docker','exec','-w',env.repo_path,env.name,*args],stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=180)
    gen.require(r.returncode in allowed,'Evidence command failed: '+str(args[:2])+' '+r.stderr.decode(errors='replace')[:500])
    return r.stdout

def collect(env,p):
    status=docker(env,'git','status','--porcelain=v1','--untracked-files=all')
    (p/'status.txt').write_bytes(status)
    tracked=docker(env,'git','diff','--no-ext-diff','--no-textconv','HEAD','--')
    files=docker(env,'git','ls-files','--others','--exclude-standard','-z').split(b'\0')
    report=bytearray(tracked); omitted=[]
    for raw in filter(None,files):
        name=os.fsdecode(raw)
        if len(report)>=LIMIT:
            omitted.append(name); continue
        part=docker(env,'git','diff','--no-index','--no-ext-diff','--no-textconv','--','/dev/null',name,allowed=(0,1))
        if len(report)+len(part)>LIMIT:
            omitted.append(name); continue
        report.extend(b'\n'+part)
    truncated=len(report)>LIMIT
    (p/'changes.diff').write_bytes(report[:LIMIT])
    gen.save(p/'evidence.json',{'tracked_diff_bytes':len(tracked),'untracked_files':len(list(filter(None,files))),'omitted_untracked':omitted,'truncated':truncated,'binary_diff_present':b'Binary files ' in report,'ignored_files_not_collected':True,'benchmark_verifier_executed':False,'judge_api_executed':False})

def execute(t,skill,rid,p):
    from agents.factory import create_agent
    from docker.environment import DockerEnvironment
    from evaluation_private.evaluator import ensure_tests_empty
    image=gen.check_task(t)
    task=(ROOT/t['task_file']).read_text(); content=(skill/'refined.md').read_text()
    # Keep task requirements authoritative; add the frozen skill verbatim as guidance.
    prompt=task+'\n\n## Supplemental skill guidance\n'+content
    p.mkdir(parents=True,exist_ok=False)
    (p/'task.md').write_text(task); (p/'skill.md').write_text(content)
    gen.save(p/'spec.json',{'task':t['task_id'],'source_skill':str(skill.relative_to(ROOT)),'skill_sha':gen.tsha(content),'task_sha':gen.tsha(task),'source_run':rid,'model':MODEL,'budget_parameter_usd':BUDGET,'runner_sha':gen.sha(__file__),'mode':'preliminary_code_review','prompt_sha':gen.tsha(prompt),'verifier_executed':False,'judge_api_executed':False})
    with DockerEnvironment(t) as env:
        info=json.loads(gen.run('docker','inspect',env.name))[0]; hc=info['HostConfig']
        gen.require(env.image_id==image and not hc['Privileged'] and not info['Mounts'] and hc.get('NetworkMode')!='host' and hc.get('PidMode')!='host','Unsafe or mismatched container')
        gen.require(gen.run('docker','exec',env.name,'id','-u')!='0','Root container')
        gen.require(subprocess.run(['docker','exec',env.name,'test','!','-S','/var/run/docker.sock']).returncode==0,'Docker socket exposed')
        ensure_tests_empty(env,t)  # absence check only, not verifier execution
        before=env.execute('git rev-parse HEAD && git status --short')
        gen.save(p/'initial_repository.json',before)
        gen.require(before['exit_code']==0 and before['stdout'].splitlines()==[t['repo_commit']],'Container not clean/pinned')
        try:
            m=create_agent(MODEL).run(environment=env,prompt=prompt,output_dir=p,timeout=t.get('timeout_sec') or 1800,budget=BUDGET)
            gen.require(isinstance(m,dict),'Missing solver metrics')
            m=dict(m); m['verifier_executed']=False; gen.save(p/'metrics.json',m)
        finally:
            collect(env,p)
        gen.require(m.get('actual_model')==MODEL and m.get('requested_model')==MODEL,'Solver model not verified')
        gen.require(m.get('execution_completed') is True and not m.get('timed_out') and not m.get('is_error'),'Solver execution incomplete')
        events=[json.loads(line) for line in (p/'trajectory.jsonl').read_text().splitlines() if line.strip()]
        modes={e.get('permissionMode') for e in events if e.get('type')=='system' and e.get('subtype')=='init' and e.get('permissionMode') is not None}
        gen.require(modes=={'dontAsk'},'Unexpected actual permission protocol')
    gen.save(p/'complete.json',{'status':'executed','verifier_executed':False,'judge_api_executed':False,'evidence_sha':gen.sha(p/'changes.diff')})

def export(rows):
    # Do not include the injected skill, credentials, raw prompts or raw trajectories.
    dest=ROOT/'results/frozen11_with_skill_review_v1/review_exports'; dest.mkdir(parents=True,exist_ok=True)
    for n in (1,2,3):
        parts=[]
        for t,_,_ in rows[n-1::3]:
            p=OUT/'batch1'/t['task_id']
            if not p.exists(): continue
            sections=['TASK: '+t['task_id'],'EXECUTION STATUS: '+('executed' if (p/'complete.json').is_file() else 'incomplete')]
            for name in ('task.md','status.txt','evidence.json','changes.diff'):
                if (p/name).is_file(): sections.append('===== '+name+' =====\n'+(p/name).read_text(errors='replace'))
                else: sections.append('===== '+name+' =====\nNOT AVAILABLE')
            parts.append('\n'.join(sections))
        (dest/f'review_shard_{n}.txt').write_text('\n\n'+'\n\n'+('\n'+'='*80+'\n').join(parts))
    print('Review files:',dest,'(inspect for secrets before upload). No API calls.')

def main():
    ap=argparse.ArgumentParser(description=__doc__); ap.add_argument('--shard',type=int,choices=(1,2,3)); ap.add_argument('--execute',action='store_true'); ap.add_argument('--export',action='store_true'); a=ap.parse_args()
    rows=inventory()
    if a.export:
        gen.require(not a.execute,'Export must be offline'); export(rows); return
    gen.require(a.shard is not None,'Specify --shard 1, 2 or 3')
    gen.configure()
    from agents.factory import create_agent
    from docker.environment import DockerEnvironment
    from evaluation_private.evaluator import ensure_tests_empty
    ts=rows[a.shard-1::3]; print('SHARD',a.shard,'TASKS',len(ts),flush=True)
    ready=[]
    for t,p,rid in ts:
        gen.check_task(t); dest=OUT/'batch1'/t['task_id']
        if dest.exists(): print('SKIP EXISTING (no automatic paid retry)',t['task_id'],flush=True)
        else: ready.append((t,p,rid)); print('READY',t['task_id'],flush=True)
    print('PREFLIGHT:',len(ready),'new runs; no API calls',flush=True)
    if not a.execute: return
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/f'shard{a.shard}.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        for t,skill,rid in ready:
            p=OUT/'batch1'/t['task_id']
            if p.exists(): continue
            print('EXECUTE',t['task_id'],flush=True)
            try: execute(t,skill,rid,p); print('EXECUTED',t['task_id'],flush=True)
            except Exception as e:
                p.mkdir(parents=True,exist_ok=True); gen.save(p/'error.json',{'reason':str(e)}); print('ERROR',t['task_id'],str(e),flush=True)
    print('SHARD EXECUTED:',sum((OUT/'batch1'/t['task_id']/'complete.json').is_file() for t,_,_ in ts),'/',len(ts),flush=True)

if __name__=='__main__': main()
