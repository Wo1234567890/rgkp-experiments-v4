#!/usr/bin/env python3
"""Paired SkillX / SkillX+RGKP evaluation on genuine Batch1 skills.
Run from rgkp-experiments-v4. Default: read-only preflight; no API.
--execute --pilot: one execution per condition on two fixed tasks.
--execute: all 21 tasks, three repetitions per condition; resumes cached work.
Original frozen core, launcher, source trajectories, and E2 outputs are read-only.
No verifier access during refinement. No new initial-skill generation.
"""
import argparse, collections, concurrent.futures, fcntl, hashlib, importlib.util, inspect, json, os
import re, subprocess, sys, traceback, uuid, time
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True
ROOT=Path.cwd().resolve()
DOWNLOADS=Path.home()/'Downloads'
SKILLS=Path.home()/'Desktop/skill-generation/experiment2/skillx/generated_skills'
OUT=ROOT/'results/v4/skillx_rgkp_v1'
E2=ROOT/'results/e2_skillx_linked'
CORE_SHA='74e9be5c9fffaa7fccee04bf55eacf8b349335c168db7937b231b166fb5754b8'
LAUNCHER_SHA='b2480be84c8d11a13ff6ef015207ec51b4e1dafa26ebb81fe2a8c12c02066737'
E2_SHA='146d76236f8d347b99fcfff2d5e3cdd1f1a04eb1321303762249a60520ae3328'
HAIKU='claude-haiku-4-5-20251001'
SONNET='claude-sonnet-4-6'
PILOT=('analytics-events','bash-defensive-patterns')
# Frozen from the 21 verified SkillX assets and historical RQ1 source IDs.
COHORT={
    'add-uint-support': ('24f33756a4748379afce45c7b5bc6a2b74d46acd1c4e71f9dadefdfeb0f9e99d', 'v5_dev_guard12_frozen11_haiku_add_uint_unlimited_v1', 'pilot_f2ef3dac'),
    'analytics-events': ('cbc8f458098ba8f0321a2f615f895374ea115703c2c37bef58902f84afcde890', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_53d64339'),
    'analyze-ci': ('413eaaf8e1f1b5f393657417256ac31e6843e8f730d01ec543f5ce7263b60bb8', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_30b98b19'),
    'bash-defensive-patterns': ('de268fdff7b5415ddbd56b1cca1691308e451a2ba8f6a0195834e22a8f982b78', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_e9427bec'),
    'dbt-transformation-patterns': ('4a8ef3e0e6751274d606d4fa9da6127ec01c13777aa87589e8c49e46173051e5', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_645d4a4c'),
    'gitlab-ci-patterns': ('a5673f9251ce9d83acd687ca7f7b247797880f8303df51429fa14763bbc2147a', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_9418fc41'),
    'implementing-agent-modes': ('0333312209d149042bd8a58021045d837ef706261e40702cc94165ce60b4f3d9', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_40bfb426'),
    'langsmith-fetch': ('1559e4b8b868289bd2476205b860e4231ac308c3501a3e4bc6adb080d9ccf445', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_e4677b2c'),
    'mcp-builder': ('aff5eea1b3ba8ab5fe6a38d76f437c6b29f75d6fe5b590db54813ddd0acf6811', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_5f4e7e73'),
    'prometheus-configuration': ('b409f826267a68e0778cba8ff534e559aba9b1ac82c4037102e074c9bac5b0ef', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_591aac06'),
    'prompt-engineering-patterns': ('1a5c1af0e8d7ac37346ee282fe042f44eb798e342b3921b51cbb2050dc9a1d81', 'v5_dev_guard12_frozen11_haiku_fourth10_base_v1', 'pilot_d84ca810'),
    'python-anti-patterns': ('8964a1976accc7bdf4f779dc1b7719687dfd8a64cacad43934f4477bdc96ae32', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_1e37ec08'),
    'python-background-jobs': ('2110f8b97d4fd97fb3e1b2c2aee4a07ea7aa7a2996ea064a75cf31b174b64d36', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_47ded4a1'),
    'python-observability': ('9ee0c0e760179110b51706733df8c9ce374afb1b528429e0164290f4a5789492', 'v5_dev_guard12_frozen11_haiku_fourth10_base_v1', 'pilot_ca6dc219'),
    'python-packaging': ('d35ccce8dd386087766f92bc089a64526e7336a34bfd7158baf0add76e7b20b2', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_574b44d5'),
    'python-performance-optimization': ('980bcefcbe2df698c060b58df0d3ba6d234fb14b55001a00618d5eece13250a8', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_89b311c2'),
    'python-resilience': ('d9019a60ceebf0cf8b1b91a19f1c2b0894ce99d60e7a0902e171d638198af4fd', 'v5_dev_guard12_frozen11_haiku_fourth10_base_v1', 'pilot_d983f549'),
    'rag-implementation': ('172b1d0359c0d327bbec1f0302ba17730e5611f11a59442a44d1ce30567bdf3f', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_a4451763'),
    'risk-metrics-calculation': ('5e29263f769ae045106df9284c9e6efc214ef0866978e072f47a26fd252d587f', 'v5_dev_guard12_frozen11_haiku_fourth10_base_v1', 'pilot_da9e943b'),
    'slo-implementation': ('110d0b5fafe267a1a69417ceeabc8228b1e331498c1c341de4b57e9a78e763e0', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_a22d0c69'),
    'spark-optimization': ('3591429fa53827ea27089724abdd088227064581611e68cb04adfc476f2bbc4d', 'v5_dev_guard12_frozen11_haiku_remaining40_base_v1', 'pilot_5cc95bd1'),
}

def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def read(p): return json.loads(Path(p).read_text(encoding='utf-8'))
def ts(s): return hashlib.sha256(s.encode()).hexdigest()
def fs(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def textsha(p): return ts(Path(p).read_text(encoding='utf-8'))
def save(p,v):
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True)
    q=p.with_suffix(p.suffix+'.tmp')
    q.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    q.replace(p)
def fixed(p,v):
    if p.exists(): need(read(p)==v,'Frozen protocol/input changed: '+str(p))
    else: save(p,v)
def load_module(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m
def locate(name,expected=None):
    for p in (ROOT/name, DOWNLOADS/name,Path(__file__).resolve().parent/name):
        if p.is_file() and (expected is None or fs(p)==expected): return p
    raise RuntimeError('Missing original script (or hash mismatch): '+name)
def replace_once(src,old,new):
    need(src.count(old)==1,'Frozen code anchor mismatch: '+old[:90])
    return src.replace(old,new,1)
def load():
    sys.path.insert(0,str(ROOT))
    os.environ['RGKP_MODEL_CONFIG']='models.yaml'
    os.environ['RGKP_INFRA_REVISION']='legacy'
    core=ROOT/'rgkp/v5_unified_core_frozen11.py'
    need(core.is_file() and fs(core)==CORE_SHA,'Wrong/missing frozen11 core')
    import rgkp.v5_unified_core_frozen11 as g
    need(Path(g.__file__).resolve()==core,'Wrong imported core')
    models=g.load_model_config()['models']
    need(models['target_agent']['provider']=='anthropic' and models['target_agent']['model_id']==HAIKU,'Unexpected target model')
    need(all(models[r]['model_id']==SONNET for r in ('candidate_generator','auxiliary_model')),'Unexpected auxiliary model')
    lpath=locate('run_rgkp_frozen11.py',LAUNCHER_SHA)
    l=load_module('skillx_frozen_launcher',lpath)
    # Original RQ1 adapter; allow the same original admission checks on all
    # Batch1 tasks, including the fourth10 subset.
    apath=ROOT/'run_remaining40_haiku_frozen11_parallel.py'
    a=load_module('run_remaining40_haiku_frozen11_parallel',apath)
    sys.modules['run_remaining40_haiku_frozen11_parallel']=a
    metadata=read(ROOT/'metadata/batch1.json')
    need(len(metadata)==49 and len({t['task_id'] for t in metadata})==49,'Wrong Batch1 metadata')
    a.rows=lambda:metadata
    epath=locate('run_e2_links.py',E2_SHA)
    e=load_module('skillx_original_e2',epath)
    ep=read(E2/'protocol.json')
    need(ep['core_sha']==CORE_SHA and ep['script_sha']==E2_SHA and ep['target']==HAIKU and ep['aux']==SONNET,'Unexpected E2 protocol')
    need(set(ep['sources'])==set(COHORT)-{'add-uint-support'},'E2 cohort mismatch')
    repairpath=locate('resume_e2_axes.py')
    repair=load_module('skillx_e2_citation_repair',repairpath)
    need(repair.BASE_SHA==E2_SHA,'Wrong E2 citation repair script')
    specialpath=ROOT/'run_add_uint_haiku_frozen11_unlimited.py'
    special=load_module('skillx_add_uint',specialpath)
    # Only alter the external-input gate and decomposition block. Everything
    # below decomposition (gap discovery, audits, probing, retention) is frozen.
    src=inspect.getsource(g.execute)
    src=replace_once(src,"require(0<len(external.strip())<=20000,'External skill empty or too large')","require(bool(external.strip()),'External skill empty')")
    start=src.index('    def validate_decomposition(x):')
    end=src.index("    units=[item['unit'] for item in decomposition['units']]",start)
    src=src[:start]+"    decomposition=_skillx_decomposition(out,aux,initial_text)\n"+src[end:]
    exec(compile(src,'<skillx-external-frozen11>','exec'),g.__dict__)
    # Revision is identical, except it must accept the explicitly supplied
    # external skill instead of demanding initial_generation.
    rev=inspect.getsource(l.revision_phase)
    rev=replace_once(rev,"spec['external_sha'] is None and spec['reuse_decomposition_sha'] is None","spec['external_sha']==sha(initial) and spec['reuse_decomposition_sha'] is None")
    exec(compile(rev,'<skillx-external-revision>','exec'),l.__dict__)
    return SimpleNamespace(g=g,l=l,a=a,e=e,repair=repair,special=special,models=models,metadata={t['task_id']:t for t in metadata},ep=ep,
        dependencies={str(p):fs(p) for p in (core,lpath,apath,epath,repairpath,specialpath,ROOT/'configs/models.yaml',ROOT/'agents/claude_agent.py',ROOT/'docker/environment.py',ROOT/'runner/run_v4_skill.py',ROOT/'rgkp/repository_retrieval.py',ROOT/'utils/validated_generation.py',ROOT/'rgkp/gap_discovery.py',ROOT/'utils/model_config.py',ROOT/'utils/json_parser.py')},
        adapter_code_sha={'execute':ts(src),'revision_phase':ts(rev)})

def validate_units(ctx,units,skill):
    parts=ctx.e.sections(skill); prev=(0,-1); seen=set()
    need(isinstance(units,list) and units,'Empty decomposition')
    for j,r in enumerate(units,1):
        need(r['id']=='U'+str(j),'Nonsequential E2 unit ID')
        u=r['unit']; q=r['source_quote']; section=r['section']
        ctx.g.string(u)
        need(type(section) is int and 1<=section<=len(parts),'Invalid section')
        need(isinstance(q,str) and q.strip() and q in parts[section-1],'Unverified source quote')
        position=(section,parts[section-1].index(q))
        need(position>=prev,'Source order mismatch')
        prev=position
        key=' '.join(u.split())
        need(key not in seen,'Duplicate unit'); seen.add(key)
    return units

def prepare(ctx,name):
    g=ctx.g; sha,tag,rid=COHORT[name]
    skill=SKILLS/name/'final_skill/SKILL.md'
    need(textsha(skill)==sha,'SkillX input hash changed: '+name)
    s=skill.read_text(encoding='utf-8')
    need('Packaged from SkillX functional skills without LLM rewriting' in s,'Not genuine SkillX')
    need((skill.parent.parent/'extraction_skill_library.json').is_file(),'Missing SkillX extraction library')
    base=ROOT/'trajectories/no_skill/batch1'/name/rid
    task=read(base/'metadata.json'); task_text=(base/'task.md').read_text()
    m=read(base/'metrics.json'); special=name=='add-uint-support'
    arg=SimpleNamespace(batch='batch1',task=name,source_run=rid,budget=.5,tag='skillx_rgkp_v1',
        external_skill=str(skill),reuse_decomposition=None,reuse_r4_pilot=None,initial_reuse=None,replay_from=None,solve=False)
    admit=ctx.special.admit if special else ctx.a.admit
    provenance=admit(arg,base,task,task_text,m)
    prior=ROOT/'results/v4'/tag/'batch1'/name
    p=read(prior/'spec.json'); mf=read(prior/'manifest.json')
    need(p['core_sha']==CORE_SHA and p['script_sha']==LAUNCHER_SHA and p['source']==rid and p['task']==name and p['batch']=='batch1','Historical RQ1 provenance mismatch')
    need(p['models']==ctx.models and p['commit']==task['repo_commit'] and p['task_sha']==ts(task_text) and p['trajectory_sha']==textsha(base/'trajectory.jsonl'),'Historical RQ1 input mismatch')
    need(mf['refined_sha']==textsha(prior/'refined.md'),'Historical RQ1 refined hash mismatch')
    original=ctx.metadata[name]
    from evaluation_private import evaluator as evaluator
    evaluator.check_config(original)
    need(evaluator.get_verifier(original).is_file(),'Missing private verifier')
    repo=ctx.special.get_repository(task) if special else g.get_repository(task)
    need(g.git(repo,'rev-parse','HEAD').strip()==task['repo_commit'] and not g.git(repo,'status','--porcelain').strip(),'Unclean or wrong repository')
    u=None; decomp={}
    if not special:
        ep=ctx.ep['sources'][name]
        need(ep['skill_sha']==sha and ep['source']==rid and ep['commit']==task['repo_commit'] and ep['task_sha']==ts(task_text) and ep['trajectory_sha']==textsha(base/'trajectory.jsonl'),'E2 input provenance mismatch')
        d=E2/name
        u=validate_units(ctx,read(d/'units.json'),s)
        axes=read(d/'knowledge_units.json')
        need(read(d/'complete.json')['units']==len(u)==len(axes),'Incomplete E2 decomposition')
        need(all(all(row[k]==unit[k] for k in ('id','unit','source_quote','section')) and row['commit']==task['repo_commit'] and row['source_run']==rid for row,unit in zip(axes,u)),'E2 unit records inconsistent')
        decomp={'method':'E2 sectionwise decomposition; exact previously validated units','units_sha256':fs(d/'units.json'),'units':len(u),'e2_protocol_sha256':fs(E2/'protocol.json')}
    else:
        decomp={'method':'E2 sectionwise decomposition; fresh (no prior E2 units)'}
    arg.dev_provenance=provenance
    arg.initial_reuse={'external_skill_sha256':sha,'decomposition':decomp,'adapter_sha256':fs(__file__),'adapted_code_sha':ctx.adapter_code_sha}
    protocol={'task':name,'source_run':rid,'main_rq1_tag':tag,'skill_sha256':sha,'chars':len(s),'commit':task['repo_commit'],
        'task_sha256':ts(task_text),'trajectory_sha256':textsha(base/'trajectory.jsonl'),'source_provenance':provenance,
        'nominal_refinement_budget':.5,'execution_budget':None if special else .5,'decomposition':decomp}
    return SimpleNamespace(name=name,skill=skill,text=s,base=base,task=task,original=original,task_text=task_text,args=arg,repo=repo,
        prior=prior,units=u,protocol=protocol,admit=admit,special=special,source_env=read(base/'environment.json'))

def refine(ctx,row):
    g,l=ctx.g,ctx.l
    d=OUT/'generation'/row.name; old=d/'core'; out=d/'final'
    old.mkdir(parents=True,exist_ok=True); out.mkdir(parents=True,exist_ok=True)
    fixed(d/'input.json',row.protocol)
    arg=row.args
    g.check_dev_source=row.admit
    original_llm=g.llm
    # Reuse the independent gap inventory only for an exactly identical
    # frozen request, revalidating the stored result in the new context.
    tag=COHORT[row.name][1]
    prior_core=ROOT/'results/v4'/(tag+'_core')/'batch1'/row.name
    def exact_cache(folder,model,prompt,payload,validator):
        if folder==old/'gap_inventory' and not (folder/'result.json').exists():
            prev=prior_core/'gap_inventory'
            if (prev/'request.json').is_file() and (prev/'result.json').is_file():
                expected={'model':model,'prompt':prompt,'payload':payload}
                if read(prev/'request.json')==expected:
                    try: result=validator(read(prev/'result.json'))
                    except (ValueError,TypeError,KeyError,AttributeError): pass
                    else:
                        fixed(folder/'request.json',expected)
                        save(folder/'result.json',result)
                        fixed(folder/'reuse_provenance.json',{'source':str(prev),'request_sha256':fs(prev/'request.json'),'result_sha256':fs(prev/'result.json')})
                        print('REUSED identical RQ1 gap inventory',row.name,flush=True)
                        return result
        return original_llm(folder,model,prompt,payload,validator)
    g.llm=exact_cache
    def decomposition(folder,aux,skill):
        need(skill==row.text,'External input changed')
        dest=folder/'atomic_decomposition'
        if row.units is not None:
            units=row.units
        else:
            # Original E2 sectionwise procedure (including its citation repair).
            ctx.repair.install(ctx.e,g)
            try: units=ctx.e.decompose(g,{'skill':skill},dest/'sections')
            finally: g.llm=exact_cache
        validate_units(ctx,units,skill)
        result={'units':[{'unit':u['unit'],'source_quote':u['source_quote']} for u in units]}
        fixed(dest/'result.json',result)
        fixed(dest/'external_units.json',units)
        return result
    g._skillx_decomposition=decomposition
    try:
        if not (old/'manifest.json').is_file():
            g.REPLAY_ROOT=None; g.NEW_CALLS=0
            g.execute(arg,row.base,row.task,row.task_text,row.repo,old,ctx.models,arg.source_run)
        l.revision_phase(g,arg,ROOT,old,out,row.base,row.task,row.task_text,ctx.models,row.repo)
        m=read(out/'manifest.json')
        need(m['initial_sha']==textsha(out/'initial.md')==row.protocol['skill_sha256'] and m['refined_sha']==textsha(out/'refined.md'),'Final artifact hash mismatch')
        print('REFINED',row.name,m['mode'],m['initial_units'],'->',m['retained_units'],flush=True)
        return out/'refined.md'
    finally:
        g.llm=original_llm
        g.REPLAY_ROOT=None

def cmd(*args):
    return subprocess.check_output(args,text=True).strip()
def check_container(ctx,row,env):
    info=json.loads(cmd('docker','inspect',env.name))[0]; h=info['HostConfig']
    need(not h['Privileged'] and not info['Mounts'] and h.get('NetworkMode')!='host' and h.get('PidMode')!='host','Unsafe container')
    need(cmd('docker','exec',env.name,'id','-u')!='0','Container user is root')
    need(subprocess.run(['docker','exec',env.name,'test','!','-S','/var/run/docker.sock']).returncode==0,'Docker socket exposed')
    need(env.image_id==row.source_env['image_id'],'Container image mismatch')
    need(env.platform==row.source_env['platform'] and env.repo_path==row.source_env['repo_path'],'Container platform/path mismatch')
    for var in info['Config'].get('Env',[]):
        key,_,val=var.partition('=')
        need(not (val and re.search(r'API_KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL',key,re.I)),'Unexpected credential in container environment')
    if row.special: ctx.special.security(env)
def external_failure(metrics,folder=None):
    # Credit/auth/rate/API failures are not evidence of failed task ability.
    fields={k:v for k,v in metrics.items() if re.search('error|stderr|failure|message|reason|subtype',k,re.I)}
    if folder is not None and (not metrics.get('execution_completed') or metrics.get('is_error')):
        path=folder/'trajectory.jsonl'
        if path.is_file():
            for line in path.read_text().splitlines():
                try: event=json.loads(line)
                except json.JSONDecodeError: continue
                if event.get('type')=='result' or event.get('type')=='system' and event.get('subtype') in ('error','api_error'):
                    fields.setdefault('result_events',[]).append(event)
    return bool(re.search(r'credit balance|insufficient credits|insufficient_quota|billing error|rate.limit|overloaded_error|authentication_error|invalid api key|api error: (?:4[0129][0139]|5[0-9]{2})',json.dumps(fields),re.I))
def outcome(folder):
    mpath=folder/'metrics.json'; epath=folder/'evaluation.json'
    if not mpath.is_file() or not epath.is_file(): return None
    m=read(mpath); ev=read(epath)
    if external_failure(m,folder): return 'infrastructure_error'
    if m.get('actual_model')!=HAIKU or m.get('requested_model')!=HAIKU:
        return 'infrastructure_error'
    if not m.get('execution_completed'):
        return 'agent_failure' if ev['status']=='not_evaluated' else 'evaluation_error'
    if m.get('timed_out') or m.get('is_error'): return 'agent_failure'
    need(ev['status'] in ('pass','fail','evaluation_error'),'Unexpected verifier status')
    return ev['status']

def execute_one(ctx,row,condition,rep,skill_path):
    from agents.factory import create_agent
    from docker.environment import DockerEnvironment
    from evaluation_private.evaluator import evaluate,ensure_tests_empty
    skill=skill_path.read_text()
    budget=row.protocol['execution_budget']
    slot=OUT/'runs'/condition/row.name/f'run_{rep:02d}'
    slot.mkdir(parents=True,exist_ok=True)
    cfg={'condition':condition,'instance_id':row.original['instance_id'],'task':row.name,'repetition':rep,'source_no_skill_run':row.args.source_run,
        'skill_delivery':'inline_prompt','skill_sha256':ts(skill),'skill_characters':len(skill),'model':HAIKU,'budget_usd':budget,
        'timeout_sec':int(row.original.get('timeout_sec') or 1800),'infra_revision':'legacy','permission_mode':'dontAsk','image_id':row.source_env['image_id']}
    fixed(slot/'plan.json',cfg)
    if (slot/'result.json').is_file():
        print('SKIP',condition,row.name,rep,read(slot/'result.json')['status'],flush=True); return
    attempts=sorted(slot.glob('attempt_*'))
    # Recover completed attempts even when interruption occurred just before summary save.
    for old in attempts:
        val=outcome(old)
        if val and val!='infrastructure_error':
            save(slot/'result.json',{'status':val,'attempt':old.name}); return
        if (old/'metrics.json').exists() and not (old/'evaluation.json').exists() and not external_failure(read(old/'metrics.json'),old):
            raise RuntimeError('Execution metrics saved without evaluation; inspect preserved attempt before rerunning: '+str(old))
    folder=slot/f'attempt_{len(attempts)+1:03d}'; folder.mkdir()
    cfg=dict(cfg,run_id='pilot_'+uuid.uuid4().hex[:8])
    save(folder/'execution_config.json',cfg)
    task=row.original; prompt=row.task_text.rstrip()+'\n\nAdditional skill guidance for this task:\n\n'+skill
    (folder/'task.md').write_text(row.task_text); (folder/'SKILL.md').write_text(skill); (folder/'prompt.txt').write_text(prompt)
    save(folder/'metadata.json',task)
    print('BEGIN EXECUTION',row.name,condition,rep,flush=True)
    try:
        cls=ctx.special.env_class() if row.special else DockerEnvironment
        with cls(task) as env:
            check_container(ctx,row,env)
            ensure_tests_empty(env,task)
            before=env.execute(ctx.special.CHECK,timeout=600) if row.special else env.execute('git rev-parse HEAD && git status --short')
            if row.special:
                need(ctx.special.check_result(before)==ctx.special.verify_snapshot()['initial_status_sha256'],'Embedded starting state mismatch')
            else: need(before['exit_code']==0 and before['stdout'].splitlines()==[task['repo_commit']],'Wrong starting state')
            save(folder/'initial_repository.json',before)
            save(folder/'environment.json',{'container':env.name,'image_id':env.image_id,'platform':env.platform,'repo_path':env.repo_path,'infra_revision':'legacy','permission_mode':'dontAsk','budget_usd':budget})
            if row.special:
                agent,fn,fingerprint=ctx.special.unlimited_agent()
                fixed(folder/'embedded_agent.json',fingerprint)
                metrics=fn(agent,environment=env,prompt=prompt,output_dir=folder,timeout=cfg['timeout_sec'],budget=None)
            else:
                metrics=create_agent(HAIKU).run(environment=env,prompt=prompt,output_dir=folder,timeout=cfg['timeout_sec'],budget=budget)
            need(isinstance(metrics,dict),'Missing Agent.run metrics')
            save(folder/'metrics.json',metrics)
            if external_failure(metrics,folder):
                save(folder/'evaluation.json',{'status':'not_evaluated','reason':'External API failure'})
                raise RuntimeError('External API error; pause, preserve attempt, resume after repair')
            if metrics.get('actual_model')!=HAIKU or metrics.get('requested_model')!=HAIKU:
                save(folder/'evaluation.json',{'status':'not_evaluated','reason':'Model identity mismatch'})
                raise RuntimeError('Model identity mismatch; refusing this outcome')
            raw=[json.loads(line) for line in (folder/'trajectory.jsonl').read_text().splitlines() if line.strip()]
            modes={x.get('permissionMode') for x in raw if x.get('type')=='system' and x.get('subtype')=='init' and x.get('permissionMode') is not None}
            need(modes=={'dontAsk'},'Actual execution permission mode not verified')
            status=env.execute('git status --short'); (folder/'git_status.txt').write_text(status['stdout'])
            if not metrics.get('timed_out',False):
                patch=env.execute('git add -N -- . && git diff --binary HEAD')
                (folder/'changes.patch').write_text(patch['stdout'])
                save(folder/'patch_status.json',{'exit_code':patch['exit_code'],'stderr':patch['stderr']})
            evaluate(env,task,folder,metrics)
        val=outcome(folder)
        need(val is not None and val!='infrastructure_error','Execution inconclusive')
        save(slot/'result.json',{'status':val,'attempt':folder.name})
        print('RESULT',row.name,condition,rep,val,flush=True)
    except Exception as error:
        save(folder/'execution_error.json',{'type':type(error).__name__,'message':str(error)})
        raise

def report(write=False):
    conditions=('skillx','skillx_rgkp'); rows=[]; counts={}
    valid={'pass','fail','agent_failure'}
    for name in COHORT:
        row={'task':name,'generation_complete':(OUT/'generation'/name/'final/manifest.json').is_file()}
        for c in conditions:
            results=[]
            for i in range(1,4):
                p=OUT/'runs'/c/name/f'run_{i:02d}'/'result.json'
                results.append(read(p)['status'] if p.is_file() else 'pending')
            row[c]=results
        rows.append(row)
    rates={}
    for c in conditions:
        stats=collections.Counter(s for r in rows for s in r[c])
        counts[c]=dict(stats)
    # Match only task instances with all three planned outcomes resolved
    # (evaluation errors explicitly excluded from the task-level denominator).
    matched=[r for r in rows if all('pending' not in r[c] and any(v in valid for v in r[c]) for c in conditions)]
    for c in conditions:
        rates[c]=round(100*sum(r[c].count('pass')/sum(s in valid for s in r[c]) for r in matched)/len(matched),4) if matched else None
    result={'planned_tasks':len(COHORT),'planned_per_condition':63,'generation_complete':sum(r['generation_complete'] for r in rows),'outcome_counts':counts,
        'matched_tasks_with_three_resolved_runs':len(matched),'matched_task_success_pct':rates,
        'delta_percentage_points':round(rates['skillx_rgkp']-rates['skillx'],4) if matched else None,'tasks':rows}
    if write: save(OUT/'summary.json',result)
    print('SUMMARY',json.dumps({k:v for k,v in result.items() if k!='tasks'},ensure_ascii=False),flush=True)
    return result

def work(ctx,row,repetitions,refine_only):
    refined=refine(ctx,row)
    if refine_only: return
    for i in range(1,repetitions+1):
        pair=[('skillx',row.skill),('skillx_rgkp',refined)]
        if i%2==0: pair.reverse()
        for c,f in pair: execute_one(ctx,row,c,i,f)

def run_children(names,args):
    # Each task gets a separate Python process. The parent holds the global
    # run lock; children write only to disjoint task directories.
    def child(name):
        argv=[sys.executable,'-u',str(Path(__file__).resolve()),'--_child',name,
              '--repetitions',str(1 if args.pilot else 3)]
        if args.refine_only: argv.append('--refine-only')
        subprocess.run(argv,cwd=ROOT,check=True)
    todo=iter(names)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        active={}
        for name in names[:args.workers]:
            next(todo)
            active[pool.submit(child,name)]=name
        failure=[]
        while active:
            done,_=concurrent.futures.wait(active,return_when=concurrent.futures.FIRST_COMPLETED)
            for fut in done:
                name=active.pop(fut)
                try: fut.result()
                except Exception as ex:
                    failure.append(name)
                    print('PAUSED AFTER ERROR',name,str(ex),flush=True)
            report(True)
            if not failure:
                for _ in range(len(done)):
                    name=next(todo,None)
                    if name is not None: active[pool.submit(child,name)]=name
        need(not failure,'One or more tasks stopped; preserved all completed work: '+str(failure))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--execute',action='store_true')
    p.add_argument('--pilot',action='store_true',help='Fixed two-task pilot, repetition 1 only')
    p.add_argument('--task',action='append',choices=sorted(COHORT))
    p.add_argument('--refine-only',action='store_true')
    p.add_argument('--summary',action='store_true')
    p.add_argument('--workers',type=int,choices=(1,2,3),default=1,help='Independent parallel tasks (default 1)')
    p.add_argument('--_child',choices=sorted(COHORT),help=argparse.SUPPRESS)
    p.add_argument('--repetitions',type=int,choices=(1,3),default=3,help=argparse.SUPPRESS)
    args=p.parse_args()
    if args.summary: report(); return
    if args._child:
        need((OUT/'protocol.json').is_file(),'Expected parent execution protocol')
        ctx=load()
        proto=read(OUT/'protocol.json')
        need(proto['adapter_sha256']==fs(__file__) and proto['dependencies']==ctx.dependencies and proto['adapted_code_sha']==ctx.adapter_code_sha,'Child protocol mismatch')
        work(ctx,prepare(ctx,args._child),args.repetitions,args.refine_only)
        return
    need(not(args.pilot and args.task),'Use --pilot or --task, not both')
    selected=list(PILOT) if args.pilot else sorted(set(args.task or COHORT))
    ctx=load()
    ready=[]; errors=[]
    for name in selected:
        try:
            row=prepare(ctx,name); ready.append(row)
            print('READY',name,'chars',len(row.text),'units',len(row.units) if row.units else 'fresh','source',row.args.source_run,flush=True)
        except Exception as exc:
            errors.append(name)
            print('BLOCKED',name,str(exc),flush=True)
    print('PREFLIGHT',len(ready),'/',len(selected),'| API calls 0',flush=True)
    if not args.execute:
        print('No results written.'); return
    need(not errors,'Resolve preflight blockers before paid calls: '+str(errors))
    need(os.getenv('ANTHROPIC_API_KEY'),'Missing ANTHROPIC_API_KEY for direct diagnostic calls')
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        protocol={'adapter_sha256':fs(__file__),'cohort':{k:list(v) for k,v in COHORT.items()},'dependencies':ctx.dependencies,
            'adapted_code_sha':ctx.adapter_code_sha,'models':ctx.models,'repetitions':3,'pilot':list(PILOT),
            'generation':'E2 exact sectionwise decomposition; frozen11 downstream refinement and optional revision',
            'method_note':'Only external skill capacity and decomposition adapted; independent original no-skill trajectory. Original skills and prior experiments untouched.'}
        fixed(OUT/'protocol.json',protocol)
        # Freeze evaluator artifacts independently of refinement.
        evroot=ROOT/'evaluation_private'
        eval_paths=[evroot/'evaluator.py',evroot/'configs/benchmark_batch1_final.yaml']
        eval_paths.extend(sorted((evroot/'verifiers/batch1').glob('*.py')))
        fixed(OUT/'evaluation_protocol.json',{str(x):fs(x) for x in eval_paths})
        try:
            if args.workers>1:
                run_children([row.name for row in ready],args)
            else:
                for row in ready:
                    work(ctx,row,1 if args.pilot else 3,args.refine_only)
                    report(True)
        finally: report(True)
        print('FINISHED selected tasks | summaries:',OUT/'summary.json',flush=True)

if __name__=='__main__': main()
