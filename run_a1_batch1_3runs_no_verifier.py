#!/usr/bin/env python3
"""A1 Batch1: 3 independent executions, no verifier, no dollar cap.
Preserve stopped-container filesystem as a local Docker image before removal.
Never automatically retry a started attempt or overwrite an existing result.
"""
import argparse, hashlib, json, os, shutil, subprocess, sys, uuid, fcntl, time
from pathlib import Path
from collections import Counter

ROOT=Path(__file__).resolve().parent
os.chdir(ROOT)
os.environ['RGKP_MODEL_CONFIG']='models.yaml'
os.environ['RGKP_INFRA_REVISION']='legacy'
SKILLS=ROOT/'results/ablation_e2_v1/a1_without_repository_assessment/batch1'
OUT=ROOT/'results/ablation_e2_v1/a1_execution/batch1'
MODEL='claude-haiku-4-5-20251001'

def require(ok,msg):
    if not ok: raise RuntimeError(msg)
def read(p): return json.loads(p.read_text())
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def tsha(s): return hashlib.sha256(s.encode()).hexdigest()
def save(p,d):
    tmp=p.with_name(p.name+'.tmp'); tmp.write_text(json.dumps(d,indent=2,ensure_ascii=False)+'\n'); tmp.replace(p)
def docker(*args): return subprocess.check_output(['docker',*args],text=True).strip()
def inspect_image(image): return json.loads(docker('image','inspect',image))[0]
def image_credentials(info):
    return any(x.partition('=')[0] in ('ANTHROPIC_API_KEY','OPENAI_API_KEY') and x.partition('=')[2] for x in info.get('Config',{}).get('Env',[]) or [])

def preflight():
    from dotenv import load_dotenv
    from utils.model_config import load_model_config
    from utils import infra1_runtime
    from docker.environment import DockerEnvironment
    import run_add_uint_haiku_frozen11_unlimited as u
    load_dotenv(ROOT/'.env'); require(os.getenv('ANTHROPIC_API_KEY'),'Missing API key')
    require(not infra1_runtime.active() and infra1_runtime.permission_mode()=='dontAsk','Expected original legacy/dontAsk protocol')
    m=load_model_config()['models']; require(m['target_agent']['model_id']==MODEL,'Wrong target model')
    agent,run_agent,fingerprint=u.unlimited_agent()
    tasks=read(ROOT/'metadata/batch1.json'); require(len(tasks)==len({t['task_id'] for t in tasks})==49,'Wrong batch membership')
    require({p.parent.name for p in SKILLS.glob('*/manifest.json')}=={t['task_id'] for t in tasks},'A1 cohort mismatch')
    entries=[]
    for t in sorted(tasks,key=lambda t:t['task_id']):
        tid=t['task_id']; d=SKILLS/tid; mf=read(d/'manifest.json'); skill=(d/'refined.md').read_text(); text=(ROOT/t['task_file']).read_text()
        require(mf['task_id']==tid and mf['batch']=='batch1' and mf['variant']=='a1_without_repository_assessment' and skill.strip() and tsha(skill)==mf['refined_sha'],'A1 mismatch '+tid)
        require(sha(d/'decisions.json')==mf['decisions_sha256'],'A1 decisions changed '+tid)
        for name,h in mf['source_hashes'].items():
            p=(ROOT/name).resolve(); require(p.is_relative_to(ROOT) and sha(p)==h,'Source artifact mismatch '+name)
        source=ROOT/'trajectories/no_skill/batch1'/tid/mf['source_run']; sm=read(source/'metrics.json'); se=read(source/'environment.json')
        require((source/'task.md').read_text()==text and sm['requested_model']==sm['actual_model']==MODEL and sm['execution_completed'] is True,'Source mismatch '+tid)
        special=tid=='add-uint-support'; require(special==(t['repo_source']=='docker_image'),'Unexpected embedded task')
        require(read(source/'metadata.json')==(u.adapted() if special else t),'Source metadata mismatch '+tid)
        env=(u.env_class() if special else DockerEnvironment)(t)
        require(env.platform=='linux/amd64' and env.image_id==se['image_id'] and env.repo_path==se['repo_path'],'Environment mismatch '+tid)
        require(not image_credentials(inspect_image(env.image_id)),'Base image contains credentials '+tid)
        if special: u.verify_snapshot()
        else:
            require(env.snapshot.is_dir(),'Missing repository '+tid)
            require(subprocess.check_output(['git','-C',str(env.snapshot),'rev-parse','HEAD'],text=True).strip()==t['repo_commit'],'Commit mismatch '+tid)
            require(not subprocess.check_output(['git','-C',str(env.snapshot),'status','--porcelain'],text=True).strip(),'Dirty snapshot '+tid)
        cfg={'batch':'batch1','condition':'a1_without_repository_assessment','task_id':tid,'source_no_skill_run':mf['source_run'],'source_tag':mf['source_tag'],'skill_sha256':tsha(skill),'a1_manifest_sha256':sha(d/'manifest.json'),'task_sha256':tsha(text),'model':MODEL,'model_config_sha256':sha(ROOT/'configs/models.yaml'),'agent_sha256':sha(ROOT/'agents/claude_agent.py'),'docker_environment_sha256':sha(ROOT/'docker/environment.py'),'runner_sha256':sha(Path(__file__)),'agent_run_adaptation':fingerprint,'budget_usd':None,'budget_cap_enforced':False,'timeout_sec':int(t.get('timeout_sec') or 1800),'image_id':env.image_id,'platform':env.platform,'repo_path':env.repo_path,'permission_mode':'dontAsk','infra_revision':'legacy','skill_delivery':'inline_prompt','verifier_executed':False,'formal_evaluation_approved':False,'container_user_override':'dev' if special else None}
        entries.append((t,skill,text,cfg))
    return entries,agent,run_agent,u

