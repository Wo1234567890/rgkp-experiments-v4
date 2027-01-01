#!/usr/bin/env python3
"""Run frozen Notes-only SkillX redundancy experiment, without skill generation.

Default: read-only preflight. --execute: fresh three-arm experiment.
--pilot: first task, one repetition; subsequent full runs resume.
--reuse-historical: allowed only if ALL old evaluator/dependency hashes and
every original SkillX slot match and its result is valid.
This wrapper calls the unchanged execute_one() of the original SkillX runner.
"""
import argparse
import collections
import concurrent.futures
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import random
import subprocess
import sys

ROOT=Path.cwd().resolve()
PREP=ROOT/"results/v4/skillx_redundancy_notes_v1"
HISTORY=ROOT/"results/v4/skillx_rgkp_v1"
OUT=ROOT/"results/v4/skillx_redundancy_runs_v1"
OLD_SHA="70a4d61295c74a8c50af66a9be127f8bbd43ded839aae74d81efcaf3a1c9c559"
ARMS=("skillx","skillx_minus_redundancy","skillx_minus_random")
VALID={"pass","fail","agent_failure"}
SEED=42

def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def read(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))
def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def sha_text(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()
def save(p,v):
    p=Path(p)
    p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_suffix(p.suffix+".tmp")
    tmp.write_text(json.dumps(v,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    tmp.replace(p)
def fixed(p,v):
    if p.exists(): need(read(p)==v,"Frozen input/protocol changed: "+str(p))
    else: save(p,v)

def original():
    candidates=[Path.home()/"Downloads"/"run_skillx_rgkp.py",
                Path.home()/"Downloads"/"run_skillx_rgkp(1).py",
                ROOT/"run_skillx_rgkp.py",
                Path(__file__).resolve().parent/"run_skillx_rgkp.py"]
    p=next((x for x in candidates if x.is_file() and sha(x)==OLD_SHA),None)
    need(p is not None,"Missing exact original run_skillx_rgkp.py (expected SHA "+OLD_SHA+")")
    spec=importlib.util.spec_from_file_location("original_skillx_redundancy_runner",p)
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    need(m.ROOT==ROOT,"Run from rgkp-experiments-v4")
    m.OUT=OUT
    return m,p

def delete_exact(s,items):
    last=0; parts=[]
    for r in sorted(items,key=lambda x:x["start"]):
        a,b=r["start"],r["end"]
        need(type(a) is int and type(b) is int and last<=a<b<=len(s),"Invalid/overlapping deletion")
        need(s[a:b]==r["deleted_text"],"Deleted text mismatch")
        need(a==0 or s[a-1]=="\n","Not a whole line")
        need(b==len(s) or s[b-1]=="\n","Not a whole line")
        parts.append(s[last:a]); last=b
    parts.append(s[last:])
    return "".join(parts)

def inputs(m):
    p=PREP/"manifest.json"
    d=read(p)
    need(d["tokenizer"]=="cl100k_base (proxy, not Claude tokenizer)" and d["seed"]==42,"Wrong preparation protocol")
    names=sorted(d["ready_tasks"])
    need(len(names)==11 and len(set(names))==11 and d["count_targeted_items"]==45 and d["planned_per_condition"]==33,"Frozen cohort mismatch")
    skills={}
    for task in names:
        e=d["tasks"][task]
        need(task in m.COHORT and e["status"]=="ready","Unknown/preparation-incomplete task")
        paths={c:PREP/"skills"/c/task/"SKILL.md" for c in ARMS}
        expected={"skillx":e["source_sha256"],
                  "skillx_minus_redundancy":e["targeted_sha256"],
                  "skillx_minus_random":e["random_sha256"]}
        need(expected["skillx"]==m.COHORT[task][0],"Original SkillX provenance mismatch")
        need(all(p.is_file() and sha(p)==expected[c] for c,p in paths.items()),"Prepared skill SHA mismatch: "+task)
        s=paths["skillx"].read_text()
        for c,k in ((ARMS[1],"targeted_items"),(ARMS[2],"random_items")):
            need(delete_exact(s,e[k])==paths[c].read_text(),"Not deletion-only: "+task+" "+c)
        need(len(e["targeted_items"])==len(e["random_items"])>0,"Deletion count mismatch")
        need(abs(e["targeted_removed_tokens"]-e["random_removed_tokens"])<=e["tolerance_tokens"],"Length match failed")
        skills[task]=paths
    return d,names,skills

def evaluation_hashes():
    root=ROOT/"evaluation_private"
    files=[root/"evaluator.py",root/"configs/benchmark_batch1_final.yaml"]
    files.extend(sorted((root/"verifiers/batch1").glob("*.py")))
    need(all(p.is_file() for p in files) and len(files)>2,"Missing evaluator files")
    return {str(p):sha(p) for p in files}

def pathdiff(old,new):
    return sorted(set(old)^set(new)|{k for k in set(old)&set(new) if old[k]!=new[k]})

def historical_check(m,ctx,names,current_eval,old_path,rows,skills):
    """No partial mixing of historical originals. Require complete, valid cohort."""
    old_eval=read(HISTORY/"evaluation_protocol.json")
    old_proto=read(HISTORY/"protocol.json")
    differences=pathdiff(old_eval,current_eval)
    depdiff=pathdiff(old_proto["dependencies"],ctx.dependencies)
    reasons=[]
    if differences:reasons.append("Evaluator files changed: "+", ".join(Path(x).name for x in differences))
    if depdiff:reasons.append("Execution dependencies changed: "+", ".join(Path(x).name for x in depdiff))
    if old_proto.get("adapter_sha256")!=sha(old_path):reasons.append("Historical runner hash differs")
    if old_proto.get("models")!=ctx.models:reasons.append("Model configuration differs")
    archived={}
    for task in names:
        row=rows[task]
        for rep in range(1,4):
            slot=HISTORY/"runs"/"skillx"/task/f"run_{rep:02d}"
            try:
                result=read(slot/"result.json")
                attempt=slot/result["attempt"]
                plan=read(slot/"plan.json")
                expected={"condition":"skillx","instance_id":row.original["instance_id"],
                    "task":task,"repetition":rep,"source_no_skill_run":row.args.source_run,
                    "skill_delivery":"inline_prompt","skill_sha256":sha(skills[task]["skillx"]),
                    "skill_characters":len(skills[task]["skillx"].read_text()),
                    "model":m.HAIKU,"budget_usd":row.protocol["execution_budget"],
                    "timeout_sec":int(row.original.get("timeout_sec") or 1800),
                    "infra_revision":"legacy","permission_mode":"dontAsk","image_id":row.source_env["image_id"]}
                need(plan==expected,"Historical plan differs")
                need(result["status"] in VALID and m.outcome(attempt)==result["status"],"Historical evaluation not resolved")
                need(sha(attempt/"SKILL.md")==sha(skills[task]["skillx"]),"Historical skill differs")
                need(sha_text((attempt/"task.md").read_text())==sha_text(row.task_text),"Historical task differs")
                archived[f"{task}/{rep}"]={"slot":str(slot),"attempt":result["attempt"],
                    "result_sha256":sha(slot/"result.json"),"evaluation_sha256":sha(attempt/"evaluation.json"),
                    "metrics_sha256":sha(attempt/"metrics.json")}
            except Exception as e:
                reasons.append(f"{task}/run_{rep:02d}: {e}")
    return reasons,archived

def order(task,rep):
    arms=list(ARMS)
    random.Random(f"{SEED}:{task}").shuffle(arms)
    i=(rep-1)%len(arms)
    return arms[i:]+arms[:i]

def prepare(m,ctx,name,skills):
    row=m.prepare(ctx,name)
    need(not row.special and row.protocol["execution_budget"]==.5,"Unexpected execution budget or special path")
    need(sha(row.skill)==sha(skills[name]["skillx"]),"Local original skill changed")
    return row

def protocol(m,p,ctx,d,names,skills,eval_hashes,mode,archived):
    return {"wrapper_sha256":sha(Path(__file__)),"old_runner_sha256":sha(p),
            "preparation_manifest_sha256":sha(PREP/"manifest.json"),
            "cohort":names,"conditions":list(ARMS),"model":m.HAIKU,
            "models":ctx.models,"dependencies":ctx.dependencies,
            "adapted_code_sha":ctx.adapter_code_sha,
            "evaluation_hashes":eval_hashes,
            "skill_hashes":{t:{c:sha(f) for c,f in skills[t].items()} for t in names},
            "repetitions":3,"budget_usd":.5,"original_condition":mode,
            "historical_original_slots":archived if mode=="historical" else {},
            "execution_order":{t:{str(i):order(t,i) for i in range(1,4)} for t in names},
            "primary":"matched task-level success rate; pass/fail/agent_failure valid; exclude task from complete-case analysis unless all 9 outcomes valid",
            "secondary":"recorded cost and input tokens from unchanged agent metrics; no relabeling evaluation errors"}

def check_history_record(ref):
    slot=Path(ref["slot"])
    attempt=slot/ref["attempt"]
    need(sha(slot/"result.json")==ref["result_sha256"],"Historical result changed")
    need(sha(attempt/"evaluation.json")==ref["evaluation_sha256"],"Historical evaluation changed")
    need(sha(attempt/"metrics.json")==ref["metrics_sha256"],"Historical metrics changed")
    return read(slot/"result.json")["status"]

def report(write=False):
    proto=read(OUT/"protocol.json")
    rows=[]
    for t in proto["cohort"]:
        r={"task":t}
        for c in ARMS:
            r[c]=[]
            for i in range(1,4):
                if c=="skillx" and proto["original_condition"]=="historical":
                    status=check_history_record(proto["historical_original_slots"][f"{t}/{i}"])
                else:
                    p=OUT/"runs"/c/t/f"run_{i:02d}"/"result.json"
                    status=read(p)["status"] if p.is_file() else "pending"
                r[c].append(status)
        rows.append(r)
    matched=[r for r in rows if all(s in VALID for c in ARMS for s in r[c])]
    rates={c:round(100*sum(r[c].count("pass") for r in matched)/(3*len(matched)),4) if matched else None for c in ARMS}
    counts={c:dict(collections.Counter(s for r in rows for s in r[c])) for c in ARMS}
    result={"planned_tasks":len(rows),"planned_per_condition":3*len(rows),
            "original_condition":proto["original_condition"],"outcome_counts":counts,
            "complete_case_matched_tasks":len(matched),"matched_success_pct":rates,
            "delta_targeted_vs_original_pp":round(rates[ARMS[1]]-rates[ARMS[0]],4) if matched else None,
            "delta_targeted_vs_random_pp":round(rates[ARMS[1]]-rates[ARMS[2]],4) if matched else None,
            "tasks":rows}
    if write:save(OUT/"summary.json",result)
    print("SUMMARY",json.dumps({k:v for k,v in result.items() if k!="tasks"}),flush=True)
    return result

def check_protocol_current(m,p,ctx,proto,d,names,skills):
    current=protocol(m,p,ctx,d,names,skills,evaluation_hashes(),proto["original_condition"],proto["historical_original_slots"])
    need(current==proto,"Frozen protocol changed; stop rather than mixing evaluations")

def worker(name,reps,allow_eval_errors=False):
    m,p=original()
    d,names,skills=inputs(m)
    proto=read(OUT/"protocol.json")
    ctx=m.load()
    check_protocol_current(m,p,ctx,proto,d,names,skills)
    row=prepare(m,ctx,name,skills)
    for i in range(1,reps+1):
        for c in order(name,i):
            if c=="skillx" and proto["original_condition"]=="historical":
                check_history_record(proto["historical_original_slots"][f"{name}/{i}"])
                print("REUSE verified historical original",name,i,flush=True); continue
            need(evaluation_hashes()==proto["evaluation_hashes"],"Evaluator changed during run")
            need(sha(skills[name][c])==proto["skill_hashes"][name][c],"Skill changed during run")
            m.execute_one(ctx,row,c,i,skills[name][c])
            need(evaluation_hashes()==proto["evaluation_hashes"],"Evaluator changed during execution")
            result=read(OUT/"runs"/c/name/f"run_{i:02d}"/"result.json")
            if result["status"]=="evaluation_error" and not allow_eval_errors:
                raise RuntimeError("Evaluation error preserved; inspect it before continuing. No automatic retry.")

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--execute",action="store_true")
    ap.add_argument("--pilot",action="store_true",help="First sorted task, one repetition")
    ap.add_argument("--task",action="append")
    ap.add_argument("--summary",action="store_true")
    ap.add_argument("--reuse-historical",action="store_true")
    ap.add_argument("--workers",type=int,choices=(1,2,3),default=1)
    ap.add_argument("--allow-evaluation-errors",action="store_true",help="Continue past reviewed evaluation errors, preserving them as errors")
    ap.add_argument("--_child",help=argparse.SUPPRESS)
    ap.add_argument("--repetitions",type=int,choices=(1,3),default=3,help=argparse.SUPPRESS)
    args=ap.parse_args()
    if args.summary:
        report();return
    if args._child:
        worker(args._child,args.repetitions,args.allow_evaluation_errors);return
    m,p=original()
    d,names,skills=inputs(m)
    need(not(args.pilot and args.task),"Use --pilot or --task, not both")
    selected=names[:1] if args.pilot else sorted(set(args.task or names))
    need(set(selected)<=set(names),"Task not in frozen cohort")
    ctx=m.load()
    rows={}; errors=[]
    for name in names:
        try:
            rows[name]=prepare(m,ctx,name,skills)
            print("READY",name,"image",rows[name].source_env["image_id"],flush=True)
        except Exception as e:
            errors.append(name); print("BLOCKED",name,str(e),flush=True)
    ev=evaluation_hashes()
    # Always disclose historical compatibility. Run fresh by default.
    reasons=[]; archive={}
    if not errors:
        reasons,archive=historical_check(m,ctx,names,ev,p,rows,skills)
        print("\n===== HISTORICAL ORIGINAL REUSE =====")
        if reasons:
            for reason in reasons:print("NOT COMPATIBLE:",reason)
        else:print("All 33 historical original slots verified compatible.")
    else:reasons=["Task preflight errors"]
    mode="historical" if args.reuse_historical else "fresh"
    if args.reuse_historical and reasons:
        print("REUSE BLOCKED; use fresh three-arm experiment.")
    print(f"\nPREFLIGHT {len(rows)} / {len(names)} | API calls 0")
    print("Original condition:",mode,"| planned fresh executions:",len(names)*3*(2 if mode=="historical" else 3))
    if not args.execute:
        print("No results written.");return
    need(not errors,"Resolve all preflight errors first: "+str(errors))
    need(not(args.reuse_historical and reasons),"Historical reuse unsafe; do not mix protocols")
    need(os.getenv("ANTHROPIC_API_KEY"),"Missing ANTHROPIC_API_KEY")
    proto=protocol(m,p,ctx,d,names,skills,ev,mode,archive)
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/"run.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        fixed(OUT/"protocol.json",proto)
        fixed(OUT/"evaluation_protocol.json",ev)
        reps=1 if args.pilot else 3
        def launch(name):
            cmd=[sys.executable,"-u",str(Path(__file__).resolve()),
                    "--_child",name,"--repetitions",str(reps)]
            if args.allow_evaluation_errors:cmd.append("--allow-evaluation-errors")
            subprocess.run(cmd,cwd=ROOT,check=True)
        pending=iter(selected)
        failures=[]
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
                active={}
                for _ in range(min(args.workers,len(selected))):
                    name=next(pending)
                    active[pool.submit(launch,name)]=name
                while active:
                    done,_=concurrent.futures.wait(active,return_when=concurrent.futures.FIRST_COMPLETED)
                    for f in done:
                        name=active.pop(f)
                        try:f.result()
                        except Exception as e:
                            failures.append(name);print("PAUSED",name,str(e),flush=True)
                    report(True)
                    if not failures:
                        for _ in done:
                            name=next(pending,None)
                            if name is not None:active[pool.submit(launch,name)]=name
        finally:report(True)
        need(not failures,"One or more tasks stopped; completed work preserved: "+str(failures))
    print("FINISHED; results:",OUT)

if __name__=="__main__":
    main()
