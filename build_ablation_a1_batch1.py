#!/usr/bin/env python3
"""A1: omit candidate repository support assessment, not evidence retrieval or question grounding.
Recompute downstream audits for all task-conflict-clear units; exact request replay only.
All retained units are conditional because repository support is not assessed.
"""
import argparse, hashlib, json, os, sys, fcntl
from pathlib import Path
from collections import Counter
import build_ablation_a3_batch1 as a3

ROOT=Path(__file__).resolve().parent
os.chdir(ROOT)
os.environ['RGKP_MODEL_CONFIG']='models.yaml'
os.environ['RGKP_INFRA_REVISION']='legacy'
OUT=ROOT/'results/ablation_e2_v1/a1_without_repository_assessment/batch1'
RULE='a1_v1: omit repository support assessment and its gates; keep task conflict, application, independent gap inventory/matching, scope and probing; conditional retention only; no gap-dependent revision that assumes support assessment'
MODEL='claude-haiku-4-5-20251001'; AUX='claude-sonnet-4-6'
require=a3.require; read=a3.read; sha=a3.sha; tsha=a3.tsha

def save(p,x):
    p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_name(p.name+'.tmp'); tmp.write_text(json.dumps(x,indent=2,ensure_ascii=False)+'\n'); tmp.replace(p)

def route(a,app,gap,errors):
    if errors or a.get('task_conflict',{}).get('status')!='clear': return None
    if app.get('application')=='applied' and app.get('decision_match') in ('exact','equivalent') and app.get('application_effort')=='direct': return None
    if gap.get('status')=='confirmed_gap': return 'confirmed_gap'
    if gap.get('status') not in ('no_gap','uncertain'): return None
    if app.get('application') in ('not_applied','uncertain') or (app.get('application')=='applied' and app.get('application_effort') in ('friction','uncertain')): return 'potential_value'
    return None

def cohort():
    h=a3.get_helpers(); tasks=read(ROOT/'metadata/batch1.json')
    require(len(tasks)==len({t['task_id'] for t in tasks})==49,'Wrong batch membership')
    found={}
    for tag in a3.TAGS:
        for p in (ROOT/'results/v4'/tag/'batch1').glob('*/manifest.json'):
            require(p.parent.name not in found,'Duplicate Full result '+p.parent.name); found[p.parent.name]=(tag,p.parent)
    require(set(found)=={t['task_id'] for t in tasks},'Full cohort missing or extra tasks')
    result=[]
    for t in sorted(tasks,key=lambda x:x['task_id']):
        tid=t['task_id']; tag,f=found[tid]
        # Reuse A3's offline integrity checks, not its retention decisions.
        init,_,_,checked=a3.construct(t,tag,f,h)
        c=ROOT/'results/v4'/(tag+'_core')/'batch1'/tid
        fs=read(f/'spec.json'); units=read(c/'units.json'); ids={f'U{i}' for i in range(1,len(units)+1)}
        conflict,ce=a3.summary(c,'task_conflict',ids)
        hashes=dict(checked['source_hashes']); items=[]
        for name in ('trajectory_context.json','gap_inventory_summary.json'):
            p=c/name; hashes[str(p.relative_to(ROOT))]=sha(p)
        for i,unit in enumerate(units,1):
            u=f'U{i}'; a={'task_conflict':conflict.get(u,{'status':'uncertain'})}; errors=['task_conflict'] if u in ce else []
            p=c/f'unit_{i:02d}'/'evidence.json'; ev=read(p); hashes[str(p.relative_to(ROOT))]=sha(p)
            items.append({'id':u,'unit':unit,'assessment':a,'errors':errors,'evidence':ev,'eligible':not errors and a['task_conflict']['status']=='clear'})
        spec={'task_id':tid,'batch':'batch1','variant':'a1_without_repository_assessment','rule':RULE,'source_tag':tag,'source_run':fs['source'],'source_hashes':hashes,'initial_sha':tsha(init),'full_skill_sha':checked['full_skill_sha'],'models':fs['models'],'builder_sha256':sha(Path(__file__)),'integrity_helper_sha256':sha(Path(a3.__file__)),'core_sha256':a3.CORE_SHA,'special_source':checked['special_source'],'upstream_offline_recovery':checked['upstream_offline_recovery']}
        result.append((t,c,init,items,spec))
    return result