def verify_saved(d,cfg):
    require(read(d/'execution_config.json')==cfg,'Existing run configuration differs: '+str(d))
    if not (d/'manifest.json').exists(): return 'incomplete_preserved'
    m=read(d/'manifest.json'); require(m['verifier_executed'] is False,'Unexpected verifier state')
    for n,h in m['artifact_sha256'].items(): require(sha(d/n)==h,'Saved artifact changed '+str(d/n))
    i=inspect_image(m['snapshot_image_id']); require(i['Id']==m['snapshot_image_id'] and i['Config']['Labels'].get('rgkp.execution_id')==cfg['execution_id'],'Snapshot mismatch')
    return 'saved_completed' if m['execution_completed'] else 'saved_agent_failure'

def execute(entry,rep,agent,run_agent,u):
    from docker.environment import DockerEnvironment
    from evaluation_private.evaluator import ensure_tests_empty
    t,skill,text,basecfg=entry; tid=t['task_id']; d=OUT/tid/f'run_{rep:02d}'
    cfg={**basecfg,'replicate':rep,'execution_id':f'a1-batch1-{tid}-{rep:02d}'}
    if d.exists(): return verify_saved(d,cfg)
    require(shutil.disk_usage(ROOT).free>=20*1024**3,'Host free disk below 20 GiB; stop safely')
    d.mkdir(parents=True,exist_ok=False); save(d/'execution_config.json',cfg); save(d/'metadata.json',t)
    (d/'task.md').write_text(text); (d/'SKILL.md').write_text(skill)
    prompt=text.rstrip()+'\n\nAdditional skill guidance for this task:\n\n'+skill; (d/'prompt.txt').write_text(prompt)
    special=tid=='add-uint-support'; env=(u.env_class() if special else DockerEnvironment)(t)
    snapshot_ok=False; error=None; metrics={}; started=False
    try:
        env.start(); started=True
        info=json.loads(docker('inspect',env.name))[0]; hc=info['HostConfig']; require(not hc['Privileged'] and not info['Mounts'] and hc.get('NetworkMode')!='host' and hc.get('PidMode')!='host','Unexpected container privileges or mounts')
        require(docker('exec',env.name,'id','-u')!='0','Unexpected root user'); require(subprocess.run(['docker','exec',env.name,'test','!','-S','/var/run/docker.sock']).returncode==0,'Docker socket exposed')
        require(env.image_id==cfg['image_id'],'Container image mismatch')
        save(d/'environment.json',{'container':env.name,'image_id':env.image_id,'platform':env.platform,'repo_path':env.repo_path,'budget_usd':None,'verifier_executed':False,'container_user':docker('exec',env.name,'id','-un')})
        ensure_tests_empty(env,t) # absence check only; never calls evaluate
        before=env.execute(u.CHECK if special else 'git rev-parse HEAD && git status --short',timeout=600); save(d/'initial_repository.json',before)
        if special: require(u.check_result(before)==u.verify_snapshot()['initial_status_sha256'],'Embedded baseline mismatch')
        else: require(before['exit_code']==0 and before['stdout'].splitlines()==[t['repo_commit']],'Initial repository mismatch')
        save(d/'agent_started.json',{'time_unix':time.time()})
        try:
            metrics=run_agent(agent,environment=env,prompt=prompt,output_dir=d,timeout=cfg['timeout_sec'],budget=None)
            require(isinstance(metrics,dict),'Missing metrics')
            save(d/'metrics.json',{**metrics,'verifier_executed':False,'budget_usd':None})
        except BaseException as e:
            error=e
            if (d/'metrics.json').exists(): metrics=read(d/'metrics.json')
            save(d/'agent_error.json',{'type':type(e).__name__,'message':str(e)})
        # Stop all container processes before snapshot, including possible timed-out agent.
        docker('stop','--time','10',env.name)
        # Whole filesystem is authoritative; Docker commit excludes mounts (checked above).
        tag='rgkp-a1-snapshot:'+cfg['execution_id']+'-'+uuid.uuid4().hex[:8]
        save(d/'snapshot_pending.json',{'tag':tag,'container':env.name})
        iid=docker('commit','--change','LABEL rgkp.execution_id='+cfg['execution_id'],env.name,tag)
        im=inspect_image(iid); require(im['Id']==iid and im['Config']['Labels'].get('rgkp.execution_id')==cfg['execution_id'] and not image_credentials(im),'Snapshot verification failed')
        save(d/'repository_snapshot.json',{'type':'local_docker_image','image_id':iid,'tag':tag,'base_image_id':env.image_id,'repo_path':env.repo_path,'portable_archive_created':False,'verifier_executed':False})
        # Snapshot preserves binary, untracked, ignored and non-repository files too.
        # No patch generation on dirty PyTorch baseline; snapshot is exact filesystem artifact.
        if not special:
            cmd=['docker','run','--rm','--pull=never','--platform',env.platform,'--network','none','--entrypoint','/bin/sh','-w',env.repo_path,iid,'-c','git status --short >&2; git add -N -- . && git diff --binary HEAD']
            try:
                with (d/'changes.patch').open('wb') as f,(d/'git_status_and_patch_stderr.txt').open('wb') as err:
                    r=subprocess.run(cmd,stdout=f,stderr=err,timeout=600)
                save(d/'patch_status.json',{'exit_code':r.returncode,'authoritative_artifact':'repository_snapshot.json'})
            except Exception as e: save(d/'patch_status.json',{'error':str(e),'authoritative_artifact':'repository_snapshot.json'})
        else: save(d/'patch_status.json',{'skipped':'dirty embedded baseline; full snapshot is authoritative'})
        files={p.name:sha(p) for p in d.iterdir() if p.is_file() and p.name not in ('manifest.json',)}
        save(d/'manifest.json',{'execution_id':cfg['execution_id'],'execution_completed':metrics.get('execution_completed') is True,'snapshot_image_id':iid,'snapshot_tag':tag,'verifier_executed':False,'evaluation_status':'pending','pass':None,'artifact_sha256':files})
        snapshot_ok=True
    except BaseException as e:
        save(d/'execution_error.json',{'type':type(e).__name__,'message':str(e),'container':env.name,'container_preserved':bool(env.created and not snapshot_ok)})
        raise
    finally:
        if snapshot_ok: env.stop()
        elif env.created: print('PRESERVED CONTAINER (DO NOT REMOVE):',env.name,flush=True)
    if isinstance(error,KeyboardInterrupt): raise error
    return 'saved_completed' if metrics.get('execution_completed') is True else 'saved_agent_failure'

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--execute',action='store_true'); p.add_argument('--first-one',action='store_true',help='Only first task/run as smoke test'); args=p.parse_args()
    entries,agent,run_agent,u=preflight(); print('PREFLIGHT PASSED: 49 tasks, 147 executions; no verifier, no dollar cap',flush=True)
    if not args.execute: return
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/'.cohort.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        counts=Counter(); jobs=[(e,r) for e in entries for r in range(1,4)]; jobs=jobs[:1] if args.first_one else jobs
        for i,(entry,r) in enumerate(jobs,1):
            tid=entry[0]['task_id']; print(f'[{i}/{len(jobs)}] {tid} run_{r:02d}',flush=True)
            try: status=execute(entry,r,agent,run_agent,u)
            except KeyboardInterrupt: raise
            except Exception as e:
                print('ERROR:',str(e),flush=True); counts['error_preserved']+=1
                # Stop on infrastructure/snapshot failure rather than risk further paid work.
                save(OUT/'progress.json',dict(counts)); raise
            counts[status]+=1; print(status,flush=True); save(OUT/'progress.json',dict(counts))
        print('EXECUTION SUMMARY:',dict(counts),'; verifier pending',flush=True)
if __name__=='__main__': main()
