#!/usr/bin/env python3

import argparse
import json
from pathlib import Path
from collections import Counter

parser = argparse.ArgumentParser()
parser.add_argument("--root", default="results")
parser.add_argument(
    "--output",
    default="frozen11_full_impact.json"
)
args = parser.parse_args()

root = Path(args.root).resolve()

if not root.is_dir():
    raise SystemExit(f"Directory not found: {root}")

reports = []
errors = []
skipped = []
overall = Counter()

for p in sorted(root.rglob("decisions.json")):

    try:
        data = json.loads(p.read_text())

        if not isinstance(data, list):
            raise ValueError("Expected decision list")

        if any(not isinstance(d, dict) for d in data):
            raise ValueError("Invalid decision record")

        retained = [
            d for d in data
            if str(d.get("decision", "")).startswith("retain_")
        ]

        drops = []
        before = Counter()
        after = Counter()
        unknown = 0

        for d in retained:
            old = d["decision"]
            before[old] += 1
            a = d.get("audit", {})

            if not isinstance(a, dict):
                a = {}

            fields = (
                "application",
                "decision_match",
                "application_effort"
            )

            if any(a.get(k) is None for k in fields):
                unknown += 1

            # Frozen1.1: the only proposed new rule
            drop = (
                a.get("application") == "applied"
                and a.get("decision_match") in {
                    "exact", "equivalent"
                }
                and a.get("application_effort") == "direct"
            )

            if drop:
                drops.append({
                    "unit_id": d.get("id"),
                    "unit": d.get("unit"),
                    "old_decision": old,
                    "new_decision":
                        "drop_already_applied_directly",
                    "application": a.get("application"),
                    "decision_match": a.get("decision_match"),
                    "application_effort":
                        a.get("application_effort"),
                    "application_reason":
                        a.get("application_reason")
                })
            else:
                after[old] += 1

        task = p.parent.name
        final_manifest = None
        final_skill = None

        # Locate corresponding final result for frozen runs
        if p.parent.parent.name in ("batch1", "batch2"):
            run_dir = p.parent.parent.parent

            if run_dir.name.endswith("_core"):
                final_dir = (
                    run_dir.parent
                    / run_dir.name.removesuffix("_core")
                    / p.parent.parent.name
                    / task
                )

                if (
                    (final_dir / "manifest.json").is_file()
                    and (final_dir / "refined.md").is_file()
                ):
                    final_manifest = str(
                        final_dir / "manifest.json"
                    )
                    final_skill = str(
                        final_dir / "refined.md"
                    )

        record = {
            "task": task,
            "source": str(p),
            "final_manifest": final_manifest,
            "final_skill": final_skill,
            "candidate_decisions": len(data),
            "retained_before": len(retained),
            "proposed_drops": len(drops),
            "retained_after":
                len(retained) - len(drops),
            "missing_audit_fields": unknown,
            "before": dict(before),
            "after": dict(after),
            "removed_units": drops
        }

        reports.append(record)

        overall["decision_files"] += 1
        overall["candidate_decisions"] += len(data)
        overall["retained_before"] += len(retained)
        overall["proposed_drops"] += len(drops)
        overall["missing_audit_fields"] += unknown

        if final_manifest:
            overall["matched_final_results"] += 1

        if drops:
            overall["affected_records"] += 1

            print(
                f"AFFECTED {task}: "
                f"{len(retained)} -> "
                f"{len(retained)-len(drops)}"
            )

            print("  Source:", p)

            for d in drops:
                print(
                    " ",
                    d["unit_id"],
                    d["old_decision"],
                    d["decision_match"]
                )

    except Exception as e:
        errors.append({
            "source": str(p),
            "error": str(e)
        })

overall["retained_after"] = (
    overall["retained_before"]
    - overall["proposed_drops"]
)

overall["errors"] = len(errors)

report = {
    "root": str(root),
    "rule": {
        "application": "applied",
        "decision_match": ["exact", "equivalent"],
        "application_effort": "direct"
    },
    "summary": dict(overall),
    "records": reports,
    "errors": errors,
    "api_calls": 0,
    "original_results_modified": False
}

out = Path(args.output).resolve()

if out.exists():
    raise SystemExit(
        f"Output already exists: {out}. "
        "Use a new output filename."
    )

out.write_text(
    json.dumps(report, indent=2, ensure_ascii=False)
    + "\n"
)

print("\n===== FROZEN1.1 IMPACT SUMMARY =====")
print(json.dumps(dict(overall), indent=2))
print("\nReport:", out)
print("API Calls: 0")
print("Original results modified: False")
