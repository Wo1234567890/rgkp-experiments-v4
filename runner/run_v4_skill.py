from utils.model_config import model_config_path
from utils import infra1_runtime
from evaluation_private.evaluator import evaluate, ensure_tests_empty
import argparse
import hashlib
import json
import uuid
from pathlib import Path

import yaml

from docker.environment import DockerEnvironment
from agents.factory import create_agent

ROOT = Path(__file__).resolve().parents[1]


def read_json(path):
    return json.loads(path.read_text())


def save_json(path, data):
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument("--batch", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--source-run", required=True)
    parser.add_argument("--budget", type=float, default=0.5)

    parser.add_argument("--skill", required=True)
    parser.add_argument("--condition", choices=["initial","refined"], required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    relative = (
        Path(args.batch)
        / args.task
        / args.source_run
    )

    source_dir = (
        ROOT / "trajectories/no_skill" / relative
    )

    task = read_json(
        source_dir / "metadata.json"
    )

    task_text = (
        source_dir / "task.md"
    ).read_text()

    skill = Path(args.skill).read_text()

    if not skill.strip():
        raise ValueError("Empty skill")

    models = yaml.safe_load(
        (model_config_path()).read_text()
    )

    model = models["models"]["target_agent"]["model_id"]

    source_metrics = read_json(
        source_dir / "metrics.json"
    )

    if infra1_runtime.active():
        source_env=read_json(source_dir / "environment.json")
        expected=infra1_runtime.provenance(task)
        if infra1_runtime.revision()==infra1_runtime.PROFILE and (source_metrics.get("infra_revision")!=infra1_runtime.PROFILE or source_metrics.get("actual_permission_mode")!=infra1_runtime.permission_mode() or not isinstance(source_metrics.get("permission_denials"),list)):
            raise RuntimeError("Source requires matching permission mode and recorded permission denials in this development profile")
        if infra1_runtime.revision()==infra1_runtime.PROFILE and source_metrics["permission_denials"]:
            print("Source permission denials retained for unit-level assessment:",len(source_metrics["permission_denials"]),flush=True)
        if any(source_env.get(k)!=v for k,v in expected.items()) or source_env.get("budget_usd")!=args.budget or source_metrics.get("actual_model")!=model or not source_metrics.get("execution_completed"):
            raise RuntimeError("No Skill source must use matching infra1 revision, verifier, model and budget")
    if source_metrics["requested_model"] != model:
        raise ValueError("Model mismatch with source run")

    run_id = f"pilot_{uuid.uuid4().hex[:8]}"

    output_dir = Path(args.output).resolve()
    if not output_dir.is_relative_to(ROOT / "results/v4"):
        raise ValueError("Invalid v4 output directory")
    if (output_dir / "execution_config.json").exists():
        cfg = read_json(output_dir / "execution_config.json")
        if infra1_runtime.active() and any(cfg.get(k)!=v for k,v in infra1_runtime.provenance(task).items()):
            raise RuntimeError("Existing execution has different infrastructure; use a new tag")
        if (cfg["condition"] != args.condition or cfg["source_no_skill_run"] != args.source_run or cfg["model"] != model or cfg["budget_usd"] != args.budget or cfg["skill_sha256"] != hashlib.sha256(skill.encode()).hexdigest()):
            raise ValueError("Existing execution mismatch")
        if (output_dir / "metrics.json").exists() and (output_dir / "evaluation.json").exists() and read_json(output_dir / "metrics.json")["execution_completed"]:
            print("Reusing completed execution", output_dir); return
        raise RuntimeError("Incomplete execution; preserve it and use a new experiment tag")
    output_dir.mkdir(parents=True, exist_ok=True)

    # Preserve the original task description.
    # Append only the generated residual skill.
    prompt = (
        task_text.rstrip()
        + "\n\n"
        + "Additional skill guidance for this task:\n\n"
        + skill
    )

    (output_dir / "task.md").write_text(task_text)
    (output_dir / "SKILL.md").write_text(skill)
    (output_dir / "prompt.txt").write_text(prompt)

    save_json(output_dir / "metadata.json", task)

    timeout = int(task.get("timeout_sec") or 1800)

    save_json(
        output_dir / "execution_config.json",
        {
            **infra1_runtime.provenance(task),
            "condition": args.condition,
            "instance_id": task["instance_id"],
            "run_id": run_id,
            "source_no_skill_run": args.source_run,
            "model": model,
            "timeout_sec": timeout,
            "budget_usd": args.budget,
            "skill_delivery": "inline_prompt",
            "skill_sha256": hashlib.sha256(
                skill.encode("utf-8")
            ).hexdigest(),
            "skill_characters": len(skill)
        }
    )

    print("Task:", task["instance_id"], flush=True)
    print("Model:", model, flush=True)
    print("Condition:", args.condition, flush=True)
    print("Source run:", args.source_run, flush=True)
    print("New run:", run_id, flush=True)
    print("Skill characters:", len(skill), flush=True)
    print("Starting fresh Docker container...", flush=True)

    try:

        with DockerEnvironment(task) as environment:
            ensure_tests_empty(environment, task)
            if infra1_runtime.active():
                infra1_runtime.assert_agent_ready(environment)
                if source_env.get("image_id") != environment.image_id or source_env.get("platform") != environment.platform or source_env.get("repo_path") != environment.repo_path:
                    raise RuntimeError("No Skill and With Skill container mismatch")

            save_json(
                output_dir / "environment.json",
                {
                    **infra1_runtime.provenance(task),
                    "container": environment.name,
                    "image_id": environment.image_id,
                    "platform": environment.platform,
                    "repository_path": environment.repo_path
                }
            )

            before = environment.execute(
                "git rev-parse HEAD && git status --short"
            )

            save_json(
                output_dir / "initial_repository.json",
                before
            )

            if before["exit_code"] != 0:
                raise RuntimeError("Repository check failed")

            if task["repo_source"] == "git":

                lines = before["stdout"].splitlines()

                if lines != [task["repo_commit"]]:
                    raise RuntimeError(
                        "Initial repository is not clean "
                        "or commit does not match"
                    )

            agent = create_agent(model)

            print("Running agent with skill...", flush=True)

            metrics = agent.run(
                environment,
                prompt,
                output_dir,
                timeout=timeout,
                budget=args.budget
            )

            if not isinstance(metrics, dict):
                raise TypeError(
                    "Unexpected Agent.run return type"
                )

            save_json(
                output_dir / "metrics.json",
                metrics
            )

            status = environment.execute(
                "git status --short"
            )

            (output_dir / "git_status.txt").write_text(
                status["stdout"]
            )

            if not metrics.get("timed_out", False):

                patch = environment.execute(
                    "git add -N -- . && git diff --binary HEAD"
                )

                (output_dir / "changes.patch").write_text(
                    patch["stdout"]
                )

                save_json(
                    output_dir / "patch_status.json",
                    {
                        "exit_code": patch["exit_code"],
                        "stderr": patch["stderr"]
                    }
                )

            evaluate(environment, task, output_dir, metrics)

    except Exception as error:

        save_json(
            output_dir / "execution_error.json",
            {
                "type": type(error).__name__,
                "message": str(error)
            }
        )

        raise

    print("\n===== With Skill Execution Summary =====")

    print(json.dumps(
        metrics,
        indent=2,
        ensure_ascii=False
    ))

    print("\nResults saved to:", output_dir)


if __name__ == "__main__":
    main()
