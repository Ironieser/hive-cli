---
id: 42
title: queue.json corrupted by concurrent writers on two nodes (flock is node-local on Lustre)
severity: critical
status: done
tags: [scheduler, queue, lock]
submitter: si384883
hive_version: 0.4.0
task_ids: [16786, 16851]
created: 2026-11-02T10:13:59
updated: 2026-11-02T11:12:03
source: cli
triage_note: fixed in 80f0ec8 (hive_lock.SharedLock); installed 2026-11-02 11:05
---

queue.json corrupted by two writers on different nodes; read as an empty queue for 8 h.

2026-11-02 00:47:21 EST: the scheduler (evc21) saved the queue after cancelling 16786 while
`hive submit` (16851, owner longvideo-eval) on another node saved it too. Both held
"queue.lock" — but /lustre is mounted `localflock`, so flock is node-local — and both
wrote `queue.json.tmp`. The file renamed into place was the scheduler's full queue followed
by the tail of the CLI's (JSONDecodeError "Extra data"); the scheduler's own os.replace
failed with ENOENT.

load_queue() in hive-sched and hive-queue returned an EMPTY queue on JSONDecodeError, so
`hive list` said "No tasks found", 8 finished tasks (16843-16850) went unreaped, and the
next submit would have saved an empty queue over 3,656 tasks and handed out ids from 1.

Repaired by hand: the first 7,450,776 bytes were the scheduler's complete state; next_id
bumped to 16852. Submission 16851 was lost (not re-queued). Corrupt original kept at
~/.hive/queue.json.corrupt-20261102-0047.

Measured on evc21+evc28: two processes doing 300 locked increments each on Lustre lost 305
of 600 with flock alone.

## Auto-captured context

- hive_version: 0.4.0
- queue: cancelled:358  done:3103  failed:179  pending:9  running:12
- nodes: updated=2026-11-02T15:10:30  cpu:1  idle:22

<details><summary>task-16786.log (tail)</summary>

```
(APIServer pid=3432779) INFO:     172.17.0.240:44428 - "POST /v1/chat/completions HTTP/1.1" 200 OK
(APIServer pid=3432779) INFO:     172.17.0.240:56530 - "POST /v1/chat/completions HTTP/1.1" 200 OK
(APIServer pid=3432779) INFO:     172.17.0.240:38242 - "POST /v1/chat/completions HTTP/1.1" 200 OK
(APIServer pid=3432779) INFO:     172.17.0.240:38270 - "POST /v1/chat/completions HTTP/1.1" 200 OK
(APIServer pid=3432779) INFO:     172.17.0.240:38302 - "POST /v1/chat/completions HTTP/1.1" 200 OK
(APIServer pid=3432779) INFO:     172.17.0.240:58416 - "POST /v1/chat/completions HTTP/1.1" 200 OK
(APIServer pid=3432779) INFO:     172.17.0.240:58436 - "POST /v1/chat/completions HTTP/1.1" 200 OK
(APIServer pid=3432779) INFO 11-01 22:37:01 [loggers.py:273] Engine 000: Avg prompt throughput: 2437.8 tokens/s, Avg generation throughput: 105.8 tokens/s, Running: 28 reqs, Waiting: 0 reqs, GPU KV cache usage: 17.5%, Prefix cache hit rate: 0.0%
(APIServer pid=3432779) INFO 11-01 22:37:11 [loggers.py:273] Engine 000: Avg prompt throughput: 0.0 tokens/s, Avg generation throughput: 0.0 tokens/s, Running: 28 reqs, Waiting: 0 reqs, GPU KV cache usage: 17.5%, Prefix cache hit rate: 0.0%
(APIServer pid=3432779) INFO:     172.17.0.240:34724 - "GET /v1/models HTTP/1.1" 200 OK
(APIServer pid=3432779) INFO:     172.17.0.240:52750 - "GET /v1/models HTTP/1.1" 200 OK
srun: forcing job termination
srun: Job step aborted: Waiting up to 32 seconds for job step to finish.
[2026-11-02T00:47:21.419] error: *** STEP 904802.236 ON evc103 CANCELLED AT 2026-11-02T00:47:21 DUE to SIGNAL Killed ***
srun: error: evc103: task 0: Killed

```
</details>
