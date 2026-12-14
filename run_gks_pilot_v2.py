#!/usr/bin/env python3
"""Development-only GKS V2 pilot; run from rgkp-experiments-v4. No solver/verifier."""
import argparse, hashlib, json, os, re, sys, fcntl, traceback
from pathlib import Path

ROOT = Path.cwd().resolve()
OLD = ROOT / 'results/gap_supplement_pilot/v1'
OUT = ROOT / 'results/gap_supplement_pilot/v2'
V1_SHA = '9fbdf1367af36ed2da4439f992c60a0cc3f181ec831a467fdba03ddb5b910cdf'
CORE_SHA = 'a60710d16f64c061825d4cbc9776dcd359596fc5a67915a106bfd1100bf3a3f5'
MODEL = 'claude-haiku-4-5-20251001'
AUX = 'claude-sonnet-4-6'
# Development selection fixed before new API calls. G4 Bazel overlaps G2;
# G1 is an explicit task-file requirement, not the supplementation target.
PLAN = {
    'add-malli-schemas': ('first10', ['G1', 'G2']),
    'bazel-build-optimization': ('first10', ['G2', 'G3']),
    'dbt-transformation-patterns': ('next10', ['G1']),
}
class PilotLimit(BaseException): pass

def need(ok, msg):
    if not ok: raise RuntimeError(msg)
def read(p): return json.loads(p.read_text())
def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def save(p, x):
    p.parent.mkdir(parents=True, exist_ok=True)
    q=p.with_suffix('.tmp'); q.write_text(json.dumps(x,indent=2,ensure_ascii=False)+'\n'); q.replace(p)
def pin(p, x):
    if p.exists(): need(read(p)==x, 'Inputs changed; use new pilot output: '+str(p))
    else: save(p,x)

def prepare():
    need(digest(ROOT/'rgkp/v5_unified_core.py')==CORE_SHA,'Frozen core hash mismatch')
    os.environ['RGKP_MODEL_CONFIG']='models.yaml'
    os.environ['RGKP_INFRA_REVISION']='legacy'
    from dotenv import load_dotenv
    load_dotenv(ROOT/'.env')
    need(bool(os.getenv('ANTHROPIC_API_KEY')), 'Missing Anthropic key')
    import rgkp.v5_unified_core as g
    need(Path(g.__file__).resolve()==ROOT/'rgkp/v5_unified_core.py','Wrong imported core')
    models=g.load_model_config()['models']
    need(models['target_agent']['model_id']==MODEL and models['target_agent']['provider']=='anthropic','Wrong target')
    for role in ('auxiliary_model','candidate_generator'):
        need(models[role]['model_id']==AUX and models[role]['provider']=='anthropic','Wrong '+role)
    metadata={t['task_id']:t for t in read(ROOT/'metadata/batch1.json')}
    jobs=[]
    for tid,(part,ids) in PLAN.items():
        tag=f'v5_dev_guard12_frozen1_haiku_{part}_base_v1'
        orig=ROOT/'results/v4'/tag/'batch1'/tid
        core=ROOT/'results/v4'/(tag+'_core')/'batch1'/tid
        fm=read(orig/'manifest.json'); cm=read(core/'manifest.json'); spec=read(core/'spec.json')
        need(fm['mode']=='generic_fallback' and fm['retained_units']==0,'Not final fallback: '+tid)
        need(fm['core_manifest_sha256']==digest(core/'manifest.json'),'Core manifest mismatch')
        need(spec['code_sha']==CORE_SHA and spec['models']==models,'Core provenance mismatch')
        need(all(digest(ROOT/k)==v for k,v in spec['dependency_sha'].items()),'Original core dependency changed: '+tid)
        need(re.fullmatch(r'pilot_[a-f0-9]{8}',spec['source']), 'Invalid source ID')
        base=ROOT/'trajectories/no_skill/batch1'/tid/spec['source']
        task=read(base/'metadata.json'); text=(base/'task.md').read_text(); metrics=read(base/'metrics.json')
        need(task==metadata[tid] and text==(ROOT/task['task_file']).read_text(),'Task changed: '+tid)
        need(metrics.get('requested_model')==metrics.get('actual_model')==MODEL and metrics.get('execution_completed') is True and not metrics.get('timed_out') and not metrics.get('is_error'),'Source incomplete/model mismatch')
        need(metrics.get('verifier_executed') is False,'Source verifier flag not false')
        need(spec['task_sha']==g.sha(text) and spec['trajectory_sha']==digest(base/'trajectory.jsonl') and spec['commit']==task['repo_commit'],'Source changed: '+tid)
        need(fm['initial_sha']==cm['initial_sha']==digest(core/'initial.md')==digest(orig/'initial.md') and fm['refined_sha']==digest(orig/'refined.md'),'Skill hash mismatch')
        repo=g.get_repository(task)
        need(g.git(repo,'rev-parse','HEAD').strip()==task['repo_commit'] and not g.git(repo,'status','--porcelain').strip(),'Repo not clean/pinned: '+tid)
        context=read(core/'trajectory_context.json'); events=context['events']; em={e['line']:e for e in events}
        inventory=read(core/'gap_inventory_summary.json')
        need(inventory['status']=='completed','Unresolved inventory')
        inventory=g.validate_gap_inventory(inventory,text,em)
        gaps={v['id']:v for v in inventory['gaps']}
        need(all(x in gaps for x in ids),'Missing planned gap')
        decisions=read(core/'decisions.json'); need(decisions==cm['decisions'],'Decision mismatch')
        job={'tid':tid,'orig':orig,'core':core,'base':base,'repo':repo,'text':text,'events':events,'em':em,'context':context,'inventory':inventory,'gaps':[gaps[x] for x in ids],'decisions':decisions,'models':models}
        job['pin']={'scope':'development_only','task':tid,'gap_ids':ids,'core_sha':CORE_SHA,'script_sha':digest(Path(__file__)),'models':models,'commit':task['repo_commit'],'source':spec['source'],'hashes':{str(p.relative_to(ROOT)):digest(p) for p in [core/'spec.json',core/'manifest.json',core/'trajectory_context.json',core/'gap_inventory_summary.json',core/'decisions.json',orig/'manifest.json',orig/'initial.md',orig/'refined.md',base/'task.md',base/'trajectory.jsonl',base/'metrics.json']}}
        print('READY',tid,ids,'source',spec['source'],flush=True); jobs.append(job)
    return g,jobs

