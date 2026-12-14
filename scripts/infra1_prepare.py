#!/usr/bin/env python3
"""Prepare task-specific candidate images and test pristine verifiers. No LLM API."""
import argparse, json, os, re, shlex, subprocess, sys, tempfile, time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from docker.environment import DockerEnvironment
from evaluation_private.evaluator import ensure_tests_empty, evaluate
from utils.infra1_runtime import manifest_path, provenance
TASKS=('implementing-agent-modes','django-patterns','prompt-engineering-patterns','nx-workspace-patterns','python-observability','python-performance-optimization','service-mesh-observability','mcp-builder','implementing-jsc-classes-zig','grafana-dashboards')
PYTHON='sha256:51d40310cdf44d00b3e383af1c4467bc460e6a3a25fedb1f9fab6a8d7b77b974'
RUST='sha256:5f29f0a207963760087f3beccdc6cd287d79fb023eaff605c02ae12afa2f44d3'
GO='sha256:b95d3df1ce4cbd4ebe05be2f9801753f211c61ea1f729fe15418341ba233d966'
REPORT=ROOT/'results/infra1'; REPORT.mkdir(parents=True,exist_ok=True)

def save(p,x):
    p.parent.mkdir(parents=True,exist_ok=True); t=p.with_suffix('.tmp'); t.write_text(json.dumps(x,indent=2,ensure_ascii=False)+'\n'); t.replace(p)

def run(args,timeout=120):
    p=subprocess.run(args,text=True,capture_output=True,timeout=timeout); return {'exit_code':p.returncode,'stdout':p.stdout,'stderr':p.stderr}

def good(r,label):
    if r['exit_code']!=0: raise RuntimeError(f'{label}: '+(r['stderr'] or r['stdout'])[-2500:])
    return r

def inspect_image(image): return json.loads(good(run(['docker','image','inspect',image]),'inspect image')['stdout'])[0]

def shell(env,cmd,logs,timeout=120,root=False):
    args=['docker','exec']+(['-u','0'] if root else [])+['-w',env.repo_path,env.name,'/bin/sh','-c',cmd]
    print('  '+cmd[:180],flush=True)
    start=time.monotonic()
    try:r=run(args,timeout)
    except subprocess.TimeoutExpired as e:
        logs.append({'command':cmd,'timeout':timeout,'wall_time_sec':time.monotonic()-start}); raise RuntimeError('Preparation command timed out: '+cmd[:160]) from e
    logs.append({'command':cmd,'wall_time_sec':time.monotonic()-start,**r}); return good(r,cmd[:100])

def git_show(repo,path):
    r=run(['git','-C',str(repo),'show','HEAD:'+path]); return r['stdout'] if r['exit_code']==0 else ''

def pin_from_lock(repo,package):
    import tomllib
    found=set()
    for f in ('uv.lock','poetry.lock','pdm.lock','libs/core/uv.lock','libs/core/poetry.lock','libs/langchain/uv.lock','libs/langchain/poetry.lock'):
        raw=git_show(repo,f)
        if raw:
            try:
                for x in tomllib.loads(raw).get('package',[]):
                    if x.get('name','').lower()==package and re.fullmatch(r'\d+\.\d+\.\d+(?:[a-z0-9.]+)?',x.get('version','')): found.add(x['version'])
            except (ValueError,TypeError): pass
    return next(iter(found)) if len(found)==1 else None

def repo_path(task):
    owner,repo=task['repo_url'].rstrip('/').split('/')[-2:]; return ROOT/'repositories'/f"{owner}__{repo.removesuffix('.git')}__{task['repo_commit']}"

def bun_pins(repo):
    found=set()
    def add(v):
        if isinstance(v,str) and re.fullmatch(r'\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?',v.strip()): found.add(v.strip())
    add(git_show(repo,'.bun-version'))
    try:
        p=json.loads(git_show(repo,'package.json')); add(p.get('engines',{}).get('bun'))
        pm=p.get('packageManager',''); add(pm[4:] if pm.startswith('bun@') else None)
    except (ValueError,AttributeError): pass
    for line in git_show(repo,'.tool-versions').splitlines():
        if line.startswith('bun '): add(line.split()[-1])
    return sorted(found)

