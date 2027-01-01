#!/usr/bin/env python3
"""Read-only-input SkillX characterization; no solver, intervention, revision or skill generation.
Run from rgkp-experiments-v4, in its venv. Default is a no-API preflight.
New outputs only: results/baseline_empirical_skillx_v1/<task>/.
"""
import argparse
import collections
import fcntl
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CORE_SHA = "74e9be5c9fffaa7fccee04bf55eacf8b349335c168db7937b231b166fb5754b8"
HAIKU = "claude-haiku-4-5-20251001"
SKILLS = Path.home() / "Desktop/skill-generation/experiment2/skillx/generated_skills"
REVISION = "skillx_empirical_v1"


def read(p):
    return json.loads(p.read_text())


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def save(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(p)


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def get_sources(task, target):
    """Select lexical first eligible source, never select by outcome/verifier."""
    task_id = task["task_id"]
    base = ROOT / "trajectories/no_skill/batch1" / task_id
    candidates, rejected = [], {}
    for run in sorted(base.glob("pilot_*")):
        if not run.is_dir():
            continue
        try:
            m = read(run / "metrics.json")
            require(m.get("execution_completed") is True, "incomplete execution")
            require(m.get("actual_model") == m.get("requested_model") == target,
                    "actual/requested model not verified as target")
            require(read(run / "metadata.json") == task, "task metadata mismatch")
            require((run / "task.md").read_bytes() == (ROOT / task["task_file"]).read_bytes(),
                    "task text mismatch")
            require(read(run / "initial_repository.json")["stdout"].splitlines() == [task["repo_commit"]],
                    "original repository commit not verified")
            require((run / "trajectory.jsonl").stat().st_size > 0, "empty trajectory")
            candidates.append(run)
        except Exception as e:
            rejected[run.name] = str(e)
    return candidates, rejected


def corpus(g):
    tasks = read(ROOT / "metadata/batch1.json")
    require(len(tasks) == len({t["task_id"] for t in tasks}), "Duplicate task IDs")
    models = g.load_model_config()["models"]
    target = models["target_agent"]
    require(target["provider"] == "anthropic" and target["model_id"] == HAIKU,
            f"Expected {HAIKU}; got {target!r}. Stop and inspect frozen config.")
    rows = []
    for t in sorted(tasks, key=lambda t: t["task_id"]):
        tid = t["task_id"]
        require(re.fullmatch(r"[A-Za-z0-9_-]+", tid), "Unsafe task ID")
        skill = SKILLS / tid / "final_skill/SKILL.md"
        candidates, rejected = get_sources(t, target["model_id"])
        ok = skill.is_file() and skill.stat().st_size > 0
        text = skill.read_text() if ok else ""
        # Record packaging provenance, do not silently treat existence as validated generation.
        extraction = skill.parent.parent / "extraction_skill_library.json"
        row = {"task": tid, "skill": str(skill), "skill_exists": ok,
               "skill_sha256": sha(skill) if ok else None,
               "packaging_marker": "Packaged from SkillX functional skills" in text,
               "extraction_library_exists": extraction.is_file(),
               "extraction_library_sha256": sha(extraction) if extraction.is_file() else None,
               "source": candidates[0].name if candidates else None,
               "eligible_sources": [p.name for p in candidates], "rejected_sources": rejected,
               "eligible": bool(ok and candidates and extraction.is_file() and
                                "Packaged from SkillX functional skills" in text)}
        rows.append(row)
    return tasks, models, rows


def select_events(g, base):
    from rgkp.gap_discovery import load_trajectory
    events = load_trajectory(base / "trajectory.jsonl")
    require(bool(events), "No parsed trajectory events")
    selected, used = [], 0
    order = list(dict.fromkeys(list(range(min(20,len(events)))) +
                  list(range(max(0,len(events)-40),len(events))) + list(range(len(events)))))
    for idx in order:
        event = events[idx]
        raw = json.dumps(event, ensure_ascii=False)
        if len(raw) > 16000:
            event = {"line": event["line"], "truncated_event": True,
                     "excerpt": raw[:8000]+"\n[...truncated...]\n"+raw[-7000:]}
            raw = json.dumps(event, ensure_ascii=False)
        if used + len(raw) > 180000:
            continue
        selected.append(event)
        used += len(raw)
    selected.sort(key=lambda e: e["line"])
    return events, selected, len(selected)!=len(events) or any(e.get("truncated_event") for e in selected)


def probe_one(g, folder, aux, target, unit, ev, task_text, assessment, scope):
    rec = {"probe_target": unit, "scope": scope, "B": None, "grades": [],
           "status": "not_probed"}
    if scope is None:
        rec["status"] = "scope_error"
    elif scope["status"] != "probeable":
        rec["status"] = scope["status"]
    else:
        try:
            qs = g.prepare_questions(folder, aux, unit, ev, task_text, assessment)
            if qs is None:
                rec["status"] = "question_set_rejected"
            else:
                answers = [g.probe(folder / f"baseline_{j}", target, q["question"],
                            task_context=task_text, context=q["context"])
                           for j, q in enumerate(qs, 1)]
                rec["grades"] = g.grade_group(folder / "baseline_grades", aux, qs, answers)
                rec["B"] = g.state(rec["grades"])
                rec["status"] = {0:"not_demonstrated",1:"demonstrated",None:"inconclusive"}[rec["B"]]
        except g.GenerationValidationError as e:
            rec["status"] = "validation_error"
            rec["error"] = str(e)
    save(folder / "empirical_probe.json", rec)
    return rec


def summarize_gaps(inventory, rows):
    """One row per independently inventoried gap, never count units as gaps."""
    out = []
    for gap in inventory["gaps"]:
        gid = gap["id"]
        linked = [r for r in rows if r.get("gap", {}).get("status") == "confirmed_gap"
                  and gid in r["gap"]["matched_gap_ids"]]
        states = [r.get("gap_probe", {}).get("B") for r in linked]
        if not linked:
            label = "unmatched"
        elif any(s is None for s in states):
            label = "inconclusive"
        elif all(s == 1 for s in states):
            label = "all_demonstrated"
        elif all(s == 0 for s in states):
            label = "none_demonstrated"
        else:
            label = "mixed"
        out.append({"gap_id": gid, "kind": gap["kind"], "linked_units": [r["id"] for r in linked],
                    "B_by_unit": states, "status": label})
    return out


def run_task(g, task, row, models, out):
    tid = task["task_id"]
    base = ROOT / "trajectories/no_skill/batch1" / tid / row["source"]
    task_text = (base / "task.md").read_text()
    skill = Path(row["skill"])
    initial = skill.read_text()
    require(0 < len(initial.strip()) <= 50000, "Empty or oversized baseline skill; inspect separately")
    aux, target = models["auxiliary_model"]["model_id"], models["target_agent"]
    repo = g.get_repository(task)
    require(g.git(repo,"rev-parse","HEAD").strip() == task["repo_commit"]
            and not g.git(repo,"status","--porcelain").strip(), "Repository not clean/pinned")
    spec = {"revision": REVISION, "task": tid, "source": row["source"], "models": models,
            "skill_sha256": sha(skill), "task_sha256": sha(base/"task.md"),
            "trajectory_sha256": sha(base/"trajectory.jsonl"), "commit": task["repo_commit"],
            "source_record": row, "core_sha256": CORE_SHA, "script_sha256": sha(Path(__file__)),
            "dependencies": {n:sha(ROOT/n) for n in
                 ("rgkp/repository_retrieval.py","rgkp/gap_discovery.py",
                  "utils/validated_generation.py","utils/model_config.py","utils/json_parser.py")}}
    out.mkdir(parents=True, exist_ok=True)
    with (out/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (out/"spec.json").exists():
            require(read(out/"spec.json")==spec, "Inputs/config changed; choose a new --tag")
        else:
            save(out/"spec.json", spec)
        if (out/"complete.json").exists():
            print(tid, "already complete; reusing", flush=True)
            return
        (out/"baseline_skill.md").write_text(initial)
        g.ACTIVE_OUTPUT = out
        # Independent gap discovery happens BEFORE baseline skill analysis.
        events, selected, truncated = select_events(g, base)
        smap = {e["line"]:e for e in selected}
        save(out/"trajectory_context.json", {"events":selected,"truncated":truncated,"original_count":len(events)})
        task_rows = g.task_evidence(task_text)
        payload = {"task":task_text,"task_evidence":task_rows,"trajectory":g.event_payload(selected),
                   "trajectory_truncated":truncated,"allowed_event_ids":[g.event_ref(n) for n in smap]}
        raw = g.llm(out/"gap_inventory",aux,g.GAP_INVENTORY_PROMPT,payload,
                    lambda x:g.validate_inventory_event_response(x,task_text,smap))
        inventory = {**g.canonical_inventory(raw,task_text,smap),"status":"completed"}
        save(out/"gap_inventory_summary.json", inventory)
        print(tid, "independent gaps:", len(inventory["gaps"]), flush=True)
        def decomp_validator(x):
            items = x["units"]
            require(isinstance(items,list) and 1<=len(items)<=128, "Expected 1-128 units")
            for i in items:
                g.string(i["unit"],1500)
                q = g.string(i["source_quote"],5000)
                require(q in initial, "Source quote not found")
            require(len({i["unit"] for i in items}) == len(items), "Duplicate units")
            ordered = sorted(
                items,
                key=lambda i: initial.index(i["source_quote"].strip())
            )
            return {**x, "units": ordered}
        decomp = g.llm(out/"atomic_decomposition",aux,
                  'Decompose the entire original skill into 1-64 independent actionable technical decisions. '
                  'Preserve qualifiers, prerequisites, code semantics, arguments and constraints. Include all actionable content, deduplicate repeated prose/code, do not add new knowledge. '
                  'Keep source order. Return {"units":[{"unit":"...","source_quote":"exact original substring"}]}. '
                  'Do not omit decisions to fit the limit; if coverage is impossible return an empty units list so validation fails.',
                  {"initial_skill":initial},decomp_validator)
        save(out/"units.json",decomp["units"])
        visited = re.findall(r"[\w./-]+\.(?:py|js|ts|tsx|clj|cljc|json|yaml|yml|sh|md|toml|sql)",
                             json.dumps(events,ensure_ascii=False))
        tracked=set(g.git(repo,"ls-tree","-r","--name-only","HEAD").splitlines())
        visited=list(dict.fromkeys(x for x in visited if x in tracked))[:30]
        items = []
        for i,u in enumerate(decomp["units"],1):
            ev=g.retrieve(repo,task_text+"\n"+u["unit"],visited,prefix=f"U{i}")
            items.append({"id":f"U{i}","unit":u["unit"],"evidence":ev})
            save(out/f"unit_{i:02d}"/"evidence.json",ev)
        plain=[{"id":i["id"],"unit":i["unit"]} for i in items]
        common={"task":task_text,"task_evidence":task_rows}
        conflict,ce=g.audit_batches(out,"task_conflict",aux,g.TASK_CONFLICT_PROMPT,common,plain,
                                    lambda x,i:g.validate_task_conflict(x,i,task_text))
        # Assess every unit's repository support (including conflicts) for characterization.
        support,se=g.audit_batches(out,"support",aux,g.SUPPORT_PROMPT,common,items,
                                  lambda x,i:g.validate_support(x,i["evidence"],task_text))
        # Behavioral assessment is descriptive, not gated on known/unknown status.
        apps,ae=g.audit_batches(out,"application",aux,g.APPLICATION_PROMPT,
                  {"task":task_text,"trajectory":selected,"trajectory_truncated":truncated,
                   "allowed_line_ids":list(smap)},plain,lambda x,i:g.validate_application(x,smap))
        def valid(i):
            uid=i["id"]
            return (conflict.get(uid,{}).get("status")=="clear"
                    and support.get(uid,{}).get("support") not in (None,"contradicted")
                    and support[uid].get("relevance") in ("required","useful","uncertain")
                    and uid not in ce and uid not in se)
        eligible=[i for i in plain if valid(i)]
        gaps,ge=g.audit_batches(out,"execution_gap",aux,g.GAP_PROMPT,
                   {**payload,"independent_gap_inventory":{**inventory,"gaps":[g.encode_gap_refs(x) for x in inventory["gaps"]]}},
                   eligible,lambda x,i:g.validate_gap(g.decode_gap_refs(x,smap),i,task_text,smap,inventory["gaps"]))
        # Probe all eligible unit targets, including directly applied units. No retention-based selection.
        scopes,qe=g.audit_batches(out,"unit_probe_scope",aux,g.SCOPE_PROMPT,common,eligible,
                                  lambda x,i:g.validate_scope(x,i,task_text))
        spans=[]
        for i in eligible:
            gap=gaps.get(i["id"],{})
            if gap.get("status")=="confirmed_gap":
                span=g.probe_target(i["unit"],gap)
                if span!=i["unit"]:
                    spans.append({"id":i["id"],"unit":span})
        gap_scopes,gqe=g.audit_batches(out,"gap_probe_scope",aux,g.SCOPE_PROMPT,common,spans,
                                       lambda x,i:g.validate_scope(x,i,task_text))
        rows=[]
        for i,item in enumerate(items,1):
            uid,u,ev=item["id"],item["unit"],item["evidence"]
            folder=out/f"unit_{i:02d}"
            row={"id":uid,"unit":u,"source_quote":decomp["units"][i-1]["source_quote"],
                 "conflict":conflict.get(uid,{}),"support":support.get(uid,{}),
                 "application":apps.get(uid,{}),"gap":gaps.get(uid,{}),
                 "errors":{n:e[uid] for n,e in (("conflict",ce),("support",se),("application",ae),
                           ("gap",ge),("unit_scope",qe),("gap_scope",gqe)) if uid in e}}
            if valid(item):
                unit_probe=probe_one(g,folder/"full_unit",aux,target,u,ev,task_text,support[uid],scopes.get(uid))
            else:
                unit_probe={"B":None,"status":"ineligible","probe_target":u}
            row["unit_probe"]=unit_probe
            if row["gap"].get("status")=="confirmed_gap":
                span=g.probe_target(u,row["gap"])
                row["gap_probe"]=(unit_probe if span==u else
                   probe_one(g,folder/"gap_span",aux,target,span,ev,task_text,support[uid],gap_scopes.get(uid)))
            rows.append(row)
            save(out/"knowledge_units.json",rows)
            print(tid,uid,"of",len(items),unit_probe["status"],flush=True)
        gap_rows=summarize_gaps(inventory,rows)
        save(out/"gap_characterization.json",gap_rows)
        save(out/"complete.json",{"task":tid,"units":len(rows),"gaps":len(gap_rows),
                                 "coverage":inventory["coverage"],"trajectory_truncated":truncated})
        print(tid,"COMPLETE",flush=True)


def summarize(out, cohort):
    c=collections.Counter()
    unit_states=collections.Counter()
    support=collections.Counter()
    application=collections.Counter()
    cross=collections.Counter()
    gaps=collections.Counter()
    for row in cohort:
        folder=out/row["task"]
        if not (folder/"complete.json").exists():
            continue
        c["completed_tasks"]+=1
        inv=read(folder/"gap_inventory_summary.json")
        c["partial_coverage_tasks"]+=int(inv["coverage"]=="partial")
        c["tasks_with_12_gap_cap"]+=int(len(inv["gaps"])==12)
        for r in read(folder/"knowledge_units.json"):
            s=r["support"].get("support","unassessed")
            a=r["application"].get("application","unassessed")
            b=r["unit_probe"]["status"]
            c["units"]+=1
            if r["support"].get("explicitly_provided") is True:
                c["explicit_repo_units"]+=1
            if r["support"].get("task_explicitly_provided") is True:
                c["explicit_task_units"]+=1
            support[s]+=1
            application[a]+=1
            unit_states[b]+=1
            cross[f"{s} | {a} | {b}"]+=1
        gaps.update(r["status"] for r in read(folder/"gap_characterization.json"))
    n=sum(gaps.values())
    valid=sum(gaps[k] for k in ("all_demonstrated","none_demonstrated","mixed"))
    result={"planned_tasks":len(cohort),"preflight_eligible_tasks":sum(r["eligible"] for r in cohort),
            "counts":dict(c),"repository_support":dict(support),"application":dict(application),
            "unit_probe_states":dict(unit_states),"unit_cross_tab":dict(cross),
            "independent_observed_gaps":n,"gap_status":dict(gaps),"fully_classified_gaps":valid,
            "gap_all_demonstrated_pct_of_classified":100*gaps["all_demonstrated"]/valid if valid else None,
            "gap_any_demonstrated_pct_of_classified":100*(gaps["all_demonstrated"]+gaps["mixed"])/valid if valid else None,
            "gap_all_demonstrated_pct_of_all_observed_lower_bound":100*gaps["all_demonstrated"]/n if n else None,
            "note":"Gap denominator is independently inventoried gaps in completed analysis tasks only. No unmatched or inconclusive gap is counted as a negative. Mixed means both demonstrated and not-demonstrated matched targets. No internal knowledge claim."}
    save(out/"summary.json",result)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--execute",action="store_true",help="Enable paid API requests")
    p.add_argument("--limit",type=int,default=0,help="Limit eligible tasks in lexical order; 0=all")
    p.add_argument("--task",action="append",default=[],help="Restrict to specific task IDs")
    p.add_argument("--tag",default="baseline_empirical_skillx_v1")
    p.add_argument("--max-new-calls",type=int,default=200,help="New API request cap per invocation, NOT a USD cap")
    args=p.parse_args()
    require(re.fullmatch(r"baseline_empirical_[A-Za-z0-9_-]+",args.tag),"Use distinct baseline_empirical_ tag")
    require(args.limit>=0 and args.max_new_calls>0,"Invalid limits")
    core=ROOT/"rgkp/v5_unified_core_frozen11.py"
    require(core.is_file() and sha(core)==CORE_SHA,"Frozen core missing or differs from uploaded copy")
    import rgkp.v5_unified_core_frozen11 as g
    tasks,models,rows=corpus(g)
    print("Target:", models["target_agent"]["model_id"],"Aux:",models["auxiliary_model"]["model_id"])
    print("Tasks:",len(rows),"Eligible:",sum(r["eligible"] for r in rows))
    for r in rows:
        print(r["task"],"READY" if r["eligible"] else "BLOCKED",
              r["source"],"extraction:",r["extraction_library_exists"],
              "marker:",r["packaging_marker"],
              "" if r["eligible"] else r["rejected_sources"])
    out=ROOT/"results"/args.tag
    out.mkdir(parents=True,exist_ok=True)
    if (out/"cohort.json").exists():
        require(read(out/"cohort.json")==rows,"Cohort inputs changed; choose a new --tag")
    else:
        save(out/"cohort.json",rows)
    if not args.execute:
        print("PREFLIGHT ONLY: no API calls. Cohort:",out/"cohort.json")
        return
    if args.task:
        require(set(args.task)<={r["task"] for r in rows if r["eligible"]},"Requested task is missing or blocked")
    selected=[r for r in rows if r["eligible"] and (not args.task or r["task"] in args.task)]
    if args.limit:
        selected=selected[:args.limit]
    require(bool(selected), "No eligible tasks; inspect cohort provenance and source runs first")
    original_reserve=g.reserve_call
    def bounded(stage):
        if g.NEW_CALLS>=args.max_new_calls:
            raise g.CallLimitReached("New request cap reached; rerun same command to resume")
        original_reserve(stage)
    g.reserve_call=bounded
    task_map={t["task_id"]:t for t in tasks}
    failures={}
    for r in selected:
        tid=r["task"]
        try:
            run_task(g,task_map[tid],r,models,out/tid)
        except g.CallLimitReached as e:
            print("PAUSED:",e,flush=True)
            break
        except Exception as e:
            failures[tid]=f"{type(e).__name__}: {e}"
            save(out/tid/"last_error.json",{"error":failures[tid]})
            print("STOPPED at",tid,failures[tid],flush=True)
            break
    print(json.dumps(summarize(out,rows),indent=2))
    print("New API calls:",g.NEW_CALLS)
    if failures:
        sys.exit(1)


if __name__=="__main__":
    main()
