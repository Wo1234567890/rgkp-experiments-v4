#!/usr/bin/env python3

import sys
import json
import hashlib
from pathlib import Path
from collections import Counter

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

# Prevent network calls during offline verification.
import socket

def deny_network(*args, **kwargs):
    raise RuntimeError("Network access forbidden")

socket.socket.connect = deny_network
socket.socket.connect_ex = deny_network
socket.create_connection = deny_network

import rgkp.v5_unified_core as old
import rgkp.v5_unified_core_frozen11 as new

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def text_sha(s):
    return hashlib.sha256(s.encode()).hexdigest()

assert sha(ROOT / "rgkp/v5_unified_core.py") == (
    "a60710d16f64c061825d4cbc9776dcd359"
    "596fc5a67915a106bfd1100bf3a3f5"
)

assert sha(ROOT / "rgkp/v5_unified_core_frozen11.py") == (
    "74e9be5c9fffaa7fccee04bf55eacf8b"
    "349335c168db7937b231b166fb5754b8"
)

root = ROOT / "results/v4"

out = ROOT / "results/frozen11_offline_validation"
assert not out.exists(), "Validation directory already exists"
out.mkdir(parents=True)

stats = Counter()
old_modes = Counter()
new_modes = Counter()
transitions = Counter()
reports = []
affected = []

for group in ("first10", "next10", "third10"):

    tag = (
        "v5_dev_guard12_frozen1_haiku_"
        + group + "_base_v1"
    )

    core_dir = root / (tag + "_core") / "batch1"

    for p in sorted(core_dir.glob("*/decisions.json")):

        tid = p.parent.name
        final = root / tag / "batch1" / tid

        if not (final / "manifest.json").exists():
            continue

        if not (final / "refined.md").exists():
            continue

        manifest = json.loads(
            (final / "manifest.json").read_text()
        )

        original = json.loads(p.read_text())

        replay_old = []
        replay_new = []
        changes = []

        for d in original:

            a = d["audit"]
            b = d.get("B")
            post = d.get("post")

            before = old.decision(a, b, post)
            after = new.decision(a, b, post)

            assert before == d["decision"], (
                f"Frozen1 replay mismatch: "
                f"{tid}/{d['id']}: "
                f"{d['decision']} != {before}"
            )

            replay_old.append({
                **d, "decision": before
            })

            replay_new.append({
                **d, "decision": after
            })

            stats["candidate_decisions"] += 1

            if before.startswith("retain_"):
                stats["retained_before"] += 1

            if after.startswith("retain_"):
                stats["retained_after"] += 1

            if before != after:

                assert after == (
                    "drop_already_applied_directly"
                )

                assert a.get("application") == "applied"

                assert a.get("decision_match") in (
                    "exact", "equivalent"
                )

                assert a.get("application_effort") == (
                    "direct"
                )

                stats["changed_decisions"] += 1

                transitions[f"{before} -> {after}"] += 1

                if before.startswith("retain_"):
                    stats["removed_retained_units"] += 1

                changes.append({
                    "unit_id": d["id"],
                    "before": before,
                    "after": after,
                    "unit": d["unit"]
                })

        old_text, old_ids, old_mode = (
            old.render_refined(replay_old)
        )

        new_text, new_ids, new_mode = (
            new.render_refined(replay_new)
        )

        old_modes[old_mode] += 1
        new_modes[new_mode] += 1

        saved_text = (
            final / "refined.md"
        ).read_text()

        saved_hash = text_sha(saved_text)

        assert manifest["refined_sha"] == saved_hash, (
            f"Saved skill hash mismatch: {tid}"
        )

        same_as_saved = old_text == saved_text

        changed = old_text != new_text

        stats["tasks"] += 1

        if same_as_saved:
            stats["original_render_matches_final"] += 1
        else:
            stats["original_render_differs_from_final"] += 1

        if changed:
            affected.append(tid)
            stats["changed_core_render"] += 1
        else:
            stats["unchanged_core_render"] += 1

        dest = out / group / tid
        dest.mkdir(parents=True)

        (dest / "decisions_frozen11.json").write_text(
            json.dumps(
                replay_new,
                indent=2,
                ensure_ascii=False
            ) + "\n"
        )

        (dest / "refined_frozen11.md").write_text(
            new_text
        )

        record = {
            "group": group,
            "task": tid,
            "old_mode": old_mode,
            "new_mode": new_mode,
            "old_ids": old_ids,
            "new_ids": new_ids,
            "original_render_matches_final":
                same_as_saved,
            "core_render_changed": changed,
            "old_render_sha": text_sha(old_text),
            "new_render_sha": text_sha(new_text),
            "saved_final_sha": saved_hash,
            "changes": changes
        }

        reports.append(record)

        print(
            f"{tid:40s} "
            f"{len(old_ids)} -> {len(new_ids)} | "
            f"{old_mode} -> {new_mode} | "
            f"changed={changed} | "
            f"final_match={same_as_saved}",
            flush=True
        )

summary = {
    "statistics": dict(stats),
    "old_modes": dict(old_modes),
    "new_modes": dict(new_modes),
    "transitions": dict(transitions),
    "affected_tasks": sorted(affected),
    "api_calls": 0,
    "original_results_modified": False
}

(out / "validation_report.json").write_text(
    json.dumps({
        "summary": summary,
        "tasks": reports
    }, indent=2, ensure_ascii=False) + "\n"
)

print("\n===== VALIDATION SUMMARY =====")
print(json.dumps(summary, indent=2))
print("\nReport:", out / "validation_report.json")

assert stats["tasks"] == 29
assert stats["candidate_decisions"] == 204
assert stats["retained_before"] == 27
assert stats["retained_after"] == 18
assert stats["removed_retained_units"] == 9
assert stats["changed_core_render"] == 6
assert stats["unchanged_core_render"] == 23

print("\nCORE REPLAY VALIDATION: PASSED")
