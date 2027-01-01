#!/usr/bin/env python3
"""Run original benchmark checks on saved A1/A2/A3 final Docker snapshots.
No agent/model calls. Run from rgkp-experiments-v4; supports resume and per-run logs.
"""
import argparse, csv, json, subprocess, sys, time, os, ssl, hashlib
from collections import Counter, defaultdict
from pathlib import Path

GROUPS=('a1','a2','a3')
RUNS=('run_01','run_02','run_03')

def image_info(image):
    p=subprocess.run(['docker','image','inspect',image],capture_output=True,text=True,timeout=60)
    if p.returncode: raise RuntimeError('Docker image unavailable: '+(p.stderr or p.stdout).strip()[:400])
    return json.loads(p.stdout)[0]

def safe_json(path):
    try: return json.loads(path.read_text())
    except Exception: return None

def make_summary(out, plans):
    rows=[]
    for p in plans:
        r=safe_json(out/'runs'/(p['id'].replace('/','__')+'.json'))
        status=r.get('status','evaluation_error') if r else ('pending' if p['ready'] else 'not_evaluated')
        checks=(r or {}).get('verifier_results',[])
        rows.append({'id':p['id'],'group':p['group'],'batch':p['batch'],'task':p['task'],
                     'run':p['run'],'status':status,'ready':p['ready'],
                     'reason':(r or {}).get('error') or (r or {}).get('reason') or p.get('error',''),
                     'image_id':p.get('image_id',''),
                     'checks':';'.join(f"{c.get('method')}:{c.get('status')}" for c in checks),
                     'wall_time_sec':(r or {}).get('wall_time_sec','')})
    with (out/'all_results.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]) if rows else []);w.writeheader();w.writerows(rows)
    counts={g:dict(Counter(x['status'] for x in rows if x['group']==g)) for g in GROUPS}
    report={'total':len(rows),'groups':{},'overall':dict(Counter(x['status'] for x in rows))}
    for g in GROUPS:
        sub=[x for x in rows if x['group']==g]; c=counts[g]
        report['groups'][g]={'total':len(sub),'counts':c,
            'pass_rate_all':round(c.get('pass',0)/len(sub),4) if sub else None,
            'pass_rate_evaluable':round(c.get('pass',0)/(c.get('pass',0)+c.get('fail',0)),4) if c.get('pass',0)+c.get('fail',0) else None}
    (out/'summary.json').write_text(json.dumps(report,indent=2,ensure_ascii=False))
    print('\n=== SUMMARY ===')
    for g,v in report['groups'].items(): print(g, v)
    print('overall:',report['overall'])
    print('Saved:',out/'all_results.csv',out/'summary.json')


def configure_ca(env):
    ca = Path(os.environ["RGKP_CA_CERT"]).read_bytes()
    der = ssl.PEM_cert_to_DER_cert(ca.decode())
    fingerprint = hashlib.sha256(der).hexdigest()

    expected = (
        "04f61f1d13aae1d16573dc2c37f796fdf"
        "4ac97713a6959ebb11d2473958b1a53"
    )

    if fingerprint != expected:
        raise RuntimeError("Unexpected CA fingerprint")

    subprocess.run(
        [
            "docker", "exec", "-i", "-u", "0",
            env.name, "/bin/sh", "-c",
            "set -eu; "
            "command -v update-ca-certificates; "
            "mkdir -p /usr/local/share/ca-certificates; "
            "cat > /usr/local/share/ca-certificates/rgkp-zscaler.crt; "
            "chmod 644 /usr/local/share/ca-certificates/rgkp-zscaler.crt; "
            "update-ca-certificates"
        ],
        input=ca,
        check=True,
        timeout=120,
        capture_output=True
    )

    original_execute = env.execute

    prefix = (
        "export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt; "
        "export PIP_CERT=/etc/ssl/certs/ca-certificates.crt; "
        "export REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt; "
        "export NODE_EXTRA_CA_CERTS="
        "/usr/local/share/ca-certificates/rgkp-zscaler.crt; "
        "export CURL_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt; "
    )

    def execute_with_ca(command, *args, **kwargs):
        return original_execute(prefix + command, *args, **kwargs)

    env.execute = execute_with_ca

    return {
        "ca_sha256": fingerprint,
        "tls_verification_enabled": True,
        "runtime_ca_configuration": True
    }

def main():
    ap=argparse.ArgumentParser()
    mode=ap.add_mutually_exclusive_group(required=True)
    mode.add_argument('--preflight',action='store_true');mode.add_argument('--run',action='store_true')
    ap.add_argument('--root',type=Path,default=Path.cwd())
    ap.add_argument('--out',type=Path,default=Path.home()/'Desktop'/'ablation_all441_verifier_v3')
    ap.add_argument('--limit',type=int,default=0,help='Only run first N ready entries, for testing')
    ap.add_argument('--group',choices=GROUPS,help='Run one group only; summary retains all groups')
    ap.add_argument('--retry-errors',action='store_true',help='Rerun existing evaluation_error records')
    ap.add_argument('--task', help='Run one task only')
    args=ap.parse_args();root=args.root.resolve();sys.path.insert(0,str(root))
    from evaluation_private.evaluator import get_config,get_verifier,inject_verifier,execute_check
    from docker.environment import DockerEnvironment
    metadata={}
    for batch in ('batch1','batch2'):
        path=root/'metadata'/f'{batch}.json'
        if path.is_file():
            for t in json.loads(path.read_text()): metadata[(batch,t['task_id'])]=t
    result_root=root/'results'/'ablation_e2_v1'
    if not result_root.is_dir():
        print('ERROR: Missing',result_root,file=sys.stderr);return 2
    plans=[]
    for group in GROUPS:
        for batch in ('batch1','batch2'):
            base=result_root/f'{group}_execution'/batch
            if not base.is_dir():continue
            for taskdir in sorted(p for p in base.iterdir() if p.is_dir()):
                for run in RUNS:
                    runpath=taskdir/run
                    if not runpath.is_dir():continue
                    rid=f'{group}/{taskdir.name}/{run}'
                    p={'id':rid,'group':group,'batch':batch,'task':taskdir.name,'run':run,'ready':False,'runpath':str(runpath)}
                    try:
                        task=metadata.get((batch,taskdir.name))
                        if task is None: raise RuntimeError('Missing task metadata')
                        p['task_metadata']=task
                        metrics=safe_json(runpath/'metrics.json')
                        if metrics and metrics.get('execution_completed') is False:
                            raise RuntimeError('Agent execution incomplete (metrics.json)')
                        snap=safe_json(runpath/'repository_snapshot.json')
                        if not snap: raise RuntimeError('Missing/invalid repository_snapshot.json')
                        image=snap.get('image_id');repo=snap.get('repo_path')
                        if not image or not repo or not repo.startswith('/workspace/'):
                            raise RuntimeError('Missing/invalid image_id or repo_path')
                        info=image_info(image)
                        checks=get_config(task)
                        if not checks:raise RuntimeError('No enabled verifier checks')
                        if any(c['method'] not in ('unit_test','build_check') for c in checks):
                            raise RuntimeError('Unsupported verifier method')
                        if any(c['method']=='unit_test' for c in checks):get_verifier(task)
                        p.update({'ready':True,'image_id':info['Id'],'repo_path':repo,
                                  'platform':f"{info['Os']}/{info['Architecture']}",
                                  'checks':[c['method'] for c in checks]})
                    except Exception as e:p['error']=str(e)
                    plans.append(p)
    if not plans:
        print('ERROR: No runs discovered. Check results/ablation_e2_v1 paths.',file=sys.stderr);return 2
    counts=Counter((p['group'],p['ready']) for p in plans)
    print('Discovered',len(plans),'runs')
    for g in GROUPS:print(g,'ready',counts[g,True],'blocked',counts[g,False])
    blocked=[p for p in plans if not p['ready']]
    for p in blocked[:30]:print('BLOCKED',p['id'],p['error'])
    if len(blocked)>30:print('... and',len(blocked)-30,'more blocked')
    original = json.loads(
        (Path.home() / 'Desktop/ablation_all441_verifier/preflight.json')
        .read_text()
    )

    def identity(p):
        return (
            p['id'], p['ready'], p.get('image_id'),
            p.get('repo_path'), p.get('platform')
        )

    if sorted(map(identity, plans)) != sorted(map(identity, original)):
        raise RuntimeError("Original cohort or snapshot mismatch")

    if args.preflight:return 0 if not blocked else 1
    out=args.out; (out/'runs').mkdir(parents=True,exist_ok=True)
    (out/'preflight.json').write_text(json.dumps([{k:v for k,v in p.items() if k!='task_metadata'} for p in plans],indent=2))
    done=0
    for p in plans:
        if args.group and p['group']!=args.group:continue
        if args.task and p['task'] != args.task:continue
        if not p['ready']:continue
        dst=out/'runs'/(p['id'].replace('/','__')+'.json')
        existing=safe_json(dst) if dst.is_file() else None
        if existing and not(args.retry_errors and existing.get('status')=='evaluation_error'):
            continue
        if args.limit and done>=args.limit:break
        done+=1;start=time.monotonic()
        result={'id':p['id'],'group':p['group'],'batch':p['batch'],'task':p['task'],
                'run':p['run'],'image_id':p['image_id'],'repo_path':p['repo_path'],
                'verifier_results':[],'status':'evaluation_error'}
        try:
            env=DockerEnvironment(p['task_metadata'])
            env.image=p['image_id'];env.image_id=p['image_id'];env.platform=p['platform']
            env.snapshot=None;env.repo_path=p['repo_path']
            with env:
                result['tls_configuration'] = configure_ca(env)

                if p['task'] == 'django-patterns':
                    print("Installing libmagic:", p['id'], flush=True)

                    install = subprocess.run(
                        [
                            "docker", "exec", "-u", "0",
                            env.name, "/bin/sh", "-c",
                            "set -eu; "
                            "export DEBIAN_FRONTEND=noninteractive; "
                            "apt-get update; "
                            "if apt-cache show libmagic1t64 >/dev/null 2>&1; "
                            "then pkg=libmagic1t64; "
                            "else pkg=libmagic1; fi; "
                            "apt-get install -y --no-install-recommends "
                            "\\\"$pkg\\\"; "
                            "dpkg-query -W \\\"$pkg\\\""
                        ],
                        capture_output=True,
                        text=True,
                        timeout=600
                    )

                    result['environment_repair'] = {
                        'dependency': 'libmagic',
                        'exit_code': install.returncode,
                        'stdout': install.stdout,
                        'stderr': install.stderr
                    }

                    if install.returncode != 0:
                        raise RuntimeError(
                            "libmagic installation failed: "
                            + install.stderr[-2000:]
                        )

                    print("LIBMAGIC INSTALLED", flush=True)

                checks=get_config(p['task_metadata'])
                if any(c['method']=='unit_test' for c in checks):
                    result['verifier_hashes']=inject_verifier(env,p['task_metadata'])
                for c in checks:
                    try: check=execute_check(env,p['task_metadata'],c['method'],c['params'])
                    except subprocess.TimeoutExpired as e:check={'status':'evaluation_error','reason':f'Timeout: {e}'}
                    except Exception as e:check={'status':'evaluation_error','reason':f'{type(e).__name__}: {e}'}
                    result['verifier_results'].append({'method':c['method'],**check})
            statuses=[c['status'] for c in result['verifier_results']]
            result['status']='evaluation_error' if 'evaluation_error' in statuses or not statuses else ('fail' if 'fail' in statuses else 'pass')
        except Exception as e:result['error']=f'{type(e).__name__}: {e}'
        result['wall_time_sec']=round(time.monotonic()-start,2)
        dst.write_text(json.dumps(result,indent=2,ensure_ascii=False))
        print(f"[{done}] {p['id']} {result['status']} {result['wall_time_sec']}s",flush=True)
        if done%20==0:make_summary(out,plans)
    make_summary(out,plans)
    return 0

if __name__=='__main__':sys.exit(main())
