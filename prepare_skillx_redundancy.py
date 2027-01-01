#!/usr/bin/env python3
"""Offline, deletion-only preparation of matched SkillX controls.

Input: reviewed bundle plus local original skills / E2 protocol.
Default: dry run with cl100k_base proxy tokenizer. --write creates NEW files.
--regex-preview is a non-token-based diagnostic and cannot write.
No agent/model calls and no access to task execution outcomes.
"""
import argparse
import collections
import hashlib
import json
import random
import re
from pathlib import Path

SEED = 42
MAX_TRIALS = 50000
ITEM = re.compile(r"^(?:\d+[.)]|[-*+])[ \t]+\S")
FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
NOTES = re.compile(r"^Notes:?[ \t]*$", re.I)
UNDERLINE = re.compile(r"^-{3,}[ \t]*$")

def sha_bytes(x):
    return hashlib.sha256(x).hexdigest()

def sha_text(x):
    return sha_bytes(x.encode("utf-8"))

def candidate(u):
    return (u.get("application", {}).get("application") == "applied"
            and u.get("unit_probe", {}).get("status") == "demonstrated"
            and u.get("unit_probe", {}).get("B") == 1
            and u.get("conflict", {}).get("status") == "clear")

def occurrences(s, q):
    return [(m.start(), m.end()) for m in re.finditer(re.escape(q), s)] if q else []

def overlap(a, b, c, d):
    return a < d and c < b

def note_items(s):
    lines = s.splitlines(keepends=True)
    starts = [0]
    for l in lines:
        starts.append(starts[-1]+len(l))
    outside = []
    fence = None
    for line in lines:
        m = FENCE.match(line)
        outside.append(fence is None and m is None)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence) and not line[m.end():].strip():
                fence = None
    assert fence is None, "Unclosed Markdown fence in input"
    groups, eligible = {}, {}
    for i, line in enumerate(lines):
        if not outside[i] or not NOTES.fullmatch(line.rstrip("\r\n")):
            continue
        j = i + 1
        if j < len(lines) and UNDERLINE.fullmatch(lines[j].rstrip("\r\n")):
            j += 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        group = []
        while j < len(lines) and outside[j] and ITEM.match(lines[j]):
            group.append(j)
            j += 1
        if not group:
            continue
        groups[i] = group
        for k in group:
            # Do not cut the leading line of a wrapped or nested entry.
            if k+1 < len(lines) and lines[k+1].strip() and k+1 not in group:
                if not re.match(r"^(?:#{1,6}\s|[`~]{3,})", lines[k+1]):
                    continue
            # A continuation after a blank line can also be a child item.
            n = k + 1
            while n < len(lines) and not lines[n].strip():
                n += 1
            if n < len(lines) and lines[n][:1] in {" ", "\t"} and not FENCE.match(lines[n]):
                continue
            eligible[k] = i
    return lines, starts, groups, eligible

def render(lines, deleted):
    return "".join(line for i,line in enumerate(lines) if i not in deleted)

def preserves_groups(groups, deleted):
    return all(not set(g).issubset(deleted) for g in groups.values())

