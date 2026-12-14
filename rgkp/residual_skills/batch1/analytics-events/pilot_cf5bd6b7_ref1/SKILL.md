---
name: rgkp-fallback
description: Task-specific execution guidance.
---

# Execution Guidance

## 1

Export the `AnalyticsEvent` interface with fields `event_name: string`, `payload: Record<string, unknown>`, and `timestamp: number`. Define a named TypeScript type for each event's payload (e.g. `DashboardViewedPayload`, `QuestionSavedPayload`, `FilterAppliedPayload`) using `snake_case` field names exactly as specified.
