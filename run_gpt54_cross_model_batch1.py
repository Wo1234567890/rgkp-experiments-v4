#!/usr/bin/env python3

import os
import json
import gzip
import time
import shutil
import hashlib
import argparse
import subprocess
import fcntl
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent

os.environ["RGKP_MODEL_CONFIG"] = \
    "models_gpt54_local_frozen11.yaml"
os.environ["RGKP_INFRA_REVISION"] = "legacy"
os.environ["RGKP_ALLOW_CODEX_PILOT"] = "1"

load_dotenv(ROOT / ".env", override=True)

from agents.codex_agent_local_frozen11 import CodexAgent
from docker.environment import DockerEnvironment
from utils.model_config import get_target_config

MODEL = "gpt-5.4-2026-03-05"

CONDITIONS = ("no_skill", "rgkp")
BASE = ROOT / "results/v4"
PREFIX = "v5_dev_guard12_frozen11_haiku_"
FOURTH = set("istio-traffic-management k8s-manifest-generator llm-evaluation prompt-engineering-patterns python-observability python-resilience risk-metrics-calculation turborepo xlsx".split())
SPECIAL = "add-uint-support"
OUT = ROOT / "results/cross_model_gpt54_batch1_v1"
REVISION = "v5_dev_guard12_frozen11"

def source_dir(tid):
    tag = ("add_uint_unlimited_v1" if tid == SPECIAL else
           "fourth10_base_v1" if tid in FOURTH else "remaining40_base_v1")
    return BASE / (PREFIX + tag) / "batch1" / tid


