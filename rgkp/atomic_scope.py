"""Structural validation; semantic entailment still requires judgement."""

def norm(text):
    if not isinstance(text, str):
        raise ValueError("Expected text")
    return " ".join(text.split())


def quote_in(quote, text):
    return bool(norm(quote)) and norm(quote) in norm(text)


def flatten_evidence(data):
    if isinstance(data, dict):
        data = data["gap_evidence"]
    result = {}
    for row in data:
        for e in row.get("evidence", [row]):
            eid = e["evidence_id"]
            if eid in result and result[eid] != e:
                raise ValueError("Conflicting evidence ID")
            result[eid] = e
    return result


def flatten_targets(data):
    if isinstance(data, dict):
        data = [t for g in data["gap_results"] for t in g["knowledge_targets"]]
    return {t["target_id"]: t for t in data}


def validate_target_scope(target, task, evidence):
    from rgkp.references import resolve, line_table, evidence_table
    for field in ("subject", "decision_scope"):
        if not norm(target[field]):
            raise ValueError(f"Empty {field}")
    if len(target["subject"].split()) > 12 or len(target["decision_scope"].split()) > 25:
        raise ValueError("Scope too broad or long")
    target["task_requirement"] = resolve(target["requirement_line_ids"], line_table(task))
    ids = target["evidence_ids"]
    if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids):
        raise ValueError("Invalid target evidence IDs")
    refs = target["evidence_refs"]
    if not isinstance(refs, list) or len(refs) != len(ids) or {r["evidence_id"] for r in refs} != set(ids):
        raise ValueError("Evidence reference coverage mismatch")
    target["evidence_quotes"] = [{"evidence_id": r["evidence_id"], "quote": resolve(r["line_ids"], evidence_table(evidence[r["evidence_id"]]["content"]))} for r in refs]


def scope_fields(target):
    return {k: target[k] for k in ("subject", "decision_scope", "task_requirement", "requirement_line_ids")}


def check_scope_echo(item, target):
    # Target ID was already checked by the caller. Canonical labels are metadata,
    # not a semantic test; never require the model to reproduce them.
    item.update({k: target[k] for k in ("subject", "decision_scope")})
