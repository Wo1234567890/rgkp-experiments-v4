#!/usr/bin/env python3
"""Four additional fresh GPT-5.4 tasks; Frozen1.1 unchanged, Sonnet initial, Haiku 5.5 auxiliary. No cost cap. No verifier."""
import os, sys, json
from pathlib import Path
import run_gpt54_local_frozen11 as a
ROOT=Path(__file__).resolve().parent
TAG='v5_dev_guard12_frozen11_gpt54_local_fresh_haiku55_batch_v1'
TASKS=['add-malli-schemas','analytics-events','analyze-ci','bash-defensive-patterns']
ALIAS='claude-haiku-5-5'
COST_TARGET=1.0
ORIG_CONFIGURE=a.configure
REPORT=ROOT/'results/gpt54_batch1'/TAG
LEDGER=REPORT/'usage.jsonl'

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


def configure():
    from dotenv import load_dotenv
    load_dotenv(ROOT/'.env',override=True)
    return ORIG_CONFIGURE()

def route(folder,requested):
    return a.SONNET if Path(folder).name=='initial_generation' else model()

def install_monitor():
    import anthropic,openai,uuid
    AC=anthropic.Anthropic; OC=openai.OpenAI
    def call(create,kw,provider):
        if provider=='anthropic':
            a.require(kw['model'] in (model(), a.SONNET),'Unexpected paid auxiliary model')
        else:
            a.require(kw['model']==a.MODEL,'Unexpected paid target model')
        used=spent()
        uid=uuid.uuid4().hex
        log({'id':uid,'status':'start','provider':provider,'model':kw['model']})
        r=create(**kw); u=r.usage.model_dump()
        it=u.get('input_tokens') or 0; ot=u.get('output_tokens') or 0
        if provider=='anthropic':
            cc=u.get('cache_creation_input_tokens') or 0; cr=u.get('cache_read_input_tokens') or 0
            ip,op=(3,15) if kw['model']==a.SONNET else ((.5,2.5) if it+cc+cr>100000 else (.1,.5))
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
    a.configure=configure
    a.route_model=route
    a.ROUTING={'initial_generation':a.SONNET,'default_auxiliary':model(),'candidate_generator':model(),'target_agent':a.MODEL}

if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1] in ('__core__','__launcher__'):
        child=sys.argv[1]
        # Each child uses a distinct task ledger; revision and core append serially.
        task=sys.argv[sys.argv.index('--task')+1]
        tag=sys.argv[sys.argv.index('--tag')+1].removesuffix('_core')
        REPORT=ROOT/'results/gpt54_batch1'/tag/task
        LEDGER=REPORT/'usage.jsonl'
        setup(); configure()
        if '--execute' in sys.argv: install_monitor()
        if child=='__core__': a.adapted_core(sys.argv[2:])
        else: a.adapted_launcher(sys.argv[2:])
    else:
        if '--help' in sys.argv or '-h' in sys.argv:
            a.main()
        else:
            configure()
            from anthropic import Anthropic
            os.environ['RGKP_LOW_COST_MODEL']=Anthropic(max_retries=0,timeout=20).models.retrieve(ALIAS).id
            setup()
            if '--tasks' not in sys.argv: sys.argv.extend(['--tasks',*TASKS])
            if '--tag' not in sys.argv: sys.argv.extend(['--tag',TAG])
            a.main()
