#!/usr/bin/env python3

import os
import json
import gzip
import time
import shutil
import hashlib
import argparse
import subprocess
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

TASKS = [
    "add-admin-api-endpoint",
    "add-malli-schemas"
]

CONDITIONS = ["no_skill", "rgkp"]

SKILLS = (
    ROOT / "results/v4/"
    "v5_dev_guard12_frozen11_haiku_remaining40_base_v1"
    "/batch1"
)

OUT = ROOT / "results/cross_model_gpt54_pilot_v2"


def save(path, obj):
    path.write_text(
        json.dumps(obj, indent=2, ensure_ascii=False)
    )


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def docker(*args):
    return subprocess.check_output(
        ["docker", *args], text=True
    ).strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def preflight():

    config = get_target_config()

    require(
        config["model_id"] == MODEL,
        "Wrong model configuration"
    )

    require(
        os.getenv("OPENAI_API_KEY"),
        "Missing OPENAI_API_KEY"
    )

    tasks = json.loads(
        (ROOT / "metadata/batch1.json").read_text()
    )

    images = json.loads(
        (ROOT / "configs/gpt54_images_local_frozen11.json")
        .read_text()
    )["images"]

    entries = []

    for tid in TASKS:

        task = next(
            t for t in tasks if t["task_id"] == tid
        )

        skill_path = SKILLS / tid / "refined.md"
        manifest_path = SKILLS / tid / "manifest.json"

        require(skill_path.is_file(), f"Missing skill: {tid}")
        require(manifest_path.is_file(), f"Missing manifest: {tid}")

        skill = skill_path.read_text()
        manifest = json.loads(manifest_path.read_text())

        require(skill.strip(), f"Empty skill: {tid}")

        image = images[task["docker_image"]]

        actual = docker(
            "image", "inspect", image["image"],
            "--format", "{{.Id}}"
        )

        require(
            actual == image["image_id"],
            f"Image mismatch: {tid}"
        )

        runtime_task = dict(task)
        runtime_task["docker_image"] = image["image"]

        env = DockerEnvironment(runtime_task)

        require(env.image_id == actual, "Runtime image mismatch")
        require(env.snapshot.is_dir(), "Missing repository")

        require(
            docker(
                "version", "--format",
                "{{.Server.Version}}"
            ),
            "Docker unavailable"
        )

        head = subprocess.check_output(
            ["git", "-C", str(env.snapshot), "rev-parse", "HEAD"],
            text=True
        ).strip()

        status = subprocess.check_output(
            ["git", "-C", str(env.snapshot), "status", "--porcelain"],
            text=True
        ).strip()

        require(head == task["repo_commit"], "Commit mismatch")
        require(not status, "Dirty repository")

        print(
            "READY:", tid,
            "skill bytes:", len(skill.encode()),
            "mode:", manifest.get("mode", "see manifest"),
            flush=True
        )

        entries.append((
            task, runtime_task, image,
            skill, skill_path, manifest_path
        ))

    return config, entries


def execute(config, entry, condition):

    task, runtime_task, image, skill, skill_path, mf = entry
    tid = task["task_id"]

    d = OUT / condition / tid / "run_01"

    if d.exists():
        print("PRESERVED EXISTING:", d, flush=True)
        return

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
            "START:", condition, tid,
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

        snapshot_ok = True

        summary = {
            "task": tid,
            "condition": condition,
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

        print(json.dumps(summary, indent=2), flush=True)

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


def main():

    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()

    config, entries = preflight()

    print("PREFLIGHT PASSED: 2 tasks, 4 runs")
    print("Verifier: DISABLED")
    print("Skill generation: DISABLED")

    if not args.execute:
        return

    for entry in entries:
        for condition in CONDITIONS:
            execute(config, entry, condition)

    print("\n========== FINAL SUMMARY ==========")

    for p in sorted(OUT.glob("*/*/run_01/summary.json")):
        s = json.loads(p.read_text())

        print(
            s["task"],
            s["condition"],
            "agent seconds:", s["agent_time_sec"],
            "input:", s["input_tokens"],
            "cached:", s["cached_input_tokens"],
            "output:", s["output_tokens"],
            "completed:", s["execution_completed"]
        )


if __name__ == "__main__":
    main()

