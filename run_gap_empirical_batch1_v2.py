import argparse
import json
from pathlib import Path
from collections import Counter

from rgkp import v5_unified_core_frozen11 as g

g.QUESTION_PROMPT += """
Use open-ended diagnostic questions only.
Never reveal the target API, correct syntax,
configuration value, semantic rule or solution
in the question or its context.
Provide neutral non-target prerequisites only.
Do not supply candidate answers.
If a fair non-leaking question cannot be generated,
return an unprobeable question set.
"""

g.EXPOSURE_REVIEW_PROMPT += """
Reject any question if its visible input reveals
a mandatory target criterion or the technical rule
being tested. Check every criterion independently.
Reject questions that supply candidate solutions.
"""

g.GRADE_POLICY += """
When code or configuration is requested,
material syntax errors and invalid API usage
must not be marked correct based on intent alone.
Accept valid semantic equivalents.
Use null if correctness cannot be established.
"""


parser = argparse.ArgumentParser()
parser.add_argument("--all", action="store_true")
args = parser.parse_args()

root = Path("results/baseline_gap_empirical_v2")
cohort = g.read(root / "cohort.json")

models = g.load_model_config()["models"]
target = models["target_agent"]
aux = models["auxiliary_model"]["model_id"]

assert target["model_id"] == "claude-haiku-4-5-20251001"
assert aux == "claude-sonnet-4-6"

tasks = sorted(cohort["tasks"], key=lambda x: x["task"])

if not args.all:
    tasks = [t for t in tasks if t["gaps"]][:5]

print("Target:", target["model_id"])
print("Auxiliary:", aux)
print("Tasks:", len(tasks))
print("Gaps:", sum(len(t["gaps"]) for t in tasks))

for row in tasks:
    print(row["task"], len(row["gaps"]))

TARGET_PROMPT = """
Identify the technical knowledge needed to address the
observed execution gap.

Use the original task, original repository evidence,
and cited execution events.

Identify one coherent, gap-specific technical decision.
Do not introduce unrelated requirements or make
optional implementation choices mandatory.
Accept semantically equivalent correct solutions.
Do not use hidden verifiers or baseline skills.

If the gap cannot be mapped to a fair diagnostic target,
return status uncertain.

Return:
{
  "status": "ready|uncertain",
  "unit": "...",
  "reason": "..."
}
"""

def validate_target(x):
    assert x["status"] in ("ready", "uncertain")
    g.string(x["reason"])
    if x["status"] == "ready":
        g.string(x["unit"], 1500)
    return x

for row in tasks:
    task = row["task"]

    if not row["gaps"]:
        continue

    print("\n===== TASK:", task, "=====", flush=True)

    try:
        prior = Path(row["inventory_path"]).parent
        spec = g.read(prior / "spec.json")

        source = (
            Path("trajectories/no_skill/batch1")
            / task / row["source_run"]
        )

        metadata = g.read(source / "metadata.json")
        task_text = (source / "task.md").read_text()

        assert g.sha(task_text) == spec["task_sha"]
        assert g.sha(
            (source / "trajectory.jsonl").read_text()
        ) == spec["trajectory_sha"]

        repo = g.get_repository(metadata)

        assert g.git(repo, "rev-parse", "HEAD").strip() == spec["commit"]
        assert not g.git(repo, "status", "--porcelain").strip()

        trajectory = g.read(prior / "trajectory_context.json")
        event_map = {
            e["line"]: e for e in trajectory["events"]
        }

        for gap in row["gaps"]:
            folder = root / "analysis" / task / gap["id"]
            folder.mkdir(parents=True, exist_ok=True)

            result_path = folder / "complete.json"

            if result_path.exists():
                print("Already completed:", gap["id"])
                continue

            print("Processing:", gap["id"], gap["kind"], flush=True)

            try:
                ids = sorted(set(
                    gap["opportunity_lines"]
                    + gap["consequence_lines"]
                ))

                events = [event_map[i] for i in ids]

                evidence = g.retrieve(
                    repo,
                    task_text + "\n" + json.dumps(gap),
                    prefix=gap["id"]
                )

                g.save(folder / "evidence.json", evidence)
                g.save(folder / "gap.json", gap)

                knowledge = g.llm(
                    folder / "target_generation",
                    aux,
                    TARGET_PROMPT,
                    {
                        "task": task_text,
                        "gap": gap,
                        "repository_evidence": evidence,
                        "execution_events": events
                    },
                    validate_target
                )

                result = {
                    "task": task,
                    "gap_id": gap["id"],
                    "kind": gap["kind"],
                    "coverage": row["coverage"],
                    "knowledge": knowledge,
                    "grades": [],
                    "state": None
                }

                if knowledge["status"] != "ready":
                    result["status"] = "unprobeable"
                    g.save(result_path, result)
                    continue

                unit = knowledge["unit"]

                qs = g.prepare_questions(
                    folder,
                    aux,
                    unit,
                    evidence,
                    task_text,
                    {
                        "support_basis": [],
                        "task_evidence_ids": gap["task_evidence_ids"]
                    }
                )

                if qs is None:
                    result["status"] = "question_set_rejected"
                    g.save(result_path, result)
                    continue

                records = [
                    g.probe(
                        folder / f"baseline_{i}",
                        target,
                        q["question"],
                        task_context=task_text,
                        context=q["context"]
                    )
                    for i, q in enumerate(qs, 1)
                ]

                grades = g.grade_group(
                    folder / "baseline_grades",
                    aux,
                    qs,
                    records
                )

                state = g.state(grades)

                result["grades"] = grades
                result["state"] = state
                result["status"] = (
                    "demonstrated" if state == 1 else
                    "not_demonstrated" if state == 0 else
                    "inconclusive"
                )

                g.save(result_path, result)
                print("Result:", grades, result["status"], flush=True)

            except Exception as e:
                g.save(folder / "last_error.json", {
                    "error": repr(e)
                })
                print("ERROR:", repr(e), flush=True)

    except Exception as e:
        print("TASK ERROR:", task, repr(e), flush=True)

results = []

for row in tasks:
    for gap in row["gaps"]:
        p = root / "analysis" / row["task"] / gap["id"] / "complete.json"
        if p.exists():
            results.append(g.read(p))

counts = Counter(r["status"] for r in results)
observed = sum(len(t["gaps"]) for t in tasks)
demonstrated = counts["demonstrated"]
classified = demonstrated + counts["not_demonstrated"]

summary = {
    "tasks": len(tasks),
    "observed_gaps": observed,
    "completed_gaps": len(results),
    "pending_gaps": observed - len(results),
    "statuses": dict(counts),
    "classified_gaps": classified,
    "demonstrated_pct_of_classified":
        100 * demonstrated / classified if classified else None,
    "demonstrated_pct_lower_bound":
        100 * demonstrated / observed if observed else None,
    "new_api_calls": g.NEW_CALLS
}

g.save(root / "summary.json", summary)

print("\n===== FINAL SUMMARY =====")
print(json.dumps(summary, indent=2))