def save(path, obj):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def docker(*args):
    return subprocess.check_output(
        ["docker", *args], text=True, timeout=600
    ).strip()


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def preflight():
    import ssl
    config = get_target_config()
    require(config["model_id"] == MODEL, "Wrong model configuration")
    require(os.getenv("OPENAI_API_KEY"), "Missing OPENAI_API_KEY")
    ca_path = os.getenv("RGKP_CA_CERT")
    require(ca_path and Path(ca_path).is_file(), "Missing RGKP_CA_CERT")
    ca = Path(ca_path).read_bytes()
    der = ssl.PEM_cert_to_DER_cert(ca.decode())
    require(hashlib.sha256(der).hexdigest() ==
            "04f61f1d13aae1d16573dc2c37f796fdf4ac97713a6959ebb11d2473958b1a53",
            "Unexpected CA fingerprint")
    tasks = json.loads((ROOT/"metadata/batch1.json").read_text())
    require(len(tasks) == len({t["task_id"] for t in tasks}) == 49, "Unexpected Batch 1 cohort")
    images = json.loads((ROOT/"configs/gpt54_images_local_frozen11.json").read_text())["images"]
    entries, rows = [], []
    counts = Counter()
    for task in sorted(tasks, key=lambda x: x["task_id"]):
        tid = task["task_id"]
        skill_path = source_dir(tid)/"refined.md"
        manifest_path = source_dir(tid)/"manifest.json"
        require(skill_path.is_file() and manifest_path.is_file(), "Missing frozen skill: "+tid)
        skill = skill_path.read_text()
        manifest = json.loads(manifest_path.read_text())
        mode = manifest.get("mode")
        require(manifest.get("revision") == REVISION, "Wrong skill revision: "+tid)
        require(mode in ("generic_fallback", "conditional_only", "refined", "revision_augmented"), "Unknown mode: "+tid)
        require(skill.strip() and manifest.get("refined_sha") == sha(skill_path), "Invalid frozen skill: "+tid)
        counts[mode] += 1
        row = {
            "task_id": tid, "task_metadata": task,
            "task_sha256": sha(ROOT/task["task_file"]),
            "source_skill": str(skill_path.relative_to(ROOT)),
            "skill_sha256": sha(skill_path),
            "skill_manifest_sha256": sha(manifest_path),
            "skill_mode": mode, "timeout_sec": task.get("timeout_sec") or 1800,
        }
        if tid == SPECIAL:
            require(task["repo_source"] == "docker_image", "Unexpected PyTorch metadata")
            require(task.get("embedded_repo_commit"), "Missing embedded commit")
            row.update({"ready":False,"blocked_reason":"Embedded PyTorch adapter and GPT-5.4 image not validated"})
            rows.append(row)
            print("BLOCKED:", tid, row["blocked_reason"], flush=True)
            continue
        require(task["repo_source"] == "git", "Unexpected embedded repository: "+tid)
        image = images.get(task["docker_image"])
        require(image, "Missing GPT-5.4 image mapping: "+tid)
        info = json.loads(docker("image","inspect",image["image"]))[0]
        actual = info["Id"]
        require(actual == image["image_id"], "Image mismatch: "+tid)
        require(not any(e.partition("=")[0] in ("OPENAI_API_KEY","ANTHROPIC_API_KEY") and e.partition("=")[2]
                        for e in info.get("Config",{}).get("Env",[]) or []), "Image contains API credentials: "+tid)
        runtime_task = dict(task)
        runtime_task["docker_image"] = image["image"]
        env = DockerEnvironment(runtime_task)
        require(env.image_id == actual, "Runtime image mismatch: "+tid)
        require(env.snapshot and env.snapshot.is_dir(), "Missing repository: "+tid)
        head = subprocess.check_output(["git","-C",str(env.snapshot),"rev-parse","HEAD"], text=True).strip()
        status = subprocess.check_output(["git","-C",str(env.snapshot),"status","--porcelain"], text=True).strip()
        require(head == task["repo_commit"] and not status, "Repository mismatch or dirty: "+tid)
        row.update({"ready":True,"image_id":actual,"platform":env.platform,
                    "repo_path":env.repo_path,"codex_version":image["codex_version"]})
        rows.append(row)
        entries.append((task,runtime_task,image,skill,skill_path,manifest_path,row))
        print("READY:",tid,"mode:",mode,"bytes:",len(skill.encode()),flush=True)
    require(len(entries)==48, "Unexpected standard task count")
    plan = {"batch":"batch1","requested_model":MODEL,"reasoning_effort":config["reasoning_effort"],
            "conditions":list(CONDITIONS),"replicates":3,"planned_runs":294,
            "ready_runs":288,"blocked_runs":6,"skill_modes":dict(counts),
            "verifier_executed":False,"skill_generation":False,"budget_enforced":False,
            "runner_sha256":sha(Path(__file__)),
            "agent_sha256":sha(ROOT/"agents/codex_agent_local_frozen11.py"),
            "environment_sha256":sha(ROOT/"docker/environment.py"),
            "model_config_sha256":sha(ROOT/"configs/models_gpt54_local_frozen11.yaml"),
            "image_config_sha256":sha(ROOT/"configs/gpt54_images_local_frozen11.json"),
            "runtime_image_mapping_sha256":sha(ROOT/"configs/codex_images.json"),
            "tasks":rows}
    return config,entries,plan


