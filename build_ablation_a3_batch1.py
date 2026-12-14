#!/usr/bin/env python3
"""Offline A3 pilot/full builder. Does not execute agents, invoke APIs or change frozen code.
A3 accepts pre-probe eligible spans, with no probing, probe-scope reassessment or
probe-dependent revision. This is a proposed audit-only ablation, not an original RGKP mode.
"""
import argparse, ast, hashlib, json, os, tempfile
from pathlib import Path
from collections import Counter

ROOT=Path.cwd(); CORE=ROOT/'rgkp/v5_unified_core_frozen11.py'
CORE_SHA='74e9be5c9fffaa7fccee04bf55eacf8b349335c168db7937b231b166fb5754b8'
LAUNCHER_SHA='b2480be84c8d11a13ff6ef015207ec51b4e1dafa26ebb81fe2a8c12c02066737'
TAGS=['v5_dev_guard12_frozen11_haiku_fourth10_base_v1','v5_dev_guard12_frozen11_haiku_remaining40_base_v1','v5_dev_guard12_frozen11_haiku_add_uint_unlimited_v1']
OUT=ROOT/'results/ablation_e2_v1/a3_without_probing/batch1'
RULE='a3_accept_preprobe_eligible_span_v1; preserve direct application guard and audit errors; no probe scope or probe-dependent revision; label all retained guidance unprobed'

def require(ok,msg):
    if not ok: raise RuntimeError(msg)
def read(p): return json.loads(p.read_text())
def tsha(s): return hashlib.sha256(s.encode()).hexdigest()
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def write_json(p,d): p.write_text(json.dumps(d,indent=2,ensure_ascii=False)+'\n')

def get_helpers():
    # Execute only these reviewed, pure functions from the exact frozen source.
    # No imports from the project, .env loading, or model client creation.
    require(sha(CORE)==CORE_SHA,'Frozen core hash mismatch')
    names={'conflict_decision','application_candidate','gap_candidate','probe_route','probe_target','tested_span','render'}
    nodes=[x for x in ast.parse(CORE.read_text()).body if isinstance(x,ast.FunctionDef) and x.name in names]
    require({x.name for x in nodes}==names,'Missing original helper')
    env={'require':require}; exec(compile(ast.Module(body=nodes,type_ignores=[]),str(CORE),'exec'),env)
    return env

def summary(c,name,ids):
    p=c/(name+'_summary.json'); d=read(p); rows=d['rows']; errors=d['errors']
    require(isinstance(rows,dict) and isinstance(errors,dict) and not set(rows)&set(errors) and set(rows)|set(errors)==ids,f'{name} coverage mismatch {c.name}')
    return rows,errors

