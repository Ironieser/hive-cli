---
id: 38
title: evc101 keeps being released by healthy probes then killing tasks at CUDA init (c
severity: medium
status: open
tags: []
submitter: si384883
hive_version: 0.4.0
task_ids: []
created: 2026-10-23T00:18:20
source: cli
---

evc101 keeps being released by healthy probes then killing tasks at CUDA init (cudaGetDeviceCount / Error 802): 13829, 13636, 13648, 13716, 13717; and vLLM stalls there (13485, 13487, 13489, 13498). The probe likely tests a different card than the one tasks get.

## Auto-captured context

- hive_version: 0.4.0
- queue: cancelled:341  done:1852  failed:183  pending:86  running:13
- nodes: updated=2026-10-23T04:16:51  busy:13  cpu:1