def one(g, folder, stage, prompt, common, item, validator):
    rows,errors=g.audit_batches(folder,stage,AUX,prompt,common,[item],validator)
    uid=item['id']
    if uid in errors or uid not in rows: raise ValueError(stage+' unresolved: '+str(errors))
    return rows[uid]

REVIEW='''Independently review the proposed execution gap against original task, actual no-skill events and pinned repository evidence. The proposed gap is a fallible hypothesis, NOT ground truth. Reject compatible alternative implementations, mere speculation, optional preferences, and environment/permission/tool availability blockers. For inferred code defects, require concrete causal evidence, not just likely failure. Check repository/version-specific claims, including automatic framework behavior. Do not infer extra task obligations. Decide whether original knowledge units AS WRITTEN fully cover the remedy; topic overlap is not coverage. This pilot supplements only uncovered or inadequately covered gaps, not known failed probes for an adequate remedy. Return JSON {"status":"eligible|reject|uncertain", "reason":"...", "event_ids":[], "repository_ids":[], "task_ids":[], "missing_decision":"..."}. Eligible needs actual task/event/repository references, a feasible actionable missing technical decision supported by the original repository, no external blocker, and no adequate existing candidate. If in doubt use uncertain. Do not access hidden tests or verifier information.'''
GEN='''Generate at most ONE atomic, self-contained, actionable technical knowledge unit addressing the independently reviewed gap. Use ONLY original task and supplied pinned repository evidence to justify the remedy. The trajectory diagnoses the problem, not a source of correct implementation. Do not invent APIs or assume a speculative defect. Do not repeat the task or existing units. Include necessary qualifiers and prerequisites. Return {"unit":"...","reason":"...","repository_ids":[...]}; if no supported new decision is possible return an empty unit and explain why. Maximum 700 characters in unit.'''


