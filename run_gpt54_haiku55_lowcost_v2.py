#!/usr/bin/env python3
"""One-task low-cost refinement pilot; no new trajectory or initial generation.
Uses existing local adapter, frozen core and launcher unchanged on disk.
Informational spend monitoring only; no budget-based stopping. No explicit prompt caching.
"""
import os, sys, json, hashlib, fcntl, subprocess
from pathlib import Path
from types import SimpleNamespace
import run_gpt54_local_frozen11 as a
ROOT=Path(__file__).resolve().parent
TASK='add-admin-api-endpoint'; RUN='pilot_cf18abbf'
OLD='v5_dev_guard12_frozen11_gpt54_local_fresh_hybrid_v2'
TAG='v5_dev_guard12_frozen11_gpt54_local_lowcost_haiku55_v2'
PRIOR=ROOT/'results/v4'/(OLD+'_core')/'batch1'/TASK
BASE=ROOT/'trajectories/no_skill/batch1'/TASK/RUN
REPORT=ROOT/'results/gpt54_batch1'/TAG
LEDGER=REPORT/'usage.jsonl'; COST_TARGET=1.0
ALIAS='claude-haiku-5-5'
ORIG_CONFIGURE=a.configure; ORIG_ADMIT=a.admit_source; ORIG_CORE=a.core_module

def records():
    return [json.loads(l) for l in LEDGER.read_text().splitlines()] if LEDGER.exists() else []
def spent():
    rows=records(); pending={r['id'] for r in rows if r['status']=='start'}-{r['id'] for r in rows if r['status']=='done'}
    if pending: print('WARNING: unaccounted API requests; logged spend may be incomplete: '+str(pending),file=sys.stderr,flush=True)
    return sum(r['usd'] for r in rows if r['status']=='done')
def log(r):
    REPORT.mkdir(parents=True,exist_ok=True)
    with LEDGER.open('a') as f:
        f.write(json.dumps(r,ensure_ascii=False)+'\n'); f.flush(); os.fsync(f.fileno())
def model():
    m=os.environ.get('RGKP_LOW_COST_MODEL'); a.require(m and m.startswith(ALIAS),'Haiku 5.5 model not resolved'); return m

def prior_checks():
    spec=a.read(PRIOR/'spec.json'); mf=a.read(PRIOR/'manifest.json')
    a.require(spec['source']==RUN and spec['code_sha']==a.CORE_SHA and spec['trajectory_sha']==a.text_digest((BASE/'trajectory.jsonl').read_text()),'Prior source mismatch')
    a.require(mf['initial_sha']==a.text_digest((PRIOR/'initial.md').read_text()),'Prior initial mismatch')
    a.require(a.read(PRIOR/'initial_generation/request.json')['model']==a.SONNET,'Prior generator mismatch')
    return {str(p.relative_to(PRIOR)):a.digest(p) for p in [PRIOR/'spec.json',PRIOR/'manifest.json',PRIOR/'initial.md',PRIOR/'initial_generation/request.json',PRIOR/'initial_generation/result.json']}

def configure():
    from dotenv import load_dotenv
    load_dotenv(ROOT/'.env',override=True)
    result=ORIG_CONFIGURE()
    a.require(a.digest(a.CORE)==a.CORE_SHA,'Frozen core changed')
    return result

def admit(*args):
    p=ORIG_ADMIT(*args)
    p['lowcost_pilot']={'initial_replay_from':str(PRIOR),'initial_artifact_hashes':prior_checks(),'auxiliary_model':model(),'target_model':a.MODEL,'informational_cost_target_usd':COST_TARGET,'budget_enforced':False,'caching':'provider default; no explicit cache markers'}
    return p

def route(folder,requested):
    return a.SONNET if Path(folder).name=='initial_generation' else model()

def core_module():
    g=ORIG_CORE()
    if getattr(g,'_lowcost_replay_installed',False): return g
    original=g.llm
    def wrapped(folder,requested,prompt,payload,validator):
        folder=Path(folder)
        if folder.name=='initial_generation':
            prior_checks()
            spec={'model':a.SONNET,'prompt':prompt,'payload':payload}
            a.require(a.read(PRIOR/'initial_generation/request.json')==spec,'Initial request differs; refusing paid regeneration')
            result=validator(a.read(PRIOR/'initial_generation/result.json'))
            a.require(g.render(result['units'])==(PRIOR/'initial.md').read_text(),'Initial content mismatch')
            folder.mkdir(parents=True,exist_ok=True)
            for name,value in [('request.json',spec),('result.json',result)]:
                dest=folder/name
                if dest.exists(): a.require(a.read(dest)==value,'Replay cache mismatch')
                else: a.write_json(dest,value)
            a.write_json(folder/'reused_initial.json',{'source':str(PRIOR),'hashes':prior_checks(),'new_api_calls':0})
            print('REUSE INITIAL: 0 API calls',flush=True)
            return result
        return original(folder,requested,prompt,payload,validator)
    g.llm=wrapped; g._lowcost_replay_installed=True
    return g

