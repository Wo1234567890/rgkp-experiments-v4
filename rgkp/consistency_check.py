import json
import time
from pathlib import Path
from anthropic import Anthropic
from utils.validated_generation import generate_validated
from rgkp.atomic_scope import flatten_evidence, flatten_targets, scope_fields
from rgkp.references import resolve, line_table, evidence_table, numbered

ROOT = Path(__file__).resolve().parents[1]
CHECKS = ("atomic", "scope_match", "necessary", "task_consistent", "direct_support")


def prepare_units(units, evidence, targets):
    emap, tmap = flatten_evidence(evidence), flatten_targets(targets)
    prepared = []
    for unit in units:
        row = dict(unit)
        if "target_id" in unit:
            target = tmap[unit["target_id"]]
            row.update(scope_fields(target))
            row["target"] = target["knowledge_target"]
            ids = target["evidence_ids"]
        else:
            ids = unit["evidence_ids"]
            row["target"] = None
        row["allowed_evidence"] = [emap[i] for i in ids]
        prepared.append(row)
    return prepared


def validate_decisions(result, prepared, task):
    by_id = {u["source_id"]: u for u in prepared}
    rows = result["decisions"]
    if len(rows) != len(by_id) or {r["source_id"] for r in rows} != set(by_id):
        raise ValueError("Audit IDs mismatch")
    for row in rows:
        if type(row["accept"]) is not bool or not row["reason"].strip():
            raise ValueError("Invalid audit decision")
        if set(row["checks"]) != set(CHECKS) or any(type(v) is not bool for v in row["checks"].values()):
            raise ValueError("Invalid audit checks")
        if not row["accept"]:
            continue
        if not all(row["checks"].values()):
            raise ValueError("Accepted unit fails check")
        unit = by_id[row["source_id"]]
        allowed_task = {i: line_table(task)[i] for i in unit["requirement_line_ids"]}
        if resolve(unit["requirement_line_ids"], line_table(task)) != unit["task_requirement"]:
            raise ValueError("Canonical task reference mismatch")
        support = row["support"]
        if not isinstance(support, list) or not support:
            raise ValueError("Accepted unit without support")
        emap = {e["evidence_id"]: e["content"] for e in unit["allowed_evidence"]}
        for s in support:
            if s["kind"] == "repository":
                if s["evidence_id"] not in emap:
                    raise ValueError("Invalid repository support ID")
                s["quote"] = resolve(s["line_ids"], evidence_table(emap[s["evidence_id"]]))
            elif s["kind"] == "task":
                s["quote"] = resolve(s["line_ids"], allowed_task)
            else:
                raise ValueError("Unknown support kind")
        if unit["target"] is not None and not any(s["kind"] == "repository" for s in support):
            raise ValueError("Targeted unit needs repository support")
    return result


def audit_units(units, task, evidence, targets, model, output_dir):
    if not units:
        return []
    prepared = prepare_units(units, evidence, targets)
    output_dir.mkdir(parents=True, exist_ok=True)
    prompt = (ROOT / "configs/prompts/consistency_check.txt").read_text()
    payload = {"units": prepared, "task": task, "task_lines": numbered(task)}
    request = {"model": model, "prompt": prompt, "payload": payload}
    path = output_dir / "request.json"
    if path.exists() and json.loads(path.read_text()) != request:
        raise RuntimeError("Audit request mismatch")
    path.write_text(json.dumps(request, ensure_ascii=False, indent=2))
    def generate(feedback):
        start = time.monotonic()
        r = Anthropic(timeout=180, max_retries=0).messages.create(model=model, max_tokens=8192, system=prompt,
            messages=[{"role":"user", "content":json.dumps({**payload,"validation_feedback":feedback},ensure_ascii=False)}])
        if r.model != model:
            raise RuntimeError("Audit model mismatch")
        return "".join(b.text for b in r.content if b.type=="text"), {"model":r.model,"stop_reason":r.stop_reason,"usage":r.usage.model_dump(),"wall_time_sec":time.monotonic()-start}
    final = output_dir / "decisions.json"
    if final.exists():
        result = validate_decisions(json.loads(final.read_text()), prepared, task)
    else:
        try:
            result = generate_validated(generate, lambda r: validate_decisions(r, prepared, task), output_dir, max_attempts=3)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            result = {"decisions":[{"source_id":u["source_id"],"accept":False,"reason":f"Audit unresolved: {exc}","checks":dict.fromkeys(CHECKS,False),"support":[]} for u in prepared]}
        final.write_text(json.dumps(result,ensure_ascii=False,indent=2))
    accepted = {r["source_id"] for r in result["decisions"] if r["accept"]}
    return [u for u in units if u["source_id"] in accepted]