REASSESS = """Independently reassess task compatibility using only the original task and candidate unit. A task's silence about implementation details does not constitute uncertainty. A file list is not an exclusive edit boundary unless the task imposes that restriction. A possible technical defect or insufficient repository evidence is a separate support issue, unless the unit itself contradicts a mandatory task obligation. Do not assume that a natural alternative is mandatory. For uncertain, identify a specific mandatory task obligation and a material unresolved ambiguity in its scope or in the unit's meaning, not merely absent implementation details. For conflict identify incompatible obligations on the same artifact or operation. Clear means no explicit conflict identified, not technical correctness or proof of task success. Do not force clear when a material ambiguity remains. Return {"rows":[{"id":"U1","status":"clear|conflict|uncertain","task_evidence_ids":[],"unit_quote":"","reason":"..."}]} with each supplied ID once. Cite exact task IDs and verbatim unit quote for conflict; cite ambiguity for uncertain. No repository, trajectory, grades or verifier information."""

def replay_only(g, folder, model, prompt, payload, validator):
    spec={'model':model,'prompt':prompt,'payload':payload}
    src=OLD/folder.relative_to(OUT)
    need((src/'request.json').is_file() and read(src/'request.json')==spec, 'V1 request mismatch: '+str(src))
    need((src/'result.json').is_file(), 'Missing V1 result: '+str(src))
    old=validator(read(src/'result.json'))
    pin(folder/'request.json',spec)
    # Use the frozen core's raw-response replay validation; never generate here.
    prior_root,prior_output=g.REPLAY_ROOT,g.ACTIVE_OUTPUT
    try:
        g.REPLAY_ROOT,g.ACTIVE_OUTPUT=OLD,OUT
        recovered=g.recover_saved(folder,spec,validator)
    finally:
        g.REPLAY_ROOT,g.ACTIVE_OUTPUT=prior_root,prior_output
    need(recovered is not None and recovered==old,'V1 raw replay could not be verified: '+str(src))
    pin(folder/'result.json',recovered)
    return recovered

def check_old_job(j):
    old=read(OLD/j['tid']/'spec.json')
    expected={**j['pin'],'script_sha':V1_SHA}
    need(old==expected,'V1 provenance mismatch: '+j['tid'])
    return old