def install_monitor():
    import anthropic,openai,uuid
    AC=anthropic.Anthropic; OC=openai.OpenAI
    def call(create,kw,provider):
        if provider=='anthropic':
            a.require(kw['model']==model(),'Unexpected paid auxiliary model')
        else:
            a.require(kw['model']==a.MODEL,'Unexpected paid target model')
        used=spent()
        uid=uuid.uuid4().hex
        log({'id':uid,'status':'start','provider':provider,'model':kw['model']})
        r=create(**kw); u=r.usage.model_dump()
        it=u.get('input_tokens') or 0; ot=u.get('output_tokens') or 0
        if provider=='anthropic':
            cc=u.get('cache_creation_input_tokens') or 0; cr=u.get('cache_read_input_tokens') or 0
            ip,op=(.5,2.5) if it+cc+cr>100000 else (.1,.5)
            # Use conservative 2x cache-write estimate even though explicit caching disabled.
            cost=(it*ip+cc*ip*2+cr*ip*.1+ot*op)/1e6
        else:
            cr=(u.get('input_tokens_details') or {}).get('cached_tokens') or 0
            ip,op=(5,22.5) if it>272000 else (2.5,15)
            cost=((it-cr)*ip+cr*ip*.1+ot*op)/1e6
        log({'id':uid,'status':'done','provider':provider,'model':r.model,'usage':u,'usd':cost})
        print(f'[COST] call=${cost:.5f}; total=${used+cost:.5f}',flush=True)
        if used <= COST_TARGET < used+cost: print('[COST NOTICE] $1 target exceeded; continuing full experiment.',flush=True)
        return r
    def anth(*args,**kwargs):
        c=AC(*args,**kwargs); create=c.messages.create
        c.messages.create=lambda **kw:call(create,kw,'anthropic')
        return c
    def op(*args,**kwargs):
        c=OC(*args,**kwargs); create=c.responses.create
        c.responses.create=lambda **kw:call(create,kw,'openai')
        return c
    anthropic.Anthropic=anth; openai.OpenAI=op

def setup():
    a.SELF=Path(__file__).resolve()
    a.configure=configure; a.admit_source=admit; a.route_model=route; a.core_module=core_module
    a.ROUTING={'initial_generation':'replay Sonnet 4.6','default_auxiliary':model(),'target_agent':a.MODEL}
    os.environ['RGKP_GPT54_ALLOW_REQUESTED_ONLY']='1'

def main():
    import argparse
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--execute',action='store_true'); args=p.parse_args()
    configure(); prior_checks()
    from anthropic import Anthropic
    info=Anthropic(max_retries=0,timeout=20).models.retrieve(ALIAS)
    os.environ['RGKP_LOW_COST_MODEL']=info.id; setup()
    t=next(x for x in a.tasks() if x['task_id']==TASK)
    a.check_task(t); prov=admit(SimpleNamespace(batch='batch1',task=TASK,source_run=RUN,budget=.5),BASE,a.read(BASE/'metadata.json'),(BASE/'task.md').read_text(),a.read(BASE/'metrics.json'))
    print('MODEL:',model(),'SOURCE:',RUN,'TAG:',TAG,'INFORMATIONAL COST TARGET (NO CAP):',COST_TARGET,flush=True)
    REPORT.mkdir(parents=True,exist_ok=True)
    with (REPORT/'pilot.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        print('Previous logged spend:',spent(),flush=True)
        subprocess.run(a.launcher_cmd(TASK,RUN,TAG,.5,args.execute),cwd=ROOT,check=True)
        print('Estimated new spend USD:',spent(),flush=True)
        if args.execute:
            out=ROOT/'results/v4'/TAG/'batch1'/TASK
            mf=a.read(out/'manifest.json')
            a.require(mf['initial_sha']==a.text_digest((PRIOR/'initial.md').read_text()) and mf['refined_sha']==a.text_digest((out/'refined.md').read_text()),'Final output hash mismatch')
            print('COMPLETE:',out/'refined.md','MODE:',mf.get('mode'),flush=True)
        else: print('PREFLIGHT PASSED: no inference calls',flush=True)

if __name__=='__main__':
    try:
        if len(sys.argv)>1 and sys.argv[1] in ('__core__','__launcher__'):
            setup(); configure()
            if '--execute' in sys.argv: install_monitor()
            if sys.argv[1]=='__core__': a.adapted_core(sys.argv[2:])
            else: a.adapted_launcher(sys.argv[2:])
        else: main()
    except Exception as e:
        print(str(e),file=sys.stderr,flush=True); raise
