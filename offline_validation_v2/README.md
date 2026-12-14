# RGKP independent offline validation — supplemental V2

This package extends V1, not replaces it. It reruns only 12 targeted tasks from the existing restored snapshots, in disposable workspace copies using the same Docker isolation controls as V1. It does not regenerate skills, run an agent, call any LLM, pull images, install dependencies, or invoke the benchmark verifier. It does run local test commands and candidate scripts inside Docker.

## Run from repository root

```
python3 -u offline_validation_v2/validate_all.py --condition rgkp --workers 2 --execute
```

Reports go to `offline_validation/validation_results_v2/rgkp/<run-id>/`. Keep V1 intact. Send `task_results.json` and `summary.json` from this V2 directory. V2 summary covers 12 tasks only, not the 47-task cohort. Observations are not passing assertions. Final task pass rate remains null. Existing runner uses pinned image IDs at start of each run; compare them to V1 before combining evidence.

## Targeted checks

- GitHub Actions: triggers, default-branch placeholder ambiguity, matrix, steps, metadata. Placeholder is not automatically a pass or fail for the dual-branch requirement.
- Grafana: explicit histogram type, panel observations, provider and datasource, variables and range.
- Kustomize: build all three overlays separately; inspect replica counts, kinds, HPA, rendered configuration.
- Prometheus: required job names/count, target addresses, relabel declarations. Actual Go tests still require dependencies.
- ShellCheck: required warning-level lint on each new file, strict mode declaration.
- Packaging: delivered test suite and independent version ordering checks; existing library correctness alone cannot establish task completion.
- Coupon calculator: threshold boundaries, category/tier and optimal stacking, empty and missing category. Assumes the observed constructor/calculate API and raw order total for progressive eligibility. Invalid-input policy not fixed by task; review before judging. Alternative APIs need adapters, not automatic failure.
- HTTPX: retry/backoff, timeout, circuit breaker with controlled clock. Public API and five failed requests interpretation are explicit assumptions; review incompatible implementations before comparing conditions.
- GitOps: positive and negative control by removing a required file only inside disposable copy.
- CI analysis: independent two-failure fixture; original missing sample log is not reconstructed.
- Collector: required component membership in each pipeline (not actual collector runtime validation).
- Istio: API version, routing, policy, pod labels and service selector (not live cluster validation).

The other 35 tasks retain V1 evidence. This is targeted, retrospective follow-up, not a frozen comprehensive evaluator. Tests use task requirements and some observed API adapters. Any final comparison must apply equivalent criteria, environment, and interpretation to all conditions. Do not combine check counts across versions as task pass rate. Missing ignored artifacts remain unresolved. Candidate failures and environmental failures remain distinct. No definitive PASS is assigned by this package.

Local Python syntax and CLI checks completed; actual Docker run must occur on the user's machine. No assumption that all project dependencies are available.
