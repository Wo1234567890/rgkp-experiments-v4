---
name: rgkp-residual
description: Repository-grounded guidance for the target task.
---

# Residual Skill

Apply this guidance only where relevant to the task. Preserve all explicit task requirements and valid unrelated implementation choices.

## Execution Guidance

### 1

In the POST/PUT body schema inside src/metabase/api/alert.clj, write `[:card_id ms/PositiveInt]` (no {:optional true}) to enforce the required positive-integer constraint, exactly as done for :id route params at src/metabase/notification/api/notification.clj line 235.