def fence_blocks(s):
    blocks=[]
    start=None
    fence=None
    offset=0
    for line in s.splitlines(keepends=True):
        m=FENCE.match(line)
        if m:
            marker=m.group(1)
            if fence is None:
                start=offset
                fence=marker
            elif marker[0]==fence[0] and len(marker)>=len(fence) and not line[m.end():].strip():
                blocks.append(s[start:offset+len(line)])
                fence=None
                start=None
        offset+=len(line)
    assert fence is None
    return blocks

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--bundle",type=Path,default=Path.home()/"Downloads/skillx_redundancy_review.json")
    ap.add_argument("--project",type=Path,default=Path.cwd())
    ap.add_argument("--out",type=Path,default=Path("results/v4/skillx_redundancy_notes_v1"))
    ap.add_argument("--write",action="store_true")
    ap.add_argument("--regex-preview",action="store_true",help="Diagnostic ONLY; not actual token counting")
    ap.add_argument("--bundle-only",action="store_true",help="Diagnostic ONLY; skip local source checks")
    args=ap.parse_args()
    if args.write and (args.regex_preview or args.bundle_only):
        ap.error("--write requires real proxy tokenizer and local source verification")
    if args.regex_preview:
        count=lambda s:len(re.findall(r"\w+|[^\w\s]",s))
        tokenizer="regex diagnostic (NOT LLM tokens)"
        tokenizer_version=None
    else:
        try:
            import tiktoken
            from importlib.metadata import version
            enc=tiktoken.get_encoding("cl100k_base")
        except Exception as e:
            raise SystemExit(f"Tokenizer unavailable: {e}. Install tiktoken in .venv and retry.")
        count=lambda s:len(enc.encode_ordinary(s))
        tokenizer="cl100k_base (proxy, not Claude tokenizer)"
        tokenizer_version=version("tiktoken")
    root=args.project.resolve()
    out=(root/args.out).resolve()
    if args.write and out.exists():
        raise SystemExit(f"Output already exists: {out}. Use a new --out; never overwrite.")
    raw=args.bundle.read_bytes()
    bundle=json.loads(raw)
    assert len(bundle)==12 and sum(len(v["candidates"]) for v in bundle.values())==53
    if not args.bundle_only:
        protocol=json.loads((root/"results/e2_skillx_linked/protocol.json").read_text())
        skills=Path.home()/"Desktop/skill-generation/experiment2/skillx/generated_skills"
    results=[]
    manifest={"protocol":"notes-only deletion, matched random other Notes items",
              "input_sha256":sha_bytes(raw),"seed":SEED,"tokenizer":tokenizer,
              "tokenizer_version":tokenizer_version,"max_trials":MAX_TRIALS,
              "tolerance":"max(2, round(0.05 * targeted_removed_tokens))",
              "random_rule":"first length-matched sample of same item count; excludes all demonstrated+applied clear quote locations",
              "selection":"pre-outcome; keep one item per Notes group; no code edits",
              "tasks":{}}
    print(f"{'Task':35} {'Target':>6} {'Pool':>5} {'Base':>7} {'RedDel':>7} {'RndDel':>7} Status")
    for task,v in sorted(bundle.items()):
        s=v["skill_text"]
        assert sha_text(s)==v["skill_sha256"],task
        units=v["all_units"]
        if not args.bundle_only:
            p=skills/task/"final_skill/SKILL.md"
            assert sha_bytes(p.read_bytes())==v["skill_sha256"]==protocol["sources"][task]["skill_sha"],task
            assert json.loads((root/"results/e2_skillx_linked"/task/"knowledge_units.json").read_text())==units,task
        ud={u["id"]:u for u in units}
        lines, starts, groups, eligible=note_items(s)
        spans={u["id"]:occurrences(s,u.get("source_quote")) for u in units}
        target={}
        excluded=[]
        for r in v["candidates"]:
            u=ud[r["id"]]
            assert candidate(u) and r["source_quote"]==u["source_quote"] and spans[u["id"]]==[(r["start"],r["end"])]
            i=s[:r["start"]].count("\n")
            if i not in eligible:
                excluded.append({"id":r["id"],"reason":"not independent top-level Notes item"})
                continue
            a,b=starts[i:i+2]
            line=lines[i].rstrip("\r\n")
            m=re.match(r"^(?:\d+[.)]|[-*+])[ \t]+",line)
            assert m and s[a+m.end():a+len(line)]==r["source_quote"],(task,r["id"])
            if any(overlap(a,b,c,d) for x in units if not candidate(x) for c,d in spans[x["id"]]):
                excluded.append({"id":r["id"],"reason":"expanded whole line intersects noncandidate"})
                continue
            assert i not in target
            target[i]=r
        target_set=set(target)
        assert preserves_groups(groups,target_set),task
        # Random control cannot touch any operational redundancy quote, even
        # ones that were excluded from targeted deletion (e.g. ambiguous).
        protected=[span for u in units if candidate(u) for span in spans[u["id"]]]
        pool=[i for i in eligible if i not in target_set
              and not any(overlap(starts[i],starts[i+1],a,b) for a,b in protected)]
        base=count(s)
        td=render(lines,target_set)
        cut=base-count(td)
        entry={"status":"no_target" if not target else "pending",
               "source_sha256":v["skill_sha256"],"original_tokens":base,
               "excluded_from_53":excluded,"eligible_target_count":len(target),
               "random_pool_size":len(pool),
               "targeted_items":[{"id":r["id"],"line":i+1,"start":starts[i],"end":starts[i+1],
                                  "deleted_text":lines[i],"basis":r["basis"]} for i,r in sorted(target.items())]}
        manifest["tasks"][task]=entry
        if not target or len(pool)<len(target):
            if target:entry["status"]="insufficient_random_pool"
            print(f"{task:35} {len(target):6} {len(pool):5} {base:7} {cut:7} {'-':>7} {entry['status']}")
            continue
        tolerance=max(2,round(.05*cut))
        rng=random.Random(f"{SEED}:{task}")
        costs={i:count(lines[i]) for i in pool}
        chosen=None
        for trial in range(1,MAX_TRIALS+1):
            draw=set(rng.sample(pool,len(target)))
            if not preserves_groups(groups,draw):
                continue
            if abs(sum(costs[i] for i in draw)-cut)>tolerance+2*len(draw):
                continue
            rd=render(lines,draw)
            rcut=base-count(rd)
            if abs(rcut-cut)<=tolerance:
                chosen=(draw,rd,rcut,trial)
                break
        if chosen is None:
            entry["status"]="no_length_match"
            print(f"{task:35} {len(target):6} {len(pool):5} {base:7} {cut:7} {'-':>7} no_length_match")
            continue
        draw,rd,rcut,trial=chosen
        assert draw.isdisjoint(target_set)
        assert fence_blocks(s)==fence_blocks(td)==fence_blocks(rd),(task,"code fence modified")
        assert len(td)<len(s) and len(rd)<len(s) and cut>0 and rcut>0
        entry.update(status="ready",targeted_removed_tokens=cut,random_removed_tokens=rcut,
                     tolerance_tokens=tolerance,random_trial=trial,
                     targeted_sha256=sha_text(td),random_sha256=sha_text(rd),
                     random_items=[{"line":i+1,"start":starts[i],"end":starts[i+1],"deleted_text":lines[i]} for i in sorted(draw)])
        results.append((task,s,td,rd,entry))
        print(f"{task:35} {len(target):6} {len(pool):5} {base:7} {cut:7} {rcut:7} READY")
    manifest["ready_tasks"]=[r[0] for r in results]
    manifest["planned_per_condition"]=3*len(results)
    manifest["count_targeted_items"]=sum(r[4]["eligible_target_count"] for r in results)
    manifest["targeted_removed_tokens"]=sum(r[4]["targeted_removed_tokens"] for r in results)
    manifest["random_removed_tokens"]=sum(r[4]["random_removed_tokens"] for r in results)
    manifest["targeted_basis_counts"]=dict(collections.Counter(u["basis"] for r in results for u in r[4]["targeted_items"]))
    print("\n===== SUMMARY =====")
    for key in ("tokenizer","ready_tasks","planned_per_condition","count_targeted_items","targeted_removed_tokens","random_removed_tokens","targeted_basis_counts"):
        print(key,":",manifest[key])
    if args.write:
        out.mkdir(parents=True,exist_ok=False)
        import difflib
        for task,s,td,rd,entry in results:
            for arm,skill in (("skillx",s),("skillx_minus_redundancy",td),("skillx_minus_random",rd)):
                p=out/"skills"/arm/task/"SKILL.md"
                p.parent.mkdir(parents=True,exist_ok=True)
                p.write_bytes(skill.encode("utf-8"))
                expected={"skillx":entry["source_sha256"],"skillx_minus_redundancy":entry["targeted_sha256"],"skillx_minus_random":entry["random_sha256"]}[arm]
                assert sha_bytes(p.read_bytes())==expected
                if arm!="skillx":
                    diff=out/"diffs"/arm/(task+".diff")
                    diff.parent.mkdir(parents=True,exist_ok=True)
                    diff.write_text("".join(difflib.unified_diff(s.splitlines(keepends=True),skill.splitlines(keepends=True),fromfile="original",tofile=arm)))
        (out/"manifest.json").write_text(json.dumps(manifest,indent=2,ensure_ascii=False)+"\n")
        print("Saved:",out)
    else:
        print("DRY RUN; no files written.")
    print("API calls: 0. Original files unchanged.")

if __name__=="__main__":
    main()
