import os
from pathlib import Path


def candidate_source():
    mode = os.environ.get("RGKP_V3_MODE", "standalone")
    if mode not in ("standalone", "refinement", "hybrid"):
        raise ValueError("Unknown candidate source mode")
    path = os.environ.get("RGKP_V3_EXTERNAL_SKILL")
    if mode == "standalone":
        if path:
            raise ValueError("Standalone cannot consume external skill")
        return mode, None
    if not path:
        raise ValueError("External skill required")
    content = Path(path).read_text(encoding="utf-8")
    if not content.strip() or len(content) > 100000:
        raise ValueError("External skill empty or exceeds 100000 characters")
    return mode, content


def resolve_candidate(candidate, mode, external):
    from rgkp.references import external_span
    origin = candidate.get("origin")
    if origin == "external" and mode != "standalone" and external:
        candidate["knowledge"] = external_span(external, candidate["source_span"])
        candidate["source_quote"] = candidate["knowledge"]
    elif origin == "generated" and mode != "refinement" and not candidate.get("source_span"):
        if not isinstance(candidate.get("knowledge"), str):
            raise ValueError("Invalid generated knowledge")
        candidate["source_quote"] = ""
    else:
        raise ValueError("Candidate source incompatible with mode")
    return candidate
