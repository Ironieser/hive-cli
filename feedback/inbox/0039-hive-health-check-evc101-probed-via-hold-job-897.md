---
id: 39
title: hive health check evc101 probed via hold job 897286 whose card was full (79G/80G
severity: medium
status: done
tags: []
submitter: si384883
hive_version: 0.4.0
task_ids: []
created: 2026-10-25T19:44:13
updated: 2026-10-30T01:23:38
source: cli
triage_note: fixed 2026-10-30: hive health check picks an idle GPU hold job (never a CPU one); a fail through a card in use (task of ours / busy at last poll) is recorded as card_in_use and neither quarantines nor extends. Regression tests in tests/test_hive.py (#39 section). Installed, not yet committed.
---

hive health check evc101 probed via hold job 897286 whose card was full (79G/80G, running a task): cuCtxCreate=2 (OOM) was counted as a failure and extended the quarantine of a healthy node (scheduler probes via 897284/904800 were ok). A busy/OOM card should count as card_in_use, not a failure; and manual check should pick an idle hold job.

## Auto-captured context

- hive_version: 0.4.0
- queue: cancelled:432  done:2579  failed:261  pending:197  running:11
- nodes: updated=2026-10-25T23:43:22  busy:12  cpu:1  idle:2
