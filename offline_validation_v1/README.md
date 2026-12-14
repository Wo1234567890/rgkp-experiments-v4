# RGKP Frozen1.1 independent offline validation — evidence screening V1

## Run on the Mac

Unzip `offline_validation_v1.zip` inside the existing project directory, then:

```sh
cd ~/Desktop/rgkp-experiments-v4
python3 offline_validation_v1/validate_all.py --condition rgkp --workers 2 --execute
```

The optional dry run omits `--execute`. `--tasks TASK ...` selects a pilot; without it the denominator is all 47 task IDs. No agent, original benchmark verifier, LLM judge, image pull, or network calls are used. The 5 incomplete executions and 5 empty patches remain in the cohort. The runner replays collected diff evidence before execution, copies source files into a disposable workspace without `.git`, uses locally pinned image IDs and starts each container without networking, capabilities, host credentials or Docker socket. It never writes to canonical restored repos. Containers have resource limits and an outer timeout; errors are kept as infrastructure/evidence errors rather than silently excluded.

## What this release actually validates

- 47 task-specific profiles based on the supplied task descriptions and metadata, with matched commits and task SHA-256. 47/47 matches; original Batch 1 contains 49 tasks, two absent from this cohort.
- Per-task required artifacts, parsable Python/JSON/YAML/shell/JS where applicable, and documented commands where feasible. The command list is adapted for offline operation, and per-command runtime is capped at 90 s. Missing tool/dependency, timeout, ambiguous runtime failures, missing files (ignored artifacts not collected) are UNVERIFIED. Candidate-authored tests and task commands are supplementary evidence, not independent semantic proof.
- Independent semantic probes for 14 task profiles: CI log fixture, Actions workflow, Grafana, Prometheus, GitOps, Kustomize, Istio, Collector, settings, resilience, SLO, workbook, packaging output, defensive Bash. These are partial checks, not comprehensive validators. Some require dependencies unavailable in the base images. Some checks deliberately use a strict reading of the task, so a FAIL_CANDIDATE is subject to review for equivalent implementation or environmental context.
- Every task has an explicit remaining semantic obligation. This version **never** assigns final PASS, and does not claim all acceptance criteria are functionally covered. A FAIL_CANDIDATE means at least one concrete check reported FAIL, not a final task verdict. Static/functional screening is intended to prioritize subsequent independent tests and review, not to manufacture an overall success rate. Missing ignored files, original environment completeness, candidate-generated tests, and non-adversarial assumption are limitations. Docker containment is defense in depth, not a guarantee against malicious code.
- No GPU performance evaluation, live service integration, or original verifier replacement is claimed. For those tasks, requirements remain UNVERIFIED until a matching offline environment and independent test are available.

## Reports

`offline_validation/validation_results/rgkp/<run-id>/` holds one JSON per task, `task_results.json`, `criterion_results.csv`, `summary.csv`, `summary.json`, and `run_manifest.json` (image IDs and validator hashes). Reports include command output excerpts and exit codes. Send `task_results.json` plus `summary.json` for evidence adjudication. Check logs for secrets before sharing.

## Evaluation protocol

Use identical task profiles, environment, and tests for each condition. For initial/no_skill, provide `--results-dir` with the same evidence schema, restore under `restored_v2/<condition>`, and use matching images/validator hashes. Historical evidence must be verified before comparison. Keep all attempted tasks in denominators; record execution status separately from test verdict. Freeze final criteria before comparative adjudication; this screening was designed after observing earlier RGKP results, so disclose that and use independently reviewed criteria / held-out validation if making confirmatory claims. Do not use screening check counts as paper pass rates. Report final verified success, failure and unverified separately once all required semantic checks are adjudicated.
