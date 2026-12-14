---
name: rgkp-fallback
description: Task-specific execution guidance.
---

# Execution Guidance

## 1

Use `AlertConditions` (defined in `metabase.pulse.models.pulse` as `[:enum "rows" "goal"]`) for `alert_condition`. Use `ms/PositiveInt` for `card_id` and route `:id`. Use `[:+ [:map [:channel_type ms/NonBlankString]]]` to enforce non-empty channels with a `channel_type` string per item. Mark `alert_first_only` with `{:default false}` and `:boolean`.