def clean(env,task,logs):
    r=shell(env,'git rev-parse HEAD && git status --porcelain',logs)
    if r['stdout'].splitlines()!=[task['repo_commit']]: raise RuntimeError('Repository not clean/pinned')

def guard(env,logs):
    r=json.loads(good(run(['docker','inspect',env.name]),'inspect container')['stdout'])[0]
    h=r['HostConfig']
    if h.get('Privileged') or r.get('Mounts') or h.get('NetworkMode') in ('host','container') or h.get('PidMode')=='host': raise RuntimeError('Unexpected container access')
    if any(x.split('=',1)[0] in ('ANTHROPIC_API_KEY','OPENAI_API_KEY') and '=' in x and x.split('=',1)[1] for x in r['Config'].get('Env',[])): raise RuntimeError('Image contains API credential; refusing preparation')
    shell(env,'test "$(id -u)" -ne 0 && test ! -S /var/run/docker.sock && test -w .',logs)

def prepare(task,old,args):
    name=task['task_id']; logs=[]; repo=repo_path(task)
    row={'commit':task['repo_commit'],'base_image':task['docker_image'],'state':'blocked','sanity_status':'not_run','logs':logs}
    try:
        base=inspect_image(task['docker_image'])['Id']; expected=RUST if name=='python-performance-optimization' else GO if name in ('service-mesh-observability','grafana-dashboards') else PYTHON
        if base!=expected: raise RuntimeError('Base image differs from audited pilot; review rather than silently changing it')
        use=RUST if name=='nx-workspace-patterns' else base
        row.update({'original_image_id':base,'preparation_base_id':use})
        if name=='implementing-jsc-classes-zig':
            pins=bun_pins(repo); row['bun_pins']=pins
            # The Bun project may require a custom Zig fork. Never substitute an arbitrary upstream Zig.
            r=run(['git','-C',str(repo),'grep','-n','-E','ZIG_VERSION|ZIG_COMMIT|zig_version|zig-version','HEAD','--','CMakeLists.txt','cmake','scripts','.github/workflows','.tool-versions','package.json'],timeout=60)
            row['zig_version_evidence']=r['stdout'][:10000]
            raise RuntimeError('Bun/Zig build toolchain needs repo-specific version review; no arbitrary toolchain installed')
        if name=='prompt-engineering-patterns':
            version=pin_from_lock(repo,'jsonschema')
            if not version: raise RuntimeError('No unique jsonschema version in checked-in lockfiles; verify intended dependency policy')
            row['jsonschema_version']=version
        if name=='grafana-dashboards' and not args.warm_grafana: raise RuntimeError('Grafana cache preparation requires --warm-grafana')
        candidate=dict(task,docker_image=use)
        with DockerEnvironment(candidate) as env:
            guard(env,logs); clean(env,task,logs); ensure_tests_empty(env,task)
            shell(env,'claude --version && git --version && python -m pytest --version',logs)
            changed=False
            if name=='django-patterns':
                shell(env,'apt-get update && if apt-cache show libmagic1t64 >/dev/null 2>&1; then p=libmagic1t64; else p=libmagic1; fi; DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$p" && rm -rf /var/lib/apt/lists/*',logs,timeout=1200,root=True)
                shell(env,"python -c 'import ctypes.util; assert ctypes.util.find_library(\"magic\")'",logs); changed=True
            elif name=='prompt-engineering-patterns':
                shell(env,'python -m pip install --user --break-system-packages '+shlex.quote('jsonschema=='+version),logs,timeout=1200)
                shell(env,"python -c 'import jsonschema; from importlib.metadata import version; print(version(\"jsonschema\"))'",logs); changed=True
            elif name=='python-observability':
                dirs=('opentelemetry-api','opentelemetry-sdk','opentelemetry-semantic-conventions')
                for d in dirs:
                    if not (repo/d).is_dir(): raise RuntimeError('Missing pinned repo package: '+d)
                shell(env,'python -m pip install --user --break-system-packages '+' '.join('./'+d for d in dirs),logs,timeout=1200)
                shell(env,"python -c 'from opentelemetry import trace, baggage; from opentelemetry.sdk.trace import TracerProvider; from opentelemetry.sdk.trace.export import ConsoleSpanExporter'",logs); changed=True
            elif name=='nx-workspace-patterns':
                shell(env,'node --version && npm --version && rustc --version && cargo --version',logs,timeout=600)
                # Use only the package-manager version specified by the pristine repository.
                pin=nx_pnpm_pin(repo); row['pnpm_version']=pin
                shell(env,'npm install -g '+shlex.quote('pnpm@'+pin),logs,timeout=1200,root=True)
                result=shell(env,'pnpm --version',logs)
                if result['stdout'].strip().splitlines()[-1]!=pin: raise RuntimeError('pnpm version mismatch')
                changed=True
            elif name=='grafana-dashboards':
                shell(env,'go version && go mod download',logs,timeout=3600)
                shell(env,'go build ./...',logs,timeout=3600); changed=True
            elif name=='service-mesh-observability': shell(env,'go version',logs)
            elif name=='python-performance-optimization': shell(env,'rustc --version && cargo --version',logs,timeout=600)
            elif name=='mcp-builder': shell(env,'node --version && npm --version',logs)
            if changed:
                # Commit only prepared dependencies/cache, never the repository or hidden tests.
                # No Agent has been launched and no credentials were passed.
                ensure_tests_empty(env,task)
                good(run(['docker','exec','-u','0',env.name,'rm','-rf','--',env.repo_path],timeout=600),'remove copied repository')
                good(run(['docker','exec',env.name,'test','!','-e',env.repo_path]),'confirm repository removed')
                tag='rgkp-infra1/'+name+(':pnpm-candidate' if name=='nx-workspace-patterns' else ':candidate')
                good(run(['docker','commit','--pause=true',env.name,tag],timeout=1800),'commit candidate image')
                row['image_id']=inspect_image(tag)['Id']; row['image_tag']=tag
            else: row['image_id']=use
            row['state']='ready'
    except Exception as e: row['state']='blocked'; row['reason']=str(e)
    return row

