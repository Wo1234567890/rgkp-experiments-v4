from utils.model_config import model_config_path
import argparse
import json
import time
from pathlib import Path

import yaml
from anthropic import Anthropic
from dotenv import load_dotenv

from utils.json_parser import parse_json_object
from rgkp.external_skill import candidate_source, resolve_candidate
from utils.validated_generation import generate_validated

ROOT = Path(__file__).resolve().parents[1]

load_dotenv(ROOT / ".env")


def read_json(path):
    return json.loads(path.read_text())


def save_json(path, data):
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )


def generate_candidates(payload, model, output_dir):

    prompt = (
        ROOT / "configs/prompts/candidate_generation.txt"
    ).read_text()

    request = {
        "model": model,
        "system_prompt": prompt,
        "payload": payload
    }

    input_path = output_dir / "input.json"
    if input_path.exists() and read_json(input_path) != request:
        raise ValueError("Saved candidate request mismatch")
    save_json(input_path, request)

    def generate(feedback):
        start = time.monotonic()
        response = Anthropic(timeout=180, max_retries=0).messages.create(
            model=model, max_tokens=4096, system=prompt,
            messages=[{"role":"user", "content":json.dumps({**payload, "validation_feedback":feedback}, ensure_ascii=False)}])
        if response.model != model:
            raise RuntimeError("Candidate model mismatch")
        return "".join(b.text for b in response.content if b.type == "text"), {
            "model":response.model, "stop_reason":response.stop_reason,
            "wall_time_sec":time.monotonic()-start, "usage":response.usage.model_dump()}

    def validate(result):
        if not isinstance(result["candidates"], list) or len(result["candidates"]) > payload["required_candidate_count"]:
            raise ValueError("Invalid candidate count")
        for c in result["candidates"]:
            if c.get("origin") == "external":
                if not isinstance(c.get("source_span"), dict):
                    raise ValueError("Missing external span")
            elif c.get("origin") != "generated" or not isinstance(c.get("knowledge"), str):
                raise ValueError("Invalid candidate source or text")
        return result

    return generate_validated(generate, validate, output_dir, max_attempts=3)


def validate_candidates(result, target_id, count, mode, external):
    seen, validated = set(), []
    for index, candidate in enumerate(result["candidates"], 1):
        try:
            candidate = resolve_candidate(candidate, mode, external)
        except (ValueError, KeyError, TypeError) as error:
            print("Rejected candidate source:", error, flush=True)
            continue
        knowledge = candidate["knowledge"].strip()
        normalized = " ".join(knowledge.casefold().split())
        if (not knowledge or len(knowledge)>500 or len(knowledge.split())>60
                or normalized in seen):
            continue
        seen.add(normalized)
        validated.append({"candidate_id":f"{target_id}_C{index}", "target_id":target_id,
                          "knowledge":knowledge, "origin":candidate["origin"],
                          "source_quote":candidate.get("source_quote", ""), "source_span":candidate.get("source_span")})
    return validated


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument("--batch", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--run", required=True)

    args = parser.parse_args()

    relative = (
        Path(args.batch) / args.task / args.run
    )

    run_dir = (
        ROOT / "trajectories/no_skill" / relative
    )

    targets = read_json(
        ROOT / "rgkp/targets" / relative / "targets.json"
    )

    gaps = read_json(
        ROOT / "rgkp/gaps" / relative / "gaps.json"
    )

    evidence = read_json(
        ROOT / "rgkp/evidence" / relative / "evidence.json"
    )

    routing = read_json(
        ROOT / "rgkp/candidates" / relative
        / "routing/routing.json"
    )

    config = yaml.safe_load(
        (ROOT / "configs/experiment.yaml").read_text()
    )

    models = yaml.safe_load(
        (model_config_path()).read_text()
    )

    model = models["models"][
        "candidate_generator"
    ]["model_id"]

    count = config[
        "candidate_generation"
    ]["candidates_per_target"]

    target_map = {
        target["target_id"]: target
        for gap in targets["gap_results"]
        for target in gap["knowledge_targets"]
    }

    gap_map = {
        gap["gap_id"]: gap
        for gap in gaps["execution_gaps"]
    }

    evidence_map = {
        item["evidence_id"]: item
        for gap in evidence["gap_evidence"]
        for item in gap["evidence"]
    }

    eligible = [
        item for item in routing["routing_results"]
        if item["route"] == "candidate_generation"
    ]

    output_dir = (
        ROOT / "rgkp/candidates"
        / relative / "generation"
    )

    output_dir.mkdir(parents=True, exist_ok=True)

    print("Model:", model, flush=True)
    print("Eligible targets:", len(eligible), flush=True)
    print("Candidates per target:", count, flush=True)

    from rgkp.atomic_scope import scope_fields
    results = []
    mode, external = candidate_source()

    for item in eligible:

        target_id = item["target_id"]
        target = target_map[target_id]
        gap = gap_map[item["gap_id"]]

        # Explicit input allowlist.
        payload = {
            "task_context": (
                run_dir / "task.md"
            ).read_text(),

            "execution_gap": {
                "local_state": gap["local_state"],
                "agent_action": gap["agent_action"],
                "observed_problem": gap["observed_problem"]
            },

            "target_descriptor": target[
                "target_descriptor"
            ],

            "relevant_repository_evidence": [
                {
                    "evidence_id": eid,
                    "file_path": evidence_map[eid]["file_path"],
                    "content": evidence_map[eid]["content"]
                }
                for eid in target["evidence_ids"]
            ],

            **scope_fields(target),
            "required_candidate_count": count,
            "candidate_source_mode": mode
        }

        if external is not None:
            from rgkp.references import external_lines
            payload["external_skill_lines"] = external_lines(external)

        target_dir = output_dir / target_id
        target_dir.mkdir(exist_ok=True)

        print(
            f"\nGenerating candidates for {target_id}...",
            flush=True
        )

        raw_result = generate_candidates(
            payload, model, target_dir
        )

        candidates = validate_candidates(
            raw_result, target_id, count, mode, external
        )

        from rgkp.consistency_check import audit_units
        audit_input = [{"source_id":c["candidate_id"], "content":c["knowledge"], "target_id":target_id} for c in candidates]
        accepted = audit_units(audit_input, payload["task_context"], payload["relevant_repository_evidence"],
                               [target],
                               model, target_dir / "consistency")
        keep = {u["source_id"] for u in accepted}
        candidates = [c for c in candidates if c["candidate_id"] in keep]
        save_json(
            target_dir / "candidates.json",
            {"candidates": candidates}
        )

        results.extend(candidates)

        for candidate in candidates:
            print(
                candidate["candidate_id"],
                candidate["knowledge"]
            )

    save_json(
        output_dir / "candidates.json",
        {
            "model": model,
            "candidates_per_target": count,
            "eligible_targets": len(eligible),
            "mode": mode,
            "candidates": results
        }
    )

    print("\n===== Candidate Generation Summary =====")
    print("Eligible targets:", len(eligible))
    print("Generated candidates:", len(results))

    if not eligible:
        print("No eligible targets. No API call.")

    print("Results saved to:", output_dir)


if __name__ == "__main__":
    main()