def run_gap(g,j,gap,folder,offline=False):
    folder.mkdir(parents=True,exist_ok=True)
    text=j['text']; em=j['em']; taskrows=g.task_evidence(text)
    events=j['events']; ids=[g.event_ref(n) for n in em]
    common={'task':text,'task_evidence':taskrows,'trajectory':g.event_payload(events),'trajectory_truncated':j['context']['truncated'],'allowed_event_ids':ids}
    old_units=[d['unit'] for d in j['decisions']]
    ev=g.retrieve(j['repo'],text+'\n'+gap['observed_decision']+'\n'+gap['reason'],prefix='S'+gap['id'])
    need(read(OLD/folder.relative_to(OUT)/'retrieval.json')==ev,'V1 retrieval changed')
    pin(folder/'retrieval.json',ev)
    ev_ids={e['evidence_id'] for e in ev}; task_ids={r['id'] for r in taskrows}
    if not ev: return {'gap_id':gap['id'],'status':'no_repository_evidence'}
    def refs(xs,allowed):
        g.require(isinstance(xs,list) and all(isinstance(x,str) and x in allowed for x in xs) and len(xs)==len(set(xs)),'Invalid references')
    def reviewval(x):
        g.require(x['status'] in ('eligible','reject','uncertain'),'Invalid review status'); g.string(x['reason'])
        for key,allowed in [('event_ids',set(ids)),('repository_ids',ev_ids),('task_ids',task_ids)]: refs(x[key],allowed)
        g.require(isinstance(x['missing_decision'],str),'Invalid decision')
        if x['status']=='eligible':
            g.require(all(x[k] for k in ('event_ids','repository_ids','task_ids')),'Eligible requires references'); g.string(x['missing_decision'],700)
        return x
    review=replay_only(g,folder/'gap_review',AUX,REVIEW,{**common,'proposed_gap':g.encode_gap_refs(gap),'repository_evidence':ev,'original_units':old_units},reviewval)
    if review['status']!='eligible': return {'gap_id':gap['id'],'status':'gap_'+review['status'],'reason':review['reason']}
    def genval(x):
        g.string(x['reason']); refs(x['repository_ids'],ev_ids); u=x['unit']; g.require(isinstance(u,str) and len(u)<=700,'Invalid unit')
        if u.strip(): g.require(u==u.strip() and bool(x['repository_ids']) and u not in old_units,'Missing support or duplicate unit')
        return x
    proposal=replay_only(g,folder/'generation',AUX,GEN,{'task':text,'reviewed_gap':g.encode_gap_refs(gap),'review':review,'repository_evidence':ev,'original_units':old_units},genval)
    u=proposal['unit']; result={'gap_id':gap['id'],'unit':u}
    if not u: return {**result,'status':'no_candidate','reason':proposal['reason']}
    # Fresh retrieval for independent candidate audit; never rely on generator verdict.
    ev2=g.retrieve(j['repo'],text+'\n'+u+'\n'+gap['observed_decision'],prefix='V'+gap['id'])
    need(read(OLD/folder.relative_to(OUT)/'validation_evidence.json')==ev2,'V1 validation evidence changed')
    pin(folder/'validation_evidence.json',ev2)
    item={'id':'U1','unit':u}; taskcommon={'task':text,'task_evidence':taskrows}
    prior=read(OLD/folder.relative_to(OUT)/'gks_result.json')
    need(prior['unit']==u and prior['status']=='task_conflict','Unexpected V1 candidate outcome')
    old_folder=folder/'task_conflict_batch_01'
    raw=replay_only(g,old_folder,AUX,g.TASK_CONFLICT_PROMPT,{**taskcommon,'units':[item]},lambda x:x)
    need(len(raw['rows'])==1 and raw['rows'][0]['id']=='U1','Unexpected V1 audit envelope')
    initial=g.validate_task_conflict(raw['rows'][0],item,text)
    need(initial==prior['audit'],'V1 conflict result mismatch')
    pin(folder/'original_conflict.json',initial)
    conflict=initial
    if offline: return {**result,'status':'replay_verified','audit':initial}
    if initial['status']=='uncertain':
        conflict=one(g,folder,'task_conflict_reassessment',REASSESS,taskcommon,item,lambda x,i:g.validate_task_conflict(x,i,text))
    result['original_conflict']=initial
    result['final_conflict']=conflict
    if conflict['status']!='clear': return {**result,'status':'task_conflict' if conflict['status']=='conflict' else 'task_conflict_unresolved','audit':conflict}
    support=one(g,folder,'support',g.SUPPORT_PROMPT,taskcommon,{**item,'evidence':ev2},lambda x,i:g.validate_support(x,ev2,text))
    # Stricter than original conditional route: a NEW unit must have repo support.
    if support['support']!='supported' or not set(support['support_basis'])&{'direct','analogical'} or not support['evidence_ids'] or support['relevance'] not in ('required','useful') or support['task_explicitly_provided']:
        return {**result,'status':'support_rejected','audit':support}
    app=one(g,folder,'application',g.APPLICATION_PROMPT,{'task':text,'trajectory':events,'trajectory_truncated':j['context']['truncated'],'allowed_line_ids':list(em)},item,lambda x,i:g.validate_application(x,em))
    if app['application'] in ('blocked','no_opportunity'): return {**result,'status':'application_blocked','audit':app}
    inv=j['inventory']; mapping=one(g,folder,'execution_gap',g.GAP_PROMPT, {**common,'independent_gap_inventory':{**inv,'gaps':[g.encode_gap_refs(v) for v in inv['gaps']]}},item,lambda x,i:g.validate_gap(g.decode_gap_refs(x,em),i,text,em,inv['gaps']))
    if mapping['status']!='confirmed_gap' or gap['id'] not in mapping['matched_gap_ids']:
        return {**result,'status':'gap_match_rejected','audit':mapping}
    span=g.probe_target(u,mapping)
    # Requiring the whole candidate avoids support for one span being mistaken for another.
    if span!=u: return {**result,'status':'partial_target_rejected','audit':mapping}
    scope=one(g,folder,'probe_scope',g.SCOPE_PROMPT,taskcommon,item,lambda x,i:g.validate_scope(x,i,text))
    audit={**support,**app,'task_conflict':conflict,'gap_assessment':mapping,'probe_scope':scope,'probe_route':'confirmed_gap','probe_target':span,'validation_errors':[]}
    if scope['status']!='probeable': return {**result,'status':'scope_rejected','audit':audit}
    qs=g.prepare_questions(folder,AUX,span,ev2,text,support)
    if qs is None: return {**result,'status':'question_set_rejected','audit':audit}
    cfg=j['models']['target_agent']
    br=[g.probe(folder/f'baseline_{k}',cfg,q['question'],task_context=text,context=q['context']) for k,q in enumerate(qs,1)]
    screen=g.grade_group(folder/'baseline_grades',AUX,qs,br); b=g.state(screen); post=None; baseline=screen; intervention=[]
    if b==0:
        ir=[g.probe(folder/f'intervention_{k}',cfg,q['question'],span,task_context=text,context=q['context']) for k,q in enumerate(qs,1)]
        baseline,intervention=g.grade_paired(folder/'paired_grades',AUX,qs,br,ir)
        if g.state(baseline)!=0: return {**result,'status':'paired_baseline_unconfirmed','baseline_screening':screen,'baseline':baseline,'intervention':intervention,'audit':audit}
        b=g.state(baseline); post=g.state(intervention)
    d=g.decision(audit,b,post)
    # Exact original core decision and renderer must accept the new unit.
    row={'id':'U1','unit':u,'audit':audit,'B':b,'post':post,'decision':d}
    keep=d in ('retain_application','retain_intervention')
    if keep: g.render_refined([row])
    return {**result,'status':'retained' if keep else 'not_retained','B':b,'post':post,'baseline_screening':screen,'baseline':baseline,'intervention':intervention,'decision':d,'audit':audit}