def classify_sanity(summary):
    # Missing deliverables in a pristine repo are expected. Do not confuse them with missing runtime tools.
    checks=summary.get('checks',[])
    text='\n'.join(str(c.get('stdout',''))+'\n'+str(c.get('stderr','')) for c in checks)+'\n'+str(summary.get('reason',''))
    signals=('No module named','ModuleNotFoundError','failed to find libmagic','timed out','Cannot find module','E404','command not found','ImportError:','Permission denied')
    hits=[x for x in signals if x.lower() in text.lower()]
    if any(c.get('exit_code') in (125,126,127) or c.get('status')=='evaluation_error' or c.get('errors',0)>0 for c in checks): hits.append('evaluation infrastructure/error requires review')
    if summary.get('status')=='pass': hits.append('pristine repository passes all checks')
    # A build failure alone must not be the sole discriminator if the task-specific tests all pass.
    if any(c.get('method')=='unit_test' and c.get('status')=='pass' for c in checks): hits.append('pristine unit tests pass; inspect task-specific discrimination')
    status='fail' if summary.get('status')=='fail' and checks and not hits else 'needs_review'
    return status, list(dict.fromkeys(hits))

def reclassify_saved(task,row,dest):
    if row.get('state')!='ready': return row
    summary=json.loads((dest/'evaluation.json').read_text())
    meta=json.loads((dest/'sanity_metadata.json').read_text())
    expected=provenance(task)
    if not meta.get('pristine') or meta.get('agent_executed') is not False or meta.get('image_id')!=row.get('image_id') or row.get('sanity_provenance')!=expected or summary.get('instance_id')!=task['instance_id'] or summary.get('infra_revision')!='infra1' or summary.get('verifier_sha256')!=expected['verifier_sha256']:
        raise RuntimeError('Saved sanity provenance mismatch; use --sanity --retry')
    if inspect_image(row['image_id'])['Id']!=row['image_id']: raise RuntimeError('Candidate image mismatch')
    status,hits=classify_sanity(summary)
    row['sanity_status']=status; row['sanity_signals']=hits; row['sanity_reason']=None
    row['sanity_review_revision']='infra1_sanity_review1'
    save(dest/'sanity_metadata.json',{**meta,'status':status,'signals':hits,'review_revision':'infra1_sanity_review1'})
    return row

