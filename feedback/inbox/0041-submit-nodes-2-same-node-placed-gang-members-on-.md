---
id: 41
title: submit --nodes 2 --same-node placed gang members on different nodes (16477 evc27
severity: medium
status: done
tags: []
submitter: si384883
hive_version: 0.4.0
task_ids: []
created: 2026-10-31T11:21:19
updated: 2026-11-02T12:18:37
source: cli
triage_note: --same-node now means one node (place_gang groups); gangs stay in one partition
---

submit --nodes 2 --same-node placed gang members on different nodes (16477 evc27 / 16478 evc43) although several nodes had two idle hold jobs; --nodelist <node> was needed (16481)

## Auto-captured context

- hive_version: 0.4.0
- queue: cancelled:314  done:2887  failed:178  pending:9  running:18
- nodes: updated=2026-10-31T15:17:27  busy:18  cpu:1  idle:6