def execute(config, entry, condition, rep, plan):

    task, runtime_task, image, skill, skill_path, mf, row = entry
    tid = task["task_id"]

    d = OUT / condition / tid / f"run_{rep:02d}"

    require(not d.exists(), "Existing run preserved: "+str(d))
    require(shutil.disk_usage(ROOT).free >= 30*1024**3, "Host free disk below 30 GiB")
    require(sha(skill_path)==row["skill_sha256"] and sha(mf)==row["skill_manifest_sha256"],
            "Frozen skill changed: "+tid)
    require(sha(ROOT/task["task_file"])==row["task_sha256"], "Task changed: "+tid)

    d.mkdir(parents=True, exist_ok=False)

    task_text = (ROOT / task["task_file"]).read_text()

    prompt = task_text

    if condition == "rgkp":
        (d / "SKILL.md").write_text(skill)
        prompt = (
            task_text.rstrip()
            + "\n\nAdditional skill guidance for this task:\n\n"
            + skill
        )

    (d / "task.md").write_text(task_text)
    (d / "prompt.txt").write_text(prompt)

    save(d / "metadata.json", task)

    save(d / "execution_config.json", {
        "condition": condition,
        "replicate": rep,
        "task_id": tid,
        "cohort_sha256": sha(OUT/"cohort.json"),
        "task_sha256": row["task_sha256"],
        "skill_mode": row["skill_mode"] if condition == "rgkp" else None,
        "model": MODEL,
        "reasoning_effort": config["reasoning_effort"],
        "source_skill": str(skill_path) if condition == "rgkp" else None,
        "skill_sha256": sha(skill_path) if condition == "rgkp" else None,
        "skill_manifest_sha256": sha(mf) if condition == "rgkp" else None,
        "agent_sha256": sha(ROOT / "agents/codex_agent_local_frozen11.py"),
        "verifier_executed": False,
        "budget_usd": None,
        "budget_enforced": False
    })

    env = DockerEnvironment(runtime_task)

    require(env.image_id == row["image_id"] and env.repo_path == row["repo_path"], "Runtime environment changed")
    original_stop = env.stop

    # On timeout, stop rather than remove the container,
    # allowing its repository to be preserved afterward.
    def stop_only():
        docker("stop", "--time", "10", env.name)

    env.stop = stop_only

    snapshot_ok = False
    metrics = {}
    started_at = time.monotonic()

    try:
        env.start()

        # Configure trusted CA in disposable container only.
        import ssl
        import hashlib

        ca = Path(os.environ["RGKP_CA_CERT"]).read_bytes()
        der = ssl.PEM_cert_to_DER_cert(ca.decode())
        fingerprint = hashlib.sha256(der).hexdigest()

        expected = (
            "04f61f1d13aae1d16573dc2c37f796fdf"
            "4ac97713a6959ebb11d2473958b1a53"
        )

        if fingerprint != expected:
            raise RuntimeError("Unexpected CA fingerprint")

        print("Installing trusted CA:", tid, flush=True)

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
            timeout=120,
            check=True
        )

        probe = subprocess.run(
            [
                "docker", "exec", env.name,
                "/bin/sh", "-c",
                "curl -sS --connect-timeout 10 --max-time 20 "
                "-o /dev/null -w '%{http_code}' "
                "https://api.openai.com/v1/models"
            ],
            capture_output=True,
            text=True,
            timeout=30
        )

        (d / "tls_environment.json").write_text(
            json.dumps({
                "ca_sha256": fingerprint,
                "certificate_verification": True,
                "http_status": probe.stdout.strip(),
                "exit_code": probe.returncode,
                "stderr": probe.stderr
            }, indent=2)
        )

        if probe.returncode != 0 or probe.stdout.strip() != "401":
            raise RuntimeError(
                "Container HTTPS preflight failed: "
                + probe.stderr
                + probe.stdout
            )

        print("CONTAINER HTTPS PASSED", flush=True)

        info = json.loads(docker("inspect", env.name))[0]
        hc = info["HostConfig"]

        require(not hc["Privileged"], "Privileged container")
        require(not info["Mounts"], "Unexpected mounts")
        require(hc["NetworkMode"] != "host", "Unexpected network")
        require(hc["PidMode"] != "host", "Unexpected PID mode")

        check = env.execute(
            "git rev-parse HEAD && git status --porcelain"
        )

        require(
            check["exit_code"] == 0
            and check["stdout"].splitlines() == [task["repo_commit"]],
            "Repository baseline mismatch"
        )

        user = env.execute(
            'test "$(id -u)" -ne 0 && '
            'test ! -S /var/run/docker.sock'
        )

        require(user["exit_code"] == 0, "Unsafe container user")

        version = env.execute("codex --version")

        require(
            version["exit_code"] == 0
            and version["stdout"].strip() == image["codex_version"],
            "Codex version mismatch"
        )

        save(d / "initial_repository.json", check)

        save(d / "environment.json", {
            "container": env.name,
            "image_id": env.image_id,
            "platform": env.platform,
            "repo_path": env.repo_path,
            "codex_version": version["stdout"].strip()
        })

        agent = CodexAgent(MODEL, config["reasoning_effort"])

        print(
            "START:", condition, tid, f"run_{rep:02d}",
            flush=True
        )

        try:
            metrics = agent.run(
                environment=env,
                prompt=prompt,
                output_dir=d,
                timeout=task.get("timeout_sec") or 1800,
                budget=None
            )
        except Exception as e:
            save(d / "agent_error.json", {
                "type": type(e).__name__,
                "message": str(e)
            })

        metrics["verifier_executed"] = False
        save(d / "metrics.json", metrics)

        running = docker(
            "inspect", env.name,
            "--format", "{{.State.Running}}"
        ) == "true"

        if running:

            patch_command = (
                'set -e; '
                'idx=$(mktemp); '
                'trap \'rm -f "$idx"\' EXIT; '
                'cp .git/index "$idx"; '
                'export GIT_INDEX_FILE="$idx"; '
                'git add -N -- .; '
                'git diff --binary HEAD'
            )

            with (d / "changes.patch").open("wb") as fp, \
                 (d / "patch_stderr.log").open("wb") as err:

                result = subprocess.run(
                    [
                        "docker", "exec",
                        "-w", env.repo_path,
                        env.name,
                        "/bin/sh", "-c", patch_command
                    ],
                    stdout=fp,
                    stderr=err,
                    timeout=600
                )

            save(d / "patch_status.json", {
                "exit_code": result.returncode
            })

            stop_only()

        else:
            save(d / "patch_status.json", {
                "skipped": "Container stopped; archive retained"
            })

        # Archive the repository only, not the complete container
        # or the separate Codex authentication directory.
        archive = d / "repository.tar.gz"

        with gzip.open(archive, "wb", compresslevel=1) as fp:

            p = subprocess.Popen(
                [
                    "docker", "cp",
                    f"{env.name}:{env.repo_path}/.",
                    "-"
                ],
                stdout=subprocess.PIPE
            )

            shutil.copyfileobj(p.stdout, fp)
            p.stdout.close()

            require(
                p.wait() == 0,
                "Repository archive failed"
            )

        summary = {
            "task": tid,
            "condition": condition,
            "replicate": rep,
            "skill_mode": row["skill_mode"] if condition == "rgkp" else None,
            "requested_model": MODEL,
            "actual_model": metrics.get("actual_model"),
            "model_identity_verified": metrics.get(
                "model_identity_verified", False
            ),
            "execution_completed": metrics.get(
                "execution_completed", False
            ),
            "timed_out": metrics.get("timed_out"),
            "agent_time_sec": metrics.get("wall_time_sec"),
            "total_time_sec": round(
                time.monotonic() - started_at, 2
            ),
            "input_tokens": metrics.get("input_tokens"),
            "cached_input_tokens": metrics.get("cache_read_tokens"),
            "output_tokens": metrics.get("output_tokens"),
            "cost_usd": metrics.get("cost_usd"),
            "archive_bytes": archive.stat().st_size,
            "verifier_executed": False
        }

        save(d / "summary.json", summary)

        files = {p.name: sha(p) for p in d.iterdir() if p.is_file() and p.name != "manifest.json"}
        save(d/"manifest.json", {"execution_completed": summary["execution_completed"],
                               "evaluation_status":"pending","verifier_executed":False,
                               "artifact_sha256":files})
        snapshot_ok = True
        print(json.dumps(summary, indent=2), flush=True)
        if not summary["execution_completed"]:
            if (d/"agent_error.json").is_file():
                raise RuntimeError("Unexpected agent exception; snapshot preserved; review agent_error.json")
            msg = "\n".join((d/n).read_text(errors="replace")[-30000:]
                          for n in ("agent_error.json","stderr.log","trajectory.jsonl") if (d/n).is_file()).lower()
            if any(k in msg for k in ("insufficient_quota","credit balance","authentication failed",
                                      "certificate verify failed","unknown_certificate_verification_error",
                                      "waiting for network","api connection error","unable to connect to api")):
                raise RuntimeError("Systemic API/network failure; snapshot preserved")
        return "completed" if summary["execution_completed"] else "agent_failure_preserved"

    except Exception as e:

        save(d / "execution_error.json", {
            "type": type(e).__name__,
            "message": str(e),
            "container": env.name
        })

        raise

    finally:

        if snapshot_ok:
            original_stop()
        elif env.created:
            print(
                "PRESERVED CONTAINER:", env.name,
                flush=True
            )