def nx_pnpm_pin(repo):
    package=json.loads(git_show(repo,'package.json'))
    pm=package.get('packageManager','')
    m=re.fullmatch(r'pnpm@(\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?)(?:\+sha\d+\.[A-Za-z0-9]+)?',pm)
    if not m: raise RuntimeError('No exact pnpm packageManager pin in pristine package.json; inspect CI before installing')
    return m.group(1)

def main():
    p=argparse.ArgumentParser(); p.add_argument('--warm-grafana',action='store_true'); p.add_argument('--sanity',action='store_true'); p.add_argument('--task',choices=TASKS,action='append'); p.add_argument('--retry',action='store_true'); p.add_argument('--reclassify-saved',action='store_true'); args=p.parse_args()
    if args.reclassify_saved and (args.sanity or args.retry or args.warm_grafana): p.error('--reclassify-saved must be used alone (optional --task)')
    os.environ['RGKP_MODEL_CONFIG']='models.yaml'; os.environ['RGKP_INFRA_REVISION']='legacy'
    tasks={t['task_id']:t for t in json.loads((ROOT/'metadata/batch1.json').read_text())}
    path=manifest_path(); manifest=json.loads(path.read_text()) if path.exists() else {'revision':'infra1','tasks':{}}
    for name in args.task or TASKS:
        task=tasks[name]; key=task['instance_id']; old=manifest['tasks'].get(key,{})
        print('\n=== '+name+' ===',flush=True)
        if args.reclassify_saved:
            row=old
            if row.get('state')!='ready': print('BLOCKED: prepare image first',flush=True); continue
            os.environ['RGKP_INFRA_REVISION']='infra1'
            try:
                row=reclassify_saved(task,row,REPORT/name/'pristine')
            except Exception as e:
                row['sanity_status']='needs_review'; row['sanity_reason']=str(e)
            finally: os.environ['RGKP_INFRA_REVISION']='legacy'
        elif args.sanity:
            row=old
            if row.get('state')!='ready': print('BLOCKED: prepare image first',flush=True); continue
            if row.get('sanity_status') in ('pass','fail') and not args.retry: print('REUSE sanity',flush=True); continue
            os.environ['RGKP_INFRA_REVISION']='infra1'
            dest=REPORT/name/'pristine'; dest.mkdir(parents=True,exist_ok=True)
            try:
                with DockerEnvironment(task) as env:
                    logs=[]; guard(env,logs); clean(env,task,logs); ensure_tests_empty(env,task)
                    summary=evaluate(env,task,dest,{'execution_completed':True})
                row['sanity_status'],hits=classify_sanity(summary)
                row['sanity_review_revision']='infra1_sanity_review1'
                row['sanity_reason']=None
                row['sanity_signals']=hits; row['sanity_provenance']=provenance(task)
                save(dest/'sanity_metadata.json',{'pristine':True,'agent_executed':False,'image_id':row['image_id'],'status':row['sanity_status'],'signals':hits})
            except Exception as e: row['sanity_status']='needs_review'; row['sanity_reason']=str(e)
            finally: os.environ['RGKP_INFRA_REVISION']='legacy'
        else:
            if old.get('state')=='ready' and not args.retry: print('REUSE image',flush=True); continue
            row=prepare(task,old,args)
        manifest['tasks'][key]=row; save(path,manifest); save(REPORT/name/'preparation.json',row)
        print('STATE:',row.get('state'),'SANITY:',row.get('sanity_status'),row.get('reason',''),flush=True)
    summary={k:{a:v.get(a) for a in ('state','sanity_status','image_id','reason','sanity_reason','sanity_signals')} for k,v in manifest['tasks'].items()}
    save(REPORT/'summary.json',summary)
    print(json.dumps(summary,indent=2),flush=True)
    # Include evidence for blocked tasks without exposing verifier source or secrets.
    report=Path.home()/'Desktop'/'rgkp_infra1_repair_report.txt'
    with report.open('w') as f:
        f.write(json.dumps(manifest,indent=2,ensure_ascii=False)+'\n')
        for name in args.task or TASKS:
            x=REPORT/name/'pristine'/'evaluation.json'
            if x.exists(): f.write('\n===== '+name+' pristine evaluation =====\n'+x.read_text())
    print('Report:',report,flush=True)
if __name__=='__main__': main()
