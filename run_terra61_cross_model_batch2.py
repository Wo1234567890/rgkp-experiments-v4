#!/usr/bin/env python3
"""Run GPT-6.1 Terra via Codex on EC2, reusing the validated frozen Haiku input bundle."""
import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import time
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODEL = "gpt-6.1-terra"
CODEX_VERSION = "0.130.0"
EFFORT = "medium"
REV = "v5_dev_guard12_frozen11"
PREFIX = REV + "_haiku_"
BLOCKED = {
    "add-uint-support": "Missing Batch 2 frozen skill and unvalidated PyTorch adapter",
    "django-patterns": "Missing Batch 2 frozen skill",
    "dotnet-backend-patterns": "Missing Batch 2 frozen skill and GPT-5.4 mapping",
    "gitlab-ci-patterns": "Missing Batch 2 frozen skill",
}
CONDITIONS = ("no_skill", "rgkp")
OUT = ROOT / "results/cross_model_terra61_batch2_v1"
BUNDLE = ROOT / "frozen11_sonnet55_batch2.zip"

def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)

def digest(data):
    return hashlib.sha256(data).hexdigest()

def sha(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def save(p, d):
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(p)

def load_bundle():
    with zipfile.ZipFile(BUNDLE) as z:
        require(z.testzip() is None, "Corrupt bundle")
        rows = json.loads(z.read("cohort.json"))
        require(len(rows) == len({r["task_id"] for r in rows}) == 50, "Unexpected cohort")
        require(set(BLOCKED) <= {r["task_id"] for r in rows}, "Missing held-out entries")
        output = []
        for r in rows:
            tid = r["task_id"]
            t = r["task_metadata"]
            require(t["task_id"] == tid and Path(tid).name == tid and tid not in (".", ".."), "Bad task id")
            task = z.read(f"{tid}/task.md")
            require(t.get("batch") == "batch2" and digest(task) == r["task_sha256"], "Wrong batch or task hash: " + tid)
            if tid in BLOCKED:
                require(r.get("blocked_reason") == BLOCKED[tid], "Unexpected held-out entry: " + tid)
                output.append((r, task, None, None))
                continue
            require("blocked_reason" not in r, "Unexpected held-out entry: " + tid)
            skill = z.read(f"{tid}/refined.md")
            mf = z.read(f"{tid}/manifest.json")
            m = json.loads(mf)
            require(digest(task) == r["task_sha256"] and digest(skill) == r["skill_sha256"]
                    and digest(mf) == r["skill_manifest_sha256"] and m["refined_sha"] == digest(skill)
                    and m["revision"] == REV and m["mode"] == r["skill_mode"], "Bundle hash mismatch: " + tid)
            output.append((r, task, skill, mf))
    return output

def docker(*a):
    return subprocess.check_output(["docker", *a], text=True, timeout=600).strip()

def preflight():
    from docker.environment import DockerEnvironment
    entries = load_bundle()
    ready, rows = [], []
    checked_images = set()
    for r, task, skill, mf in entries:
        tid = r["task_id"]
        row = dict(r)
        try:
            # Match the presently validated GPT-5.4 cohort. Embedded PyTorch is a separately validated extension.
            require(tid not in BLOCKED, BLOCKED.get(tid, ""))
            t = r["task_metadata"]
            require(t["repo_source"] == "git", "Unexpected embedded repository")
            base = json.loads(docker("image", "inspect", t["docker_image"]))[0]
            base_name = t["docker_image"].split("@",1)[0].rsplit("/",1)[-1].split(":",1)[0]
            tag = f"rgkp-gpt54/{base_name}:codex-{CODEX_VERSION}"
            info = json.loads(docker("image", "inspect", tag))[0]
            base_layers = base["RootFS"]["Layers"]
            require(info["RootFS"]["Layers"][:len(base_layers)] == base_layers,
                    "Codex image is not derived from expected base image")
            runtime_task = {**t, "docker_image": info["Id"]}
            env = DockerEnvironment(runtime_task)
            require(not any(s.partition("=")[0] in ("ANTHROPIC_API_KEY","OPENAI_API_KEY")
                            and s.partition("=")[2] for s in info.get("Config",{}).get("Env",[]) or []),
                    "Image contains API credentials")
            if env.image_id not in checked_images:
                help_text = docker("run", "--rm", "--pull=never", "--entrypoint", "codex", env.image_id, "exec", "--help")
                for flag in ("--model", "--ignore-user-config", "--ephemeral", "--sandbox", "--json"):
                    require(flag in help_text, "Codex CLI missing flag: " + flag)
                checked_images.add(env.image_id)
            require(env.snapshot and env.snapshot.is_dir(), "Missing repository")
            head = subprocess.check_output(["git","-C",str(env.snapshot),"rev-parse","HEAD"], text=True).strip()
            status = subprocess.check_output(["git","-C",str(env.snapshot),"status","--porcelain"], text=True).strip()
            require(head == t["repo_commit"] and not status, "Repository commit or status mismatch")
            row.update(ready=True, image_id=env.image_id, base_image_id=base["Id"], runtime_image_tag=tag, platform=env.platform, repo_path=env.repo_path)
            ready.append((row, task, skill, mf))
            print("READY:", tid, r["skill_mode"], flush=True)
        except Exception as e:
            row.update(ready=False, blocked_reason=str(e))
            print("BLOCKED:", tid, str(e), flush=True)
        rows.append(row)
    plan = dict(batch="batch2", model=MODEL, bundle_sha256=sha(BUNDLE), rows=rows, replicates=3, conditions=list(CONDITIONS),
                budget_usd=None, budget_enforced=False, reasoning_effort=EFFORT, codex_version=CODEX_VERSION, verifier=False, skill_generation=False, probing=False,
                runner_sha256=sha(Path(__file__)),
                environment_sha256=sha(ROOT/"docker/environment.py"))
    require({r["task_id"] for r in rows if not r["ready"]} == set(BLOCKED) and len(ready) == 46, "EC2 cohort differs from local GPT-5.4: resolve unexpected blocked tasks")
    print("PREFLIGHT:",len(ready),"ready tasks;",50-len(ready),"blocked;",len(ready)*6,"ready runs;",flush=True)
    print("Codex CLI dollar cap: NOT ENFORCED; model identity may be unverified.",flush=True)
    return ready, plan

def archive(env, path):
    with path.open("wb") as f:
        p = subprocess.Popen(["docker","cp",f"{env.name}:{env.repo_path}/.","-"],stdout=subprocess.PIPE)
        try:
            z = subprocess.Popen(["gzip","-1"],stdin=p.stdout,stdout=f)
            p.stdout.close()
            try:
                require(z.wait(timeout=1200)==0,"gzip archive failed")
                require(p.wait(timeout=60)==0,"docker cp archive failed")
            finally:
                if z.poll() is None:
                    z.kill()
                    z.wait()
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()


def run_codex(env, prompt, d, timeout):
    prefix = ["docker","exec","-i","-w",env.repo_path,env.name]
    key = os.environ["OPENAI_API_KEY"]
    # Dedicated home for CLI authentication; never archive this directory.
    login = subprocess.run(prefix+["/bin/sh","-c",
        'set -eu; export CODEX_HOME="$HOME/.rgkp-terra-codex"; mkdir -p "$CODEX_HOME"; chmod 700 "$CODEX_HOME"; codex login --with-api-key'],
        input=key.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if login.returncode:
        save(d/"agent_errors.json",{"error":"Codex authentication failed", "exit_code":login.returncode})
        raise RuntimeError("Codex authentication failed")
    cmd = prefix+["/bin/sh","-c",r'''
        set -eu
        export CODEX_HOME="$HOME/.rgkp-terra-codex"
        exec codex exec --model "$1" -c "model_reasoning_effort=\"$2\"" \
           -c 'approval_policy="never"' --ignore-user-config --ephemeral \
           --sandbox danger-full-access --json -
        ''', "rgkp-terra", MODEL, EFFORT]
    start = time.monotonic()
    timed_out = False
    exit_code = None
    with (d/"trajectory.jsonl").open("wb") as stdout, (d/"stderr.log").open("wb") as stderr:
        try:
            proc = subprocess.run(cmd,input=prompt.encode(),stdout=stdout,stderr=stderr,timeout=timeout)
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
    usage = {}
    errors = []
    actual_models = set()
    completed = False
    failed = False
    turns = 0
    tool_calls = set()
    terminal = {}
    with (d/"trajectory.jsonl").open(encoding="utf-8",errors="replace") as f:
        for line in f:
            try: ev = json.loads(line)
            except json.JSONDecodeError: continue
            kind = ev.get("type")
            if kind == "turn.completed":
                turns += 1
                completed = True
                terminal = ev
                for k,v in ev.get("usage",{}).items():
                    if isinstance(v,(int,float)):
                        usage[k] = usage.get(k,0) + v
                # Only provider response metadata is independent of requested CLI config.
                response = ev.get("response")
                if isinstance(response,dict) and isinstance(response.get("model"),str):
                    actual_models.add(response["model"])
            elif kind == "turn.failed":
                failed = True
                terminal = ev
                errors.append(ev.get("error"))
            elif kind == "error":
                errors.append(ev.get("message"))
            elif kind == "item.completed":
                item = ev.get("item") or {}
                if item.get("type") in ("command_execution","file_change","mcp_tool_call","web_search") and item.get("id"):
                    tool_calls.add(item["id"])
                if item.get("type")=="error":
                    errors.append(item.get("message"))
    actual_model = next(iter(actual_models)) if len(actual_models)==1 else None
    if len(actual_models)>1:
        failed = True
        errors.append("Multiple provider-reported models")
    total_in = usage.get("input_tokens")
    cached = usage.get("cached_input_tokens")
    output = usage.get("output_tokens")
    # Approximation at published short-context standard rates; no inferred cache-write charge.
    estimate = None
    if all(isinstance(x,(int,float)) for x in (total_in,cached,output)) and total_in>=cached:
        estimate = ((total_in-cached)*1.0 + cached*0.05 + output*5.0)/1_000_000
    metrics = dict(requested_model=MODEL,actual_model=actual_model,model_identity_verified=actual_model==MODEL,
                   reasoning_effort=EFFORT,agent_harness="codex",codex_version=CODEX_VERSION,
                   exit_code=exit_code,timed_out=timed_out,wall_time_sec=time.monotonic()-start,
                   input_tokens=total_in,cache_read_tokens=cached,output_tokens=output,
                   cache_creation_tokens=usage.get("cache_write_input_tokens"),
                   raw_usage=usage,num_turns=turns,tool_calls=len(tool_calls),cost_usd=None,
                   estimated_token_cost_usd=estimate,budget_enforced=False,
                   execution_completed=exit_code==0 and not timed_out and completed and not failed)
    save(d/"result.json",terminal)
    save(d/"agent_errors.json",errors)
    return metrics

def run_one(entry, cond, rep, planhash):
    from docker.environment import DockerEnvironment
    r, task, skill, mf = entry
    tid = r["task_id"]
    d = OUT/cond/tid/f"run_{rep:02d}"
    require(shutil.disk_usage(ROOT).free >= 30*1024**3, "Disk below 30 GiB: stop new jobs")
    d.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    text = task.decode("utf-8")
    prompt = text if cond == "no_skill" else text.rstrip() + "\n\nAdditional skill guidance for this task:\n\n" + skill.decode("utf-8")
    (d/"task.md").write_bytes(task)
    (d/"prompt.txt").write_text(prompt, encoding="utf-8")
    if cond == "rgkp":
        (d/"SKILL.md").write_bytes(skill)
        (d/"skill_source_manifest.json").write_bytes(mf)
    save(d/"metadata.json",r["task_metadata"])
    save(d/"execution_config.json",dict(cohort_sha256=planhash, model=MODEL, condition=cond, replicate=rep,
          task_sha256=r["task_sha256"], skill_sha256=r["skill_sha256"] if cond=="rgkp" else None,
          skill_mode=r["skill_mode"] if cond=="rgkp" else None, budget_usd=None, budget_enforced=False, reasoning_effort=EFFORT, verifier=False))
    env = None
    snapshot_ok = False
    metrics = {}
    error = None
    systemic = False
    try:
        env = DockerEnvironment({**r["task_metadata"],"docker_image":r["image_id"]})
        require(env.image_id == r["image_id"] and env.repo_path == r["repo_path"], "Environment changed")
        env.start()
        info = json.loads(docker("inspect",env.name))[0]
        h = info["HostConfig"]
        require(not h["Privileged"] and not info["Mounts"] and h["NetworkMode"]!="host" and h["PidMode"]!="host", "Unsafe container")
        check = env.execute("git rev-parse HEAD && git status --porcelain")
        require(check["exit_code"] == 0 and check["stdout"].splitlines() == [r["task_metadata"]["repo_commit"]], "Initial repository mismatch")
        user = env.execute('test "$(id -u)" -ne 0 && test ! -S /var/run/docker.sock')
        require(user["exit_code"] == 0, "Unsafe container user")
        v = env.execute("codex --version")
        require(v["exit_code"] == 0 and v["stdout"].strip() == "codex-cli "+CODEX_VERSION, "Codex version mismatch")
        save(d/"initial_repository.json",check)
        save(d/"environment.json",dict(container=env.name,image_id=env.image_id,platform=env.platform,repo_path=env.repo_path,codex_version=v["stdout"].strip()))
        print("START:",cond,tid,rep,flush=True)
        try:
            metrics = run_codex(env,prompt,d,timeout=r["task_metadata"].get("timeout_sec") or 1800)
        except Exception as e:
            error = "Agent exception: "+str(e)
        metrics["model_identity_verified"] = metrics.get("actual_model") == MODEL
        metrics["execution_completed"] = bool(metrics.get("execution_completed") and (not metrics.get("actual_model") or metrics["model_identity_verified"]))
        metrics["verifier_executed"] = False
        save(d/"metrics.json",metrics)
        if metrics.get("actual_model") and not metrics["model_identity_verified"]:
            systemic = True
            error = "Model identity mismatch"
        if not metrics["execution_completed"] and not error:
            error = "Agent incomplete (see metrics/result)"
        if not metrics["execution_completed"]:
            if error and "authentication failed" in error.lower(): systemic = True
            signals = "\n".join((d/n).read_text(errors="replace")[-16000:] for n in ("stderr.log","result.json","agent_errors.json") if (d/n).exists()).lower()
            if any(s in signals for s in ("credit balance","insufficient_quota","authentication failed","invalid api key","certificate verify failed","model not found","not authorized","overloaded_error","rate_limit_error","unsupported model","unknown model","unexpected argument","waiting for network","invalid_api_key","insufficient_quota","401 unauthorized")):
                systemic = True
        # Stop container first: on timeout the docker exec child may still be running.
        docker("stop","--time","10",env.name)
        path = d/"repository.tar.gz"
        archive(env,path)
        snapshot_ok = True
    except Exception as e:
        error = str(e)
        # Resource/safety failures stop scheduling. Other task-local failures are preserved.
        if any(s in str(e).lower() for s in ("unsafe container","environment changed","no space left","disk below")):
            systemic = True
    finally:
        if env and env.created:
            if snapshot_ok:
                try:
                    env.stop()
                except Exception as e:
                    error = (error or "")+"; cleanup failed: "+str(e)
                    systemic = True
            else:
                print("PRESERVED CONTAINER:",env.name,flush=True)
    completed = bool(metrics.get("execution_completed") and snapshot_ok and not error)
    summary = dict(task=tid,condition=cond,replicate=rep,requested_model=MODEL,actual_model=metrics.get("actual_model"),
                   model_identity_verified=metrics.get("model_identity_verified",False),execution_completed=completed,
                   timed_out=metrics.get("timed_out"),agent_time_sec=metrics.get("wall_time_sec"),
                   total_time_sec=round(time.monotonic()-start,2),input_tokens=metrics.get("input_tokens"),
                   output_tokens=metrics.get("output_tokens"),cache_read_tokens=metrics.get("cache_read_tokens"),
                   cache_creation_tokens=metrics.get("cache_creation_tokens"),cost_usd=None,estimated_token_cost_usd=metrics.get("estimated_token_cost_usd"),
                   archive_bytes=(d/"repository.tar.gz").stat().st_size if snapshot_ok else None,
                   snapshot_preserved=snapshot_ok,verifier_executed=False,error=error,systemic_error=systemic)
    save(d/"summary.json",summary)
    save(d/"manifest.json",dict(execution_completed=completed, snapshot_preserved=snapshot_ok,
         evaluation_status="pending",artifact_sha256={p.name:sha(p) for p in d.iterdir() if p.is_file() and p.name!="manifest.json"}))
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    return summary

def existing(d, planhash):
    if not d.exists(): return "new"
    if not (d/"manifest.json").exists(): return "incomplete_preserved"
    try:
        m=json.loads((d/"manifest.json").read_text())
        c=json.loads((d/"execution_config.json").read_text())
        require(c["cohort_sha256"]==planhash,"Cohort mismatch")
        for n,h in m["artifact_sha256"].items():
            require(Path(n).name==n and sha(d/n)==h,"Artifact mismatch")
        return "completed" if m["execution_completed"] else "failed_preserved"
    except Exception:
        return "invalid_preserved"

def main():
    p=argparse.ArgumentParser()
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--execute",action="store_true")
    p.add_argument("--workers",type=int,choices=[1,2,3],default=1)
    p.add_argument("--round",type=int,choices=[1,2,3])
    p.add_argument("--task",action="append",default=[])
    p.add_argument("--ack-no-budget-cap",action="store_true",help="Required for paid execution; Codex does not enforce a dollar cap.")
    p.add_argument("--allow-blocked",action="store_true")
    a=p.parse_args()
    from dotenv import load_dotenv
    load_dotenv(ROOT/".env")
    require(os.getenv("OPENAI_API_KEY"),"Missing OPENAI_API_KEY")
    entries,plan=preflight()
    if not a.execute: return
    require(a.ack_no_budget_cap,"Use --ack-no-budget-cap to explicitly accept uncapped Codex execution")
    require(len(entries)==46 and a.allow_blocked,"Exactly 46 ready tasks and explicit --allow-blocked required")
    byid={e[0]["task_id"]:e for e in entries}
    require(all(t in byid for t in a.task),"Requested task not ready")
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/".run.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        path=OUT/"cohort.json"
        if path.exists():
            require(json.loads(path.read_text())==plan,"Cohort changed; preserve existing results")
        else: save(path,plan)
        ph=sha(path)
        states=Counter()
        jobs=[]
        for rep in ([a.round] if a.round else range(1,4)):
            for i,e in enumerate(entries):
                tid=e[0]["task_id"]
                if a.task and tid not in a.task: continue
                for cond in (CONDITIONS if (i+rep)%2 else CONDITIONS[::-1]):
                    s=existing(OUT/cond/tid/f"run_{rep:02d}",ph)
                    states[s]+=1
                    if s=="new": jobs.append((e,cond,rep))
        require(not states["invalid_preserved"],"Invalid prior artifact; inspect before paid runs")
        print("SELECTED:",dict(states),"new jobs:",len(jobs),flush=True)
        counts=Counter()
        cost=0.0
        stopped=False
        it=iter(jobs)
        with ThreadPoolExecutor(max_workers=a.workers) as pool:
            pending={}
            def submit():
                item=next(it,None)
                if item: pending[pool.submit(run_one,*item,ph)]=item
            for _ in range(a.workers): submit()
            while pending:
                done,_=wait(pending,return_when=FIRST_COMPLETED)
                for fut in done:
                    item=pending.pop(fut)
                    try:
                        result=fut.result()
                        counts["completed" if result["execution_completed"] else "failed_preserved"]+=1
                        cost+=result.get("estimated_token_cost_usd") or 0
                        stopped |= result["systemic_error"]
                    except Exception as e:
                        counts["runner_error"]+=1
                        stopped=True
                        print("RUNNER ERROR:",item[0][0]["task_id"],str(e),flush=True)
                save(OUT/"progress.json",dict(preexisting=dict(states),new=dict(counts),estimated_token_cost_usd=cost,stopped=stopped))
                if not stopped:
                    for _ in done: submit()
        print("FINISHED:",dict(counts),"estimated token USD (not billed cost)",round(cost,4),"stopped:",stopped,flush=True)
        if stopped: raise SystemExit("Systemic failure: review before continuing")

if __name__=="__main__":
    main()
