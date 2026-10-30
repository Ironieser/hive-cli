---
id: 34
title: evc27: vm_cap9 task 9484 died with 'CUDA error: unknown error' mid-run (vLLM Eng
severity: medium
status: wontfix
tags: []
submitter: si384883
hive_version: 0.4.0
task_ids: []
created: 2026-09-29T05:30:32
updated: 2026-10-24T08:08:28
source: cli
triage_note: evc27 has been down for maintenance since; a whole-node fault like this is now handled by quarantine + release_broken_hold_jobs (PR #7) and the no-apply ban. Mid-run CUDA errors are not node strikes by design (only CUDA-init signatures are).
---

evc27: vm_cap9 task 9484 died with 'CUDA error: unknown error' mid-run (vLLM EngineDeadError) after ~4 min

## Auto-captured context

- hive_version: 0.4.0
- queue: cancelled:118  done:437  failed:83  pending:18  running:12
- nodes: updated=2026-09-29T09:27:42  busy:11  idle:2
