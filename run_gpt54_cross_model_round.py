#!/usr/bin/env python3
"""Independent Batch1 round scheduler; uses the unchanged, audited base runner."""
import argparse
import fcntl
import json
from collections import Counter
from pathlib import Path

import run_gpt54_cross_model_batch1 as base

OUT = base.OUT
STOP = OUT / "STOP_SHARED.json"


def signal_stop(rep, task, condition, error):
    with (OUT / ".stop.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not STOP.exists():
            base.save(STOP, {"round": rep, "task": task, "condition": condition,
                             "error_type": type(error).__name__, "message": str(error)})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--round", required=True, type=int, choices=(1, 2, 3))
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--allow-blocked-pytorch", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    base.require(args.limit >= 0, "Invalid limit")
    rep = args.round
    config, entries, plan = base.preflight()
    print(f"ROUND {rep}: {len(entries)} tasks, {len(entries)*2} ready runs; 2 PyTorch runs blocked", flush=True)
    print("Verifier and skill generation disabled; no enforced dollar cap.", flush=True)
    if not args.execute:
        return
    base.require(args.allow_blocked_pytorch, "Explicitly acknowledge blocked PyTorch task")
    OUT.mkdir(parents=True, exist_ok=True)
    # The base runner takes this lock exclusively. Round schedulers can coexist
    # with each other but cannot coexist with the original multi-worker launch.
    with (OUT / ".cohort.lock").open("a") as global_lock:
        try:
            fcntl.flock(global_lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Original Batch1 runner is active; wait for it to exit.")
        with (OUT / f".round_{rep:02d}.lock").open("a") as round_lock:
            try:
                fcntl.flock(round_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit(f"Round {rep} is already running.")
            with (OUT / ".cohort_init.lock").open("a") as init:
                fcntl.flock(init, fcntl.LOCK_EX)
                p = OUT / "cohort.json"
                if p.exists():
                    base.require(json.loads(p.read_text()) == plan, "Existing cohort changed")
                else:
                    base.save(p, plan)
            plan_hash = base.sha(p)
            provenance = {"round":rep, "base_runner_sha256":plan["runner_sha256"],
                          "cohort_sha256":plan_hash, "scheduler_sha256":base.sha(Path(__file__))}
            prov = OUT / f"scheduler_round_{rep:02d}.json"
            if prov.exists():
                base.require(json.loads(prov.read_text()) == provenance, "Round scheduler changed; inspect first")
            else:
                base.save(prov, provenance)
            counts = Counter()
            jobs = []
            for i, entry in enumerate(entries):
                for cond in (base.CONDITIONS if (i+rep)%2 else base.CONDITIONS[::-1]):
                    d = OUT / cond / entry[0]["task_id"] / f"run_{rep:02d}"
                    state = base.existing_status(d, plan_hash)
                    counts[state] += 1
                    if state == "new":
                        jobs.append((entry, cond))
                    elif state != "completed":
                        print("PRESERVED:", state, d, flush=True)
            print("ROUND PLAN:", dict(counts), flush=True)
            base.require(not counts["invalid_preserved"], "Invalid previous artifacts; resolve before paid execution")
            if args.limit:
                jobs = jobs[:args.limit]
            new = Counter()
            progress = OUT / f"progress_round_{rep:02d}.json"
            for i, (entry, cond) in enumerate(jobs, 1):
                if STOP.exists():
                    print("SHARED STOP exists; no further jobs started:", STOP, flush=True)
                    break
                tid = entry[0]["task_id"]
                print(f"ROUND {rep} [{i}/{len(jobs)}] {tid} {cond}", flush=True)
                try:
                    state = base.execute(config, entry, cond, rep, plan)
                    new[state] += 1
                except Exception as e:
                    new["system_error_preserved"] += 1
                    signal_stop(rep, tid, cond, e)
                    base.save(progress, {"round":rep,"existing":dict(counts),"new":dict(new),"blocked":2,
                                         "shared_stop":True})
                    raise
                base.save(progress, {"round":rep,"existing":dict(counts),"new":dict(new),
                                     "blocked":2,"shared_stop":STOP.exists()})
            print("ROUND SUMMARY:",dict(new), "previous:",dict(counts),flush=True)
            if STOP.exists():
                raise SystemExit("Shared stop active. Other running jobs may finish; investigate before restarting.")
            print("Selected jobs finished; embedded PyTorch still blocked.",flush=True)


if __name__ == "__main__":
    main()