def construct(t,tag,f,h):
    tid=t['task_id']; c=ROOT/'results/v4'/(tag+'_core')/'batch1'/tid
    fs=read(f/'spec.json'); fm=read(f/'manifest.json'); cs=read(c/'spec.json'); cm=read(c/'manifest.json')
    require(fs['core_sha']==CORE_SHA and fs['script_sha']==LAUNCHER_SHA and cs['code_sha']==CORE_SHA,'Wrong frozen version')
    require(fs['batch']=='batch1' and fs['task']==tid and fs['source']==cs['source'],'Wrong task/source')
    require(fs['models']==cs['models'] and fs['provenance']==cs['development_provenance'] and fs['dependencies']==cs['dependency_sha'] and fs['budget']==cs['budget'],'Core/final provenance mismatch')
    require(fs['models']['target_agent']['model_id']=='claude-haiku-4-5-20251001' and all(fs['models'][k]['model_id']=='claude-sonnet-4-6' for k in ('auxiliary_model','candidate_generator')),'Model mismatch')
    base=ROOT/'trajectories/no_skill/batch1'/tid/fs['source']; text=(ROOT/t['task_file']).read_text()
    require(tsha(text)==fs['task_sha']==cs['task_sha']==tsha((base/'task.md').read_text()),'Task hash mismatch')
    require(tsha((base/'trajectory.jsonl').read_text())==fs['trajectory_sha']==cs['trajectory_sha'],'Trajectory hash mismatch')
    require(fs['commit']==cs['commit']==(t['repo_commit'] or t.get('embedded_repo_commit')),'Commit mismatch')
    for field,name in [('source_environment_sha256','environment.json'),('source_metrics_sha256','metrics.json'),('source_initial_repository_sha256','initial_repository.json'),('source_trajectory_sha256','trajectory.jsonl')]:
        require(fs['provenance'].get(field)==sha(base/name),'Source artifact hash mismatch: '+name)
    init=(c/'initial.md').read_text(); full=(f/'refined.md').read_text()
    require(tsha(init)==fm['initial_sha']==cm['initial_sha']==tsha((f/'initial.md').read_text()),'Initial skill mismatch')
    require(tsha(full)==fm['refined_sha'] and tsha((c/'refined.md').read_text())==cm['refined_sha'],'Full skill mismatch')
    require(fm['core_manifest_sha256']==tsha((c/'manifest.json').read_text()),'Core manifest mismatch')
    units=read(c/'units.json'); decomp=read(c/'atomic_decomposition/result.json')['units']
    require(units==[x['unit'] for x in decomp] and len(units)==cm['initial_units'],'Atomic unit mismatch')
    require(read(c/'decisions.json')==cm['decisions'] and units==[d['unit'] for d in cm['decisions']],'Core decision mismatch')
    require(read(c/'gap_inventory_summary.json')['status']=='completed','Gap inventory incomplete')
    ids={f'U{i}' for i in range(1,len(units)+1)}
    conflict,ce=summary(c,'task_conflict',ids)
    clear={u for u in ids if conflict.get(u,{}).get('status')=='clear'}
    support,se=summary(c,'support',clear)
    def pre(u): return {**support.get(u,{}),'task_conflict':conflict.get(u,{'status':'uncertain'})}
    app_ids={u for u in ids if h['application_candidate'](pre(u))}
    application,ae=summary(c,'application',app_ids)
    gap_ids={u for u in ids if h['gap_candidate'](pre(u),application.get(u,{}),[e[u] for e in (se,ae) if u in e])}
    gaps,ge=summary(c,'execution_gap',gap_ids)
    # Use only upstream records; no B/post, probe-scope result, final retention or revision outcomes.
    decisions=[]; kept=[]
    for i,unit in enumerate(units,1):
        u=f'U{i}'; a={**pre(u),'gap_assessment':gaps.get(u,{})}; app=application.get(u,{})
        errors=[k for k,e in [('task_conflict',ce),('support',se),('application',ae),('execution_gap',ge)] if u in e]
        route=h['probe_route'](a,app,errors)
        span=None; reason='not_preprobe_eligible'
        if errors: reason='unresolved_upstream_audit'
        elif h['conflict_decision'](a): reason=h['conflict_decision'](a)
        elif app.get('application')=='applied' and app.get('decision_match') in ('exact','equivalent') and app.get('application_effort')=='direct': reason='already_applied_directly'
        elif route is not None:
            span=h['tested_span'](unit,a,app,errors); require(isinstance(span,str) and span in unit,'Invalid span')
            reason='retain_unprobed_candidate' if span not in kept else 'duplicate_span'
            if span not in kept: kept.append(span)
        decisions.append({'id':u,'unit':unit,'route':route,'decision':reason,'span':span,'upstream_errors':errors})
    if kept:
        skill='# Task Skill\n\nItems marked **Conditional** are audit-selected guidance without knowledge probing; verify the technical guidance against the current repository before use.\n\n'+'\n\n'.join('- **Conditional:** '+s for s in kept)+'\n'; mode='audit_only'
    else:
        skill=h['render'](['Follow the explicit task requirements, preserve unrelated behavior, and run available relevant checks.']); mode='generic_fallback'
    inputs=[c/k for k in ('spec.json','manifest.json','decisions.json','initial.md','units.json','atomic_decomposition/result.json','gap_inventory_summary.json','task_conflict_summary.json','support_summary.json','application_summary.json','execution_gap_summary.json')]+[f/'spec.json',f/'manifest.json',f/'refined.md']
    manifest={'task_id':tid,'batch':'batch1','variant':'a3_without_probing','rule':RULE,'mode':mode,'source_tag':tag,'source_run':fs['source'],'source_hashes':{str(p.relative_to(ROOT)):sha(p) for p in inputs},'initial_sha':tsha(init),'refined_sha':tsha(skill),'full_skill_sha':tsha(full),'retained_units':len(kept),'new_api_calls':0,'execution_verified':False,'formal_evaluation_approved':False,'special_source':t['repo_source']!='git','upstream_offline_recovery':(c/'atomic_decomposition/offline_order_recovery.json').exists(),'builder_sha256':sha(Path(__file__))}
    return init,skill,decisions,manifest

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--execute',action='store_true',help='Write skills only; no API calls'); p.add_argument('--pilot',action='store_true',help='First ten sorted task IDs; full inventory still required'); a=p.parse_args()
    h=get_helpers(); tasks=read(ROOT/'metadata/batch1.json'); require(len(tasks)==len({t['task_id'] for t in tasks})==49,'Expected 49 unique tasks')
    found={}
    for tag in TAGS:
        for mf in (ROOT/'results/v4'/tag/'batch1').glob('*/manifest.json'):
            tid=mf.parent.name; require(tid not in found,'Duplicate completed task: '+tid); found[tid]=(tag,mf.parent)
    expected={t['task_id'] for t in tasks}; require(set(found)==expected,'Full cohort required; missing='+str(sorted(expected-set(found)))+' extra='+str(sorted(set(found)-expected)))
    selected=sorted(tasks,key=lambda t:t['task_id']); selected=selected[:10] if a.pilot else selected
    outputs=[]
    for t in selected:
        tag,f=found[t['task_id']]; result=construct(t,tag,f,h); outputs.append((t['task_id'],result)); print(t['task_id'],result[3]['mode'],result[3]['retained_units'],flush=True)
    print('PREFLIGHT PASSED',len(outputs),'tasks;',dict(Counter(x[1][3]['mode'] for x in outputs)),'; no API calls',flush=True)
    if not a.execute: return
    OUT.mkdir(parents=True,exist_ok=True)
    for tid,(init,skill,decisions,manifest) in outputs:
        dst=OUT/tid
        if dst.exists():
            require(read(dst/'manifest.json')==manifest and (dst/'initial.md').read_text()==init and (dst/'refined.md').read_text()==skill and read(dst/'decisions.json')==decisions,'Existing A3 output differs: '+tid); continue
        with tempfile.TemporaryDirectory(dir=OUT,prefix='.a3-') as tmp:
            d=Path(tmp)/tid; d.mkdir(); (d/'initial.md').write_text(init); (d/'refined.md').write_text(skill); write_json(d/'decisions.json',decisions); write_json(d/'manifest.json',manifest); d.rename(dst)
    print('A3 SKILLS READY:',len(outputs),'OUTPUT:',OUT,'; no task execution or verifier yet',flush=True)
if __name__=='__main__': main()