def main():
    ap=argparse.ArgumentParser(description=__doc__); ap.add_argument('--execute',action='store_true'); ap.add_argument('--max-calls',type=int,default=60); args=ap.parse_args()
    need(1<=args.max_calls<=200,'Max calls must be 1..200 per process')
    g,jobs=prepare()
    for j in jobs: check_old_job(j)
    original=g.reserve_call
    def limited(stage):
        if g.NEW_CALLS>=args.max_calls: raise PilotLimit('New API request cap reached; rerun same command to resume cached requests')
        original(stage)
    g.reserve_call=limited
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/'pilot.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        summary={}
        for j in jobs:
            dest=OUT/j['tid']; dest.mkdir(exist_ok=True); pin(dest/'spec.json',j['pin'])
            for gap in j['gaps']:
                r=run_gap(g,j,gap,dest/gap['id'],offline=True)
                need(r['status'] in ('gap_reject','gap_uncertain','replay_verified'),'Unexpected preflight outcome: '+str(r))
                print('CACHE VERIFIED',j['tid'],gap['id'],r['status'],flush=True)
        need(g.NEW_CALLS==0,'Preflight made API calls')
        if not args.execute:
            print('OFFLINE PREFLIGHT PASSED. No model API calls.'); return 0
        try:
            for j in jobs:
                dest=OUT/j['tid']; dest.mkdir(exist_ok=True); pin(dest/'spec.json',j['pin']); results=[]
                for gap in j['gaps']:
                    folder=dest/gap['id']; completed=folder/'gks_result.json'
                    if completed.exists(): r=read(completed)
                    else:
                        print('GKS',j['tid'],gap['id'],flush=True)
                        try: r=run_gap(g,j,gap,folder)
                        except g.GenerationValidationError as e:
                            r={'gap_id':gap['id'],'status':'validation_failed','reason':str(e)}
                        save(completed,r)
                    results.append(r); print('RESULT',j['tid'],gap['id'],r['status'],flush=True)
                retained=list(dict.fromkeys(r['unit'] for r in results if r['status']=='retained'))
                # All selected tasks have generic original fallback. Preserve it verbatim if no unit passes.
                skill=g.render(retained) if retained else (j['orig']/'refined.md').read_text()
                need(g.git(j['repo'],'rev-parse','HEAD').strip()==j['pin']['commit'] and not g.git(j['repo'],'status','--porcelain').strip(),'Repository changed during pilot')
                (dest/'refined.md').write_text(skill)
                mf={'scope':'development_only','task':j['tid'],'mode':'supplemented' if retained else 'generic_fallback','retained_units':len(retained),'gap_results':results,'original_skill_sha':digest(j['orig']/'refined.md'),'refined_sha':digest(dest/'refined.md'),'verifier_executed':False,'with_skill_executed':False}
                save(dest/'manifest.json',mf); summary[j['tid']]={'mode':mf['mode'],'retained_units':len(retained)}; save(OUT/'summary.json',summary)
        except PilotLimit as e:
            print(str(e),flush=True); return 2
        finally: print('NEW API REQUESTS THIS PROCESS:',g.NEW_CALLS,flush=True)
    print('PILOT COMPLETE:',json.dumps(summary),flush=True); return 0

if __name__=='__main__': sys.exit(main())
