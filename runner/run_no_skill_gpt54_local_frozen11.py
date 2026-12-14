import os
import json
import uuid
import argparse
import hashlib
import subprocess
from pathlib import Path

os.environ["RGKP_MODEL_CONFIG"] = "models_gpt54_local_frozen11.yaml"

from agents.codex_agent_local_frozen11 import CodexAgent
from docker.environment import DockerEnvironment
import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
os.environ["RGKP_INFRA_REVISION"] = "legacy"

parser = argparse.ArgumentParser()
parser.add_argument("--task", required=True)
parser.add_argument("--run-id", required=True)
parser.add_argument("--budget", type=float, default=0.5)
parser.add_argument("--execute", action="store_true")
args = parser.parse_args()

tasks = json.loads(
    (ROOT / "metadata/batch1.json").read_text()
)

task = next(t for t in tasks if t["task_id"] == args.task)

if task["repo_source"] != "git":
    raise RuntimeError("Special repository requires separate preparation")

images = json.loads(
    (ROOT / "configs/gpt54_images_local_frozen11.json").read_text()
)["images"]

image = images[task["docker_image"]]

actual_image_id = subprocess.check_output(
    ["docker", "image", "inspect", image["image"],
     "--format", "{{.Id}}"],
    text=True
).strip()

assert actual_image_id == image["image_id"]

runtime_task = dict(task)
runtime_task["docker_image"] = image["image"]

config = yaml.safe_load((ROOT / "configs/models_gpt54_local_frozen11.yaml").read_text())["models"]["target_agent"]

prompt = (ROOT / task["task_file"]).read_text()

environment = DockerEnvironment(runtime_task)

print("Task:", task["task_id"])
print("Model:", config["model_id"])
print("Image:", image["image"])
print("Codex:", image["codex_version"])
print("Repository:", environment.snapshot)
print("Verifier: DISABLED")
print("Budget parameter:", args.budget)
print("Budget enforced by Codex: NO")

assert environment.snapshot.is_dir()

if not args.execute:
    print("PREFLIGHT PASSED. No API calls.")
    raise SystemExit(0)

os.environ["RGKP_ALLOW_CODEX_PILOT"] = "1"

run_id = args.run_id
import re
assert re.fullmatch(r"pilot_[a-f0-9]{8}", run_id)

out = (
    ROOT / "trajectories/no_skill/batch1"
    / args.task / run_id
)

out.mkdir(parents=True, exist_ok=False)

def save(name, data):
    (out / name).write_text(json.dumps(data, indent=2))

save("metadata.json", task)
(out / "task.md").write_text(prompt)

agent = CodexAgent(config["model_id"], config["reasoning_effort"])

with environment as env:
    assert env.image_id == image["image_id"]
    before = env.execute(
        "git rev-parse HEAD && git status --porcelain"
    )

    save("initial_repository.json", before)

    assert before["exit_code"] == 0
    assert before["stdout"].splitlines() == [
        task["repo_commit"]
    ]

    isolation = json.loads(subprocess.check_output(
        ["docker", "inspect", env.name], text=True
    ))[0]

    host = isolation["HostConfig"]

    assert not host.get("Privileged")
    assert not isolation.get("Mounts")
    assert host.get("NetworkMode") != "host"
    assert host.get("PidMode") != "host"

    user = env.execute(
        'test "$(id -u)" -ne 0 && '
        'test ! -S /var/run/docker.sock'
    )

    assert user["exit_code"] == 0

    version = env.execute("codex --version")
    assert version["exit_code"] == 0
    assert version["stdout"].strip() == image["codex_version"]

    save("environment.json", {
        "image": image["image"],
        "image_id": env.image_id,
        "base_image_id": image["base_image_id"],
        "platform": env.platform,
        "repo_path": env.repo_path,
        "budget_usd": args.budget,
        "codex_version": version["stdout"].strip(),
        "requested_model": config["model_id"],
        "reasoning_effort": config["reasoning_effort"],
        "verifier_executed": False,
        "task_sha256": hashlib.sha256(
            prompt.encode()
        ).hexdigest()
    })

    print("Run ID:", run_id, flush=True)

    metrics = agent.run(
        environment=env,
        prompt=prompt,
        output_dir=out,
        timeout=task.get("timeout_sec") or 1800,
        budget=args.budget
    )

    metrics["codex_version"] = version["stdout"].strip()
    metrics["verifier_executed"] = False

    save("metrics.json", metrics)

print("Output:", out)
print("Execution completed:", metrics["execution_completed"])
print("Verifier executed: False")

if not metrics["execution_completed"]:
    raise SystemExit(1)
