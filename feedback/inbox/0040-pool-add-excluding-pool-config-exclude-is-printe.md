---
id: 40
title: pool add: 'excluding: <pool_config exclude>' is printed but hold jobs from ~/1_n
severity: medium
status: open
tags: []
submitter: si384883
hive_version: 0.4.0
task_ids: []
created: 2026-10-30T05:09:28
source: cli
---

pool add: 'excluding: <pool_config exclude>' is printed but hold jobs from ~/1_normal_gpu.slurm (which has its own #SBATCH --exclude) landed on evc34/evc38/evc43/evc27 from the pool exclude list (jobs 1086545-1086551, submitted 2026-10-28 with SBATCH_ACCOUNT=ai). Possibly the pool exclude is passed via env (SBATCH_EXCLUDE) and the script directive wins.

## Auto-captured context

- hive_version: 0.4.0
- queue: cancelled:277  done:2777  failed:180  pending:22  running:12
- nodes: updated=2026-10-30T09:07:06  busy:11  cpu:1  idle:1