def existing_status(d, plan_hash):
    if not d.exists():
        return "new"
    if not (d/"manifest.json").is_file():
        return "incomplete_preserved"
    try:
        manifest=json.loads((d/"manifest.json").read_text())
        cfg=json.loads((d/"execution_config.json").read_text())
        require(cfg["cohort_sha256"]==plan_hash, "Cohort mismatch")
        for name,h in manifest["artifact_sha256"].items():
            require(Path(name).name==name and (d/name).is_file() and sha(d/name)==h, "Artifact mismatch "+name)
        require("repository.tar.gz" in manifest["artifact_sha256"] and "summary.json" in manifest["artifact_sha256"], "Missing snapshot")
        return "completed" if manifest["execution_completed"] else "agent_failure_preserved"
    except Exception as e:
        print("REVIEW:",d,type(e).__name__,str(e),flush=True)
        return "invalid_preserved"


def main():
    parser=argparse.ArgumentParser(description="Frozen Haiku skills on GPT-5.4; standard 48 tasks, PyTorch blocked; no generation or verifier.")
    parser.add_argument("--execute",action="store_true")
    parser.add_argument("--allow-blocked-pytorch",action="store_true",help="Explicitly authorise starting the 48 standard tasks before the embedded task is prepared.")
    parser.add_argument("--workers",type=int,choices=(1,2,3),default=2)
    parser.add_argument("--round",type=int,choices=(1,2,3))
    parser.add_argument("--limit",type=int,default=0,help="Limit new executions, not total records; 0 means all.")
    args=parser.parse_args()
    require(args.limit >= 0, "Invalid limit")
    config,entries,plan=preflight()
    print("PREFLIGHT: 49 tasks, 294 planned; 48 tasks / 288 ready, 1 task / 6 blocked",flush=True)
    print("Modes:",plan["skill_modes"],flush=True)
    print("Verifier: DISABLED; Skill generation: DISABLED; dollar cap: NOT ENFORCED",flush=True)
    if not args.execute:
        return
    require(args.allow_blocked_pytorch,"PyTorch blocked; use --allow-blocked-pytorch to start standard tasks explicitly")
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/".cohort.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        path=OUT/"cohort.json"
        if path.exists():
            require(json.loads(path.read_text())==plan,"Existing cohort changed; do not overwrite")
        else:
            save(path,plan)
        plan_hash=sha(path)
        counts=Counter()
        jobs=[]
        for rep in (range(1,4) if args.round is None else [args.round]):
            for i,e in enumerate(entries):
                for cond in (CONDITIONS if (i+rep)%2 else CONDITIONS[::-1]):
                    d=OUT/cond/e[0]["task_id"]/f"run_{rep:02d}"
                    state=existing_status(d,plan_hash)
                    counts[state]+=1
                    if state=="new":
                        jobs.append((e,cond,rep))
                    elif state!="completed":
                        print("PRESERVED:",state,d,flush=True)
        print("SELECTED PLAN:",dict(counts),flush=True)
        require(not counts["invalid_preserved"],"Invalid previous artifacts; resolve before paid execution")
        if args.limit:
            jobs=jobs[:args.limit]
        progress=Counter()
        def work(item):
            e,cond,rep=item
            print("JOB:",e[0]["task_id"],cond,f"run_{rep:02d}",flush=True)
            return execute(config,e,cond,rep,plan)
        queue=iter(jobs)
        failed=False
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending={}
            def submit():
                item=next(queue,None)
                if item is not None:
                    pending[pool.submit(work,item)]=item
            for _ in range(args.workers):
                submit()
            while pending:
                done,_=wait(pending,return_when=FIRST_COMPLETED)
                for fut in done:
                    e,cond,rep=pending.pop(fut)
                    try:
                        progress[fut.result()]+=1
                    except Exception as error:
                        failed=True
                        progress["system_error_preserved"]+=1
                        print("STOP NEW JOBS:",e[0]["task_id"],cond,rep,str(error),flush=True)
                save(OUT/"progress.json",{"preexisting_selected":dict(counts),"new_results":dict(progress),
                         "blocked_runs":6,"stopped_on_system_error":failed})
                if not failed:
                    for _ in done:
                        submit()
        print("NEW RUN SUMMARY:",dict(progress),flush=True)
        if failed:
            raise SystemExit("Stopped after infrastructure/API error; already-running jobs finished; inspect artifacts")
        print("Selected standard jobs finished. PyTorch remains blocked; this is not a complete 49-task cohort.",flush=True)


if __name__=="__main__":
    main()