def execute(entry,g):
    t,c,init,items,spec=entry; tid=t['task_id']; d=OUT/tid
    d.mkdir(parents=True,exist_ok=True)
    with (d/'.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        sp=d/'spec.json'
        if sp.exists(): require(read(sp)==spec,'A1 specification changed '+tid)
        else: save(sp,spec)
        if (d/'manifest.json').exists():
            m=read(d/'manifest.json'); require(all(m.get(k)==v for k,v in spec.items()),'Existing manifest mismatch '+tid)
            require(tsha((d/'initial.md').read_text())==m['initial_sha'] and tsha((d/'refined.md').read_text())==m['refined_sha'] and sha(d/'decisions.json')==m['decisions_sha256'],'Existing output changed '+tid)
            return m['mode']
        text=(ROOT/t['task_file']).read_text(); target=spec['models']['target_agent']; aux=spec['models']['auxiliary_model']['model_id']
        require(target['model_id']==MODEL and aux==AUX,'Wrong models')
        (d/'initial.md').write_text(init)
        # Exact-request replay through original frozen llm implementation. Replays
        # are restricted to an existing validated result and verified raw response.
        old_recover=g.recover_saved; old_probe=g.probe
        g.ACTIVE_OUTPUT=d; g.REPLAY_ROOT=c
        def recover(folder,request,validator):
            src=c/folder.relative_to(d)
            if not (src/'result.json').is_file(): return None
            return old_recover(folder,request,validator)
        def probe(folder,model_cfg,question,unit=None,*,task_context,context):
            dest=folder/'probe.json'; src=c/folder.relative_to(d)/'probe.json'
            payload=g.make_probe_payload(question,task_context,context,unit)
            if not dest.exists() and src.is_file():
                r=read(src)
                if r.get('input')==payload and r.get('model')==model_cfg['model_id'] and r.get('valid') is True and r.get('completion_status')=='end_turn' and isinstance(r.get('answer'),str) and r['answer'].strip():
                    save(folder/'probe_replay.json',{'source':str(src.relative_to(ROOT)),'sha256':sha(src),'new_api_calls':0})
                    save(dest,r); print('REPLAY PROBE:',folder.relative_to(d),flush=True)
            return old_probe(folder,model_cfg,question,unit,task_context=task_context,context=context)
        g.recover_saved=recover; g.probe=probe
        try:
            tc=read(c/'trajectory_context.json'); selected=tc['events']; sm={e['line']:e for e in selected}
            inventory=read(c/'gap_inventory_summary.json'); require(inventory['status']=='completed','Incomplete gap inventory')
            require(g.validate_gap_inventory(inventory,text,sm)==inventory,'Inventory validation mismatch')
            save(d/'gap_inventory_summary.json',inventory)
            clear=[{'id':x['id'],'unit':x['unit']} for x in items if x['eligible']]
            app,ae=g.audit_batches(d,'application',aux,g.APPLICATION_PROMPT,{'task':text,'trajectory':selected,'trajectory_truncated':tc['truncated'],'allowed_line_ids':list(sm)},clear,lambda x,item:g.validate_application(x,sm))
            gap_items=[x for x in clear if x['id'] not in ae]
            payload={'task':text,'task_evidence':g.task_evidence(text),'trajectory':g.event_payload(selected),'trajectory_truncated':tc['truncated'],'allowed_event_ids':[g.event_ref(n) for n in sm]}
            gaps,ge=g.audit_batches(d,'execution_gap',aux,g.GAP_PROMPT,{**payload,'independent_gap_inventory':{**inventory,'gaps':[g.encode_gap_refs(v) for v in inventory['gaps']]}},gap_items,lambda x,item:g.validate_gap(g.decode_gap_refs(x,sm),item,text,sm,inventory['gaps']))
            scope_items=[]
            for x in items:
                uid=x['id']; x['application']=app.get(uid,{}); x['gap']=gaps.get(uid,{})
                x['errors'] += [k for k,e in [('application',ae),('execution_gap',ge)] if uid in e]
                x['route']=route(x['assessment'],x['application'],x['gap'],x['errors'])
                x['span']=g.probe_target(x['unit'],x['gap']) if x['route']=='confirmed_gap' else x['unit'] if x['route'] else None
                x['eligible']=x['route'] is not None
                if x['eligible']: scope_items.append({'id':uid,'unit':x['span']})
            scopes,scope_errors=g.audit_batches(d,'probe_scope',aux,g.SCOPE_PROMPT,{'task':text,'task_evidence':g.task_evidence(text)},scope_items,lambda x,item:g.validate_scope(x,item,text))
            decisions=[]; kept=[]; ids=[]
            for i,x in enumerate(items,1):
                uid=x['id']; unit=x['span']; folder=d/f'unit_{i:02d}'; folder.mkdir(exist_ok=True)
                errors=list(x['errors']); scope=scopes.get(uid); b=post=None; screening=[]; baseline=[]; intervention=[]; pb=[]; pi=[]
                reason='not_eligible_without_repository_assessment'
                if errors: reason='exclude_unresolved_upstream_audit'
                elif x['eligible']:
                    if uid in scope_errors or scope is None: reason='exclude_scope_error'; errors.append('probe_scope')
                    elif scope['status']=='task_redundant': reason='drop_task_redundant'
                    elif scope['status']=='unprobeable': reason='exclude_unprobeable'
                    else:
                        try:
                            qs=g.prepare_questions(folder,aux,unit,x['evidence'],text,x['assessment'])
                            if qs is None: reason='exclude_question_set_rejected'
                            else:
                                br=[g.probe(folder/f'baseline_{j}',target,q['question'],task_context=text,context=q['context']) for j,q in enumerate(qs,1)]
                                screening=g.grade_group(folder/'baseline_grades',aux,qs,br); baseline=list(screening); b=g.state(screening)
                                if b==0:
                                    ir=[g.probe(folder/f'intervention_{j}',target,q['question'],unit,task_context=text,context=q['context']) for j,q in enumerate(qs,1)]
                                    pb,pi=g.grade_paired(folder/'paired_grades',aux,qs,br,ir)
                                    if g.state(pb)!=0: b=post=None; baseline=[None]*3; intervention=[None]*3; errors.append('paired_baseline_unconfirmed')
                                    else: baseline=list(pb); intervention=list(pi); b=g.state(baseline); post=g.state(intervention)
                                if not errors and ((b==0 and post==1) or (b==1 and post is None and x['route']=='confirmed_gap')):
                                    reason='retain_unassessed_intervention' if b==0 else 'retain_unassessed_guidance'
                                    if unit not in kept: kept.append(unit); ids.append(uid)
                                elif b==0 and post==0: reason='drop_no_effect'
                                elif b==1 and post is None: reason='drop_potential_already_known'
                                else: reason='exclude_inconclusive_probe'
                        except g.GenerationValidationError as e:
                            reason='exclude_probe_validation_error'; errors.append(str(e)); b=post=None
                decisions.append({'id':uid,'unit':x['unit'],'tested_span':unit,'route':x['route'],'gap_assessment':x['gap'],'assessment':x['assessment'],'application':x['application'],'eligible':x['eligible'],'scope':scope,'errors':errors,'baseline_screening':screening,'baseline':baseline,'intervention':intervention,'paired_baseline':pb,'paired_intervention':pi,'B':b,'post':post,'decision':reason})
                save(d/'decisions.json',decisions); print(tid,uid,reason,flush=True)
            if kept:
                # Same conditional header as the original potential-value branch.
                skill='# Task Skill\n\nItems marked **Conditional** are not validated task-execution improvements; verify the technical guidance against the current repository before use. Some may improve diagnostic answers without a demonstrated execution gap.\n\n'+'\n\n'.join('- **Conditional:** '+v for v in kept)+'\n'; mode='conditional_only'
            else:
                skill=g.render(['Follow the explicit task requirements, preserve unrelated behavior, and run available relevant checks.']); mode='generic_fallback'
            (d/'refined.md').write_text(skill)
            # Record all reuse and request artifacts; no claim of zero total calls on resume.
            replay_files=sorted(list(d.rglob('replay.json'))+list(d.rglob('probe_replay.json')))
            save(d/'manifest.json',{**spec,'mode':mode,'refined_sha':tsha(skill),'decisions_sha256':sha(d/'decisions.json'),'retained_ids':ids,'retained_units':len(ids),'replay_records':{str(p.relative_to(d)):sha(p) for p in replay_files},'execution_verified':False,'formal_evaluation_approved':False,'repository_support_assessment_executed':False,'gap_inventory_reused':True,'gap_matching_executed':True,'gap_dependent_revision_executed':False})
            return mode
        finally:
            g.recover_saved=old_recover; g.probe=old_probe; g.REPLAY_ROOT=None; g.ACTIVE_OUTPUT=None

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--execute',action='store_true'); p.add_argument('--first-one',action='store_true'); args=p.parse_args()
    entries=cohort(); print('PREFLIGHT PASSED:',len(entries),'tasks;',sum(x['eligible'] for e in entries for x in e[3]),'task-conflict-clear units; no API calls yet',flush=True)
    if not args.execute: return
    import rgkp.v5_unified_core_frozen11 as g
    require(Path(g.__file__).resolve()==a3.CORE.resolve() and sha(Path(g.__file__))==a3.CORE_SHA,'Frozen core mismatch')
    require(os.getenv('ANTHROPIC_API_KEY'),'Missing API key')
    require(all(g.load_model_config()['models']==e[4]['models'] for e in entries),'Current model configuration differs')
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/'.cohort.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        counts=Counter(); errors={}
        for e in entries[:1] if args.first_one else entries:
            tid=e[0]['task_id']; print('A1 BUILD:',tid,flush=True)
            try: mode=execute(e,g); counts[mode]+=1
            except Exception as ex:
                errors[tid]=str(ex); print('STOPPED:',tid,str(ex),flush=True); save(OUT/'progress.json',{'counts':dict(counts),'errors':errors}); raise
            save(OUT/'progress.json',{'counts':dict(counts),'errors':errors})
        print('A1 SKILLS READY:',sum(counts.values()),dict(counts),'new API calls this process:',g.NEW_CALLS,flush=True)
if __name__=='__main__': main()
