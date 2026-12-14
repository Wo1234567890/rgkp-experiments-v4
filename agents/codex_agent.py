import os
import json
import subprocess
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]


class CodexAgent:

    def __init__(self, model, reasoning_effort="medium"):
        load_dotenv(ROOT / ".env")

        self.model = model
        self.reasoning_effort = reasoning_effort

        if not os.getenv("OPENAI_API_KEY"):
            raise RuntimeError("Missing OPENAI_API_KEY")

    def run(
        self,
        environment,
        prompt,
        output_dir,
        timeout=1800,
        budget=0.5
    ):

        if os.getenv("RGKP_ALLOW_CODEX_PILOT") != "1":
            raise RuntimeError(
                "Codex pilot requires explicit opt-in: "
                "RGKP_ALLOW_CODEX_PILOT=1"
            )

        if environment.task["repo_source"] == "docker_image":
            raise RuntimeError(
                "Embedded repository tasks not supported "
                "in the current Codex pilot"
            )

        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        trajectory_path = output_dir / "trajectory.jsonl"
        stderr_path = output_dir / "stderr.log"

        prefix = [
            "docker", "exec", "-i",
            "-w", environment.repo_path,
            environment.name
        ]

        # Authenticate inside the disposable container.
        login = subprocess.run(
            prefix + [
                "/bin/sh", "-c",
                '''
                set -eu
                export CODEX_HOME="$HOME/.rgkp-codex"
                mkdir -p "$CODEX_HOME"
                chmod 700 "$CODEX_HOME"
                codex login --with-api-key
                '''
            ],
            input=os.environ["OPENAI_API_KEY"].encode(),
            capture_output=True,
            timeout=60
        )

        if login.returncode != 0:
            raise RuntimeError("Codex authentication failed")

        command = prefix + [
            "/bin/sh", "-c",
            '''
            set -eu
            export CODEX_HOME="$HOME/.rgkp-codex"

            exec codex exec \
              --model "$1" \
              -c "model_reasoning_effort=\\"$2\\"" \
              -c 'approval_policy="never"' \
              --ignore-user-config \
              --ephemeral \
              --sandbox danger-full-access \
              --json -
            ''',
            "rgkp-codex",
            self.model,
            self.reasoning_effort
        ]

        start = time.monotonic()
        timed_out = False
        exit_code = None

        with trajectory_path.open("wb") as stdout, \
                stderr_path.open("wb") as stderr:

            try:
                process = subprocess.run(
                    command,
                    input=prompt.encode("utf-8"),
                    stdout=stdout,
                    stderr=stderr,
                    timeout=timeout
                )

                exit_code = process.returncode

            except subprocess.TimeoutExpired:
                timed_out = True
                environment.stop()

        wall_time = time.monotonic() - start

        usage = {}
        tool_calls = set()
        result = {}
        turn_completed = False
        turn_failed = False
        turns = 0
        invalid_lines = 0

        with trajectory_path.open(
            encoding="utf-8",
            errors="replace"
        ) as f:

            for line in f:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    invalid_lines += 1
                    continue

                event_type = event.get("type")

                if event_type == "turn.completed":
                    result = event
                    usage = event.get("usage", {})
                    turn_completed = True
                    turns += 1

                elif event_type == "turn.failed":
                    turn_failed = True
                    result = event

                elif event_type == "item.completed":
                    item = event.get("item", {})

                    if item.get("type") in [
                        "command_execution",
                        "file_change",
                        "mcp_tool_call",
                        "web_search"
                    ]:
                        if item.get("id"):
                            tool_calls.add(item["id"])

        metrics = {
            "requested_model": self.model,
            "actual_model": None,
            "model_identity_verified": False,
            "provider": "openai",
            "agent_harness": "codex",
            "codex_version": "0.172.0",
            "reasoning_effort": self.reasoning_effort,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "wall_time_sec": wall_time,
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_creation_tokens": usage.get(
                "cache_write_input_tokens"
            ),
            "cache_read_tokens": usage.get(
                "cached_input_tokens"
            ),
            "reasoning_tokens": usage.get(
                "reasoning_output_tokens"
            ),
            "raw_usage": usage,
            "cost_usd": None,
            "requested_budget_usd": budget,
            "budget_enforced": False,
            "num_turns": turns,
            "tool_calls": len(tool_calls),
            "invalid_jsonl_lines": invalid_lines,
            "is_error": (
                turn_failed
                or timed_out
                or exit_code != 0
            ),
            "execution_completed": (
                exit_code == 0
                and not timed_out
                and turn_completed
                and not turn_failed
            )
        }

        (output_dir / "metrics.json").write_text(
            json.dumps(metrics, indent=2),
            encoding="utf-8"
        )

        (output_dir / "result.json").write_text(
            json.dumps(result, indent=2),
            encoding="utf-8"
        )

        return metrics
