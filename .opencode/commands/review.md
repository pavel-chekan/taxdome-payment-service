
---
description: Independently review current code changes
agent: reviewer
---

Perform an independent strict review of the current implementation.

Task context:
$ARGUMENTS

Inspect the available changes and supplied test results.

Return:
- Verdict: APPROVED / CHANGES REQUESTED / BLOCKED
- Findings with severity
- File and line references
- Acceptance criteria assessment
- Residual risks

Do not modify files.
