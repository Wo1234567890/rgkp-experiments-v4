from pathlib import Path
import json

from rgkp import v5_unified_core_frozen11 as g

root = Path("results/baseline_gap_empirical_reviewed_v1")
root.mkdir(parents=True, exist_ok=True)

cohort = g.read(
    Path("results/baseline_gap_empirical_v1/cohort.json")
)

tasks = sorted(
    [t for t in cohort["tasks"] if t["gaps"]],
    key=lambda t: t["task"]
)[:5]

prompt = """
Design a diagnostic question set for ONE observed
coding-agent execution gap.

STEP 1: Validate the gap.
Determine whether it reflects a concrete technical
decision relevant to the actual task.
Do not turn external tool restrictions into knowledge
deficits. Do not introduce new requirements.

STEP 2: Identify the knowledge target.
The target must directly address the exact observed
decision and consequence.
Do not switch to a different technical problem.
Use the original repository evidence to ground the target.

STEP 3: Generate exactly three open-ended questions
testing the same technical decision.

STRICT RULES:
- The question must not reveal the correct technical rule,
  API, configuration, implementation or answer.
- Do not provide candidate solutions or multiple choices.
- Include only neutral prerequisites in the question.
- The separate context field must be an empty string.
- Accept semantically equivalent correct solutions.
- Do not ask about unrelated technical knowledge.
- Each question must be independently answerable.
- If the task already supplies the entire technical
  decision, or no fair grounded question can be generated,
  classify it as unprobeable.

The target and rubric are private examiner information
and will never be shown to the answering model.

Return JSON:
{
  "status": "ready|unprobeable|uncertain",
  "unit": "one concrete technical decision",
  "gap_alignment_reason": "why this addresses the actual gap",
  "questions": [
    {
      "question": "...",
      "context": "",
      "criteria": [{"id": "C1", "text": "..."}]
    }
  ],
  "unprobeable_reason": ""
}

For non-ready status, return questions: [] and explain why.
"""

def validate(x):
    g.require(
        x["status"] in ("ready", "unprobeable", "uncertain"),
        "Invalid status"
    )

    g.string(x["gap_alignment_reason"])

    if x["status"] == "ready":
        g.string(x["unit"], 1500)
        g.require(len(x["questions"]) == 3, "Need three questions")

        for q in x["questions"]:
            g.require(
                q["context"] == "",
                "Context must be empty"
            )

        g.question_validator(x)
    else:
        g.require(x["questions"] == [], "Unexpected questions")
        g.string(x["unprobeable_reason"])

    return x

review = []

for row in tasks:
    task = row["task"]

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

    events = g.read(prior / "trajectory_context.json")["events"]
    event_map = {e["line"]: e for e in events}

    for gap in row["gaps"]:
        print("Preparing:", task, gap["id"], flush=True)

        folder = root / task / gap["id"]

        ids = sorted(set(
            gap["opportunity_lines"] + gap["consequence_lines"]
        ))

        evidence = g.retrieve(
            repo,
            task_text + "\n" + json.dumps(gap),
            prefix=gap["id"]
        )

        try:
            candidate = g.llm(
                folder / "diagnostic_generation",
                "claude-sonnet-4-6",
                prompt,
                {
                    "task": task_text,
                    "observed_gap": gap,
                    "execution_events": [event_map[i] for i in ids],
                    "repository_evidence": evidence
                },
                validate
            )

            review.append({
                "task": task,
                "gap": gap,
                "original_task": task_text,
                "repository_evidence": evidence,
                "candidate": candidate,
                "human_approved": None,
                "review_notes": ""
            })

            print("Status:", candidate["status"], flush=True)

        except Exception as e:
            print("ERROR:", task, gap["id"], repr(e))

out = Path.home() / "Desktop/gap_candidates_review.json"

g.save(out, review)

print("\nPrepared gaps:", len(review))
print("Status:", {
    status: sum(
        r["candidate"]["status"] == status for r in review
    )
    for status in ("ready", "unprobeable", "uncertain")
})
print("New API calls:", g.NEW_CALLS)
print("Saved:", out)
print("Haiku probing calls: 0")
