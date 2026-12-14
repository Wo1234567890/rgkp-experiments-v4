---
name: rgkp-fallback
description: Task-specific execution guidance.
---

# Execution Guidance

## 1

Run `python scripts/analyze_ci_failures.py --input sample_pytest_output.log --output report.json` and confirm exit code 0. Then verify report.json contains all three keys: `failed_tests`, `error_type`, and `stack_summary`.
