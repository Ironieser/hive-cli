# hive-cli

> Personal GPU node manager for agentic workflows on SLURM clusters. Pre-allocate a pool of nodes, then submit experiments with zero queue latency.

[中文文档](README_zh.md)

## ⚠️ Responsible Use on Shared Clusters

**hive-cli is for active, short-term debug sessions — not permanent resource reservation.**

Pre-allocating nodes on a shared HPC cluster affects everyone in the queue. Please follow these norms:

- **Release idle nodes promptly.** If `hive nodes` shows `IDLE` for 30–60 min and you're not actively iterating, run `hive pool release --idle` and return them.
- **Keep sessions short.** Hold jobs should last hours, not days.
- **Don't hoard during peak hours.** If the queue is long, reduce your pool size. One or two nodes is enough for most debug workflows.
- **Be transparent.** Your hold jobs are visible in `squeue` to all users.

> The goal is flow, not ownership. If you're not actively iterating, let the nodes go.

---

## Why

AI coding agents (Claude Code, Cursor, etc.) need tight iterate-debug-rerun loops. SLURM's queue latency (seconds to hours) breaks this. hive-cli pre-allocates GPU nodes as persistent sessions and provides a lightweight interface to schedule, monitor, and manage experiments — no queue wait between runs.

## Install

```bash
git clone git@github.com:Ironieser/hive-cli.git
cd hive-cli && bash install.sh
```

Installs to `~/.local/share/hive-cli/`, symlinks `hive` into `~/bin/`.

## Commands

### Pool management

```bash
hive pool init              # first-time setup: create ~/.hive/pool_config.json
hive pool add               # sbatch a new hold job (default preset)
hive pool add highgpu       # use a named preset
hive pool add ~/my.slurm    # pass a script path directly
hive pool add --count 3 --time 12:00:00   # 3 nodes, override wall time
hive pool add --exclude evc22,evc[40-43]  # keep off these nodes (quarantined nodes are excluded automatically)
hive pool autoscale                       # what autoscale is set to and would do now
hive health                 # bad-node quarantine list (self-maintained; see docs/status_model.md)
hive health report evc43    # quarantine a node now; hive re-probes it and releases it when healthy
hive pool release 584954    # scancel a specific hold job
hive pool release --idle    # scancel all idle hold jobs
hive pool config            # verify preset scripts exist
```

### Node monitoring

```bash
hive nodes                  # one-shot node status table (auto-starts daemon)
hive top                    # interactive live monitor (htop-style, q to quit)
hive poll                   # force immediate refresh
hive daemon start|stop|status|logs
```

```
  JOBID   NODE   PART     ELAPSED  STATUS  GPU%  MEM       LEFT    TASK
  ──────────────────────────────────────────────────────────────────────
  582228  n1     highgpu  3d13h    BUSY    87%   42G/80G   8h12m   python train.py ...
  584954  n2     normal   2h20m    IDLE     0%    0G/80G   21h40m  —
```

`LEFT` is the node's remaining walltime before SLURM reclaims it (red under an hour).

### Task queue

```bash
hive submit "python train.py --config exp/v1.yaml"      # submit a command (alias for `queue submit`)
hive submit job.hive                                     # submit a .hive script
hive submit --priority 10 --name train "python train.py"  # higher priority dispatches first (default 0)
hive submit --need-mb 40000 "python train_big.py"       # hold until ≥40 GB GPU mem is free
hive submit --est-runtime 2h "python train.py"          # runtime estimate → walltime-aware (or 'auto')
hive list                                               # queue: active tasks + last 10 finished ($HIVE_OWNER-scoped)
hive list --owner projA   |   --owner all               # one agent/project's tasks / everyone's
hive list --limit 50  |  --all  |  --state failed       # more history / everything / filter
hive logs 3 -n 100    |  --full  |  -f                  # tail / whole log / follow
hive wait 3                                             # block until done → print log TAIL, exit task's code
hive wait 3 --pending-timeout 600                       # give up (exit 75) if it never dispatches
hive stats [NAME]                                       # completed-run durations (min/median/P90/max)
hive cancel 3                                           # cancel a pending/running task
hive prune --older-than 7d                              # drop old terminal tasks (history kept in events.jsonl)
hive queue daemon start|stop|status|logs               # manage the scheduler (auto-started by submit)
```

`hive wait` exits with the task's own exit code (**0** done); see the table below for
the reserved values.

`.hive` script format (like `#SBATCH` directives):

```bash
#!/bin/bash
#HIVE workdir=/path/to/project
#HIVE priority=5           # higher = dispatched first (default 0)
#HIVE name=my-experiment   # also the key for runtime history (hive stats / --est-runtime auto)
#HIVE need_mb=25000        # optional: min free GPU MiB before dispatch
#HIVE est_runtime=2h       # optional: runtime estimate → won't place on a soon-expiring node
#HIVE gpus=1               # optional: GPUs the task may see (default 1; extras are hidden)

python train.py --config exp/v1.yaml
```

### SLURM queue dashboard

```bash
hive jobs           # your jobs
hive jobs -a        # all users
hive jobs -r        # running only
hive jobs -p gpu    # filter by partition
```

### Feedback

Hit a bug or rough edge in hive itself? File it for the repo maintainer to triage:

```bash
hive feedback "list 的 CMD 列被截断"                      # quick one-liner
hive feedback submit --title "OOM-blind dispatch" \
    --severity high --tags scheduler,oom --task 42       # structured
hive feedback list                                       # see what's filed
```

Each submit auto-captures the hive version + a queue/node snapshot. Reports land in
`feedback/inbox/`; see [`feedback/TRIAGE.md`](feedback/TRIAGE.md).

### Dispatch safety (free-mem gate)

The scheduler will **not** dispatch onto a GPU that already has >5 GB in use (a zombie
process or an out-of-band co-tenant). For large models, declare a minimum free-memory
requirement so a task waits for a genuinely free card instead of OOM'ing on startup:

```bash
hive submit --need-mb 25000 "python serve_big_model.py"   # or  #HIVE need_mb=25000
```

Pending tasks show *why* they haven't dispatched (e.g. `waiting_for_mem`, `gpu_dirty`)
in the NODE column of `hive list`. See [`docs/status_model.md`](docs/status_model.md).

### Walltime-aware scheduling & runtime history

Hold jobs expire. If a task carries a runtime estimate, the scheduler won't place it on
a node whose remaining walltime is below `estimate + 10 min` — it's held with reason
`insufficient_walltime` instead of being evicted mid-run:

```bash
hive submit --name train --est-runtime 4h "python train.py"   # 2h / 90m / 1-12:00:00 / 14400
hive submit --name train --est-runtime auto "python train.py" # P90 of this name's real history
hive stats train                                              # see that history (count/min/median/P90/max)
```

Estimates are optional — without one, scheduling is walltime-blind (unchanged). Each
finished task records its real **queued** and **run** durations to a durable append-only
log (`~/.hive/events.jsonl`), which is what `hive stats` and `--est-runtime auto` read —
so history survives `hive prune`.

### Resilience: node reclaim & checkpoint-loss

If a node is reclaimed **while your task is running**, hive auto-requeues the task onto
another live node. But SLURM cannot resume the process — it restarts from scratch — so
hive surfaces this loudly:

- `hive wait` prints a `⚠` line (and, for a held task, the blocking reason);
- `hive list` tags it `(re-disp xN)`;
- the task log gets a banner.

**Design every long job to be resumable**, and pass `--est-runtime` so the scheduler
avoids placing it on a soon-expiring node in the first place:

- **Training** — checkpoint periodically; load the latest checkpoint on start (`--resume`).
- **Inference / batch** — write outputs incrementally and make the run **idempotent**:
  on start, skip inputs that already have outputs, so a re-run only does what's missing.

A task whose *own* command crashes (node still alive) is marked `failed` and **not** retried.

### Pipelines, sweeps, multi-node, limits

```bash
ID=$(hive submit -q --name train "python train.py")           # -q prints only the id
hive submit --after $ID "python eval.py"                       # runs only if train ended done
hive submit --after-any $ID "bash cleanup.sh"                  # runs whatever the outcome
hive submit --array 0-9%4 'python train.py --seed $HIVE_ARRAY_INDEX'   # sweep, 4 at a time
hive submit --after a120 "python report.py"                    # after the WHOLE array 120
hive wait --array 120        |  hive wait 3 4 5                # one line per task, no logs
hive cancel --array 120      |  hive cancel --force 3          # --force: scheduler not acting
hive submit --nodes 4 'python ddp.py --rank $HIVE_GANG_RANK'   # 4 nodes, started together
hive submit --nodes 2 --same-node 'python ddp.py …'            # 2 hold jobs, may be on one node
hive submit --timeout 2h --notify 'curl -d "$HIVE_TASK_NAME $HIVE_TASK_STATE" URL' "python x.py"
hive submit --gpus 2 --cpus 4 --mem 32000 "python x.py"        # cards, CPUs, memory (MiB)
hive submit --gpus 0 --cpus 8 "python preprocess.py"           # CPU task: on a hold job without a GPU, by CPUs
hive submit --begin 08:00 --warn-before 10m "python x.py"      # not before 8; SIGUSR1 10 min before the node expires
hive submit --priority 9 --preempt "python urgent.py"          # may stop a --preemptible task
hive submit --preemptible --est-runtime 12h "python long.py"   # agrees to be stopped and requeued
hive submit --max-running 3 …   (or export HIVE_MAX_RUNNING=3) # at most 3 tasks of this owner at once
hive submit --exclude evc22 --no-slow "python x.py"            # not on these nodes / not on slow ones
hive submit --nodelist evc104 | --partition highgpu "…"        # only on these nodes / this partition
hive hold 3 | hive unhold 3 | hive priority 10 3               # shape what has not started yet
```

| Exit code of `hive wait ID` | Meaning |
|---|---|
| the command's own | `0` = done |
| `124` | killed by `--timeout` |
| `125` | never ran: a task it was submitted `--after` did not end done |
| `126` | never ran: another member of its multi-node task failed (members that were running end `cancelled`) |
| `75` / `130` / `2` | never dispatched (`--pending-timeout`) / cancelled / no such task |

A hold job with N GPUs runs up to N single-GPU tasks at once; each sees only its own
cards. `hive stats` shows, per task name, run times and the measured GPU memory peak;
`--est-runtime auto` and `--need-mb auto` take their values from there.

### Node health

hive keeps its own list of bad nodes (`hive health`). Before every dispatch it asks the
GPU for a reading and creates a CUDA context, each under a deadline:

| Node state | What was seen | What hive does |
|---|---|---|
| `QUAR` | the GPU did not answer, lists no device, or CUDA cannot create a context | no dispatch; re-probed every 10 min; new hold jobs are kept off the node |
| `SLOW` | the context is created, but takes minutes | only tasks with `--est-runtime` ≥ 1h or `--allow-slow`, after every faster node |
| ok | — | — |

A node with no hold job on it comes back when SLURM reports it rebooted, or when a small
`hive_canary` job on it probes healthy. With `"accounts": ["chenchen", "ai"]` in pool_config.json hold
jobs are charged to the first account whose allocation SLURM has not reported used up
this month (a queued job waiting with `AssocGrp…Minutes`); queued hold jobs stuck on a
used-up account are cancelled and autoscale replaces them on the next one. The canary is
submitted with that account and as many cards as `"partition_min_gpus"` says its partition needs
(e.g. `{"highgpu": 4}`), for clusters that refuse a job without them.

### Two clusters, one home directory

If `~/.hive` is on a filesystem that another SLURM cluster mounts too, write hive's own
cluster and its login hosts into `~/.hive/home_cluster`:

```
newton evuser1 evuser2
```

On the other cluster `hive …` is then run over ssh on the first of those hosts that
answers — same directory, same `HIVE_*` variables — and the scheduler and the node poller
never start there.

### Pool autoscale

```json
"autoscale": {"enabled": true, "preset": "highgpu", "min_nodes": 6, "max_nodes": 8,
              "time": "7-00:00:00", "renew_before": "12h", "until": "2026-12-31"}
```

in `~/.hive/pool_config.json` makes the scheduler keep `min_nodes` usable hold jobs and
replace the ones about to expire. It submits jobs on its own, so it is bounded:
`max_nodes` in total, 2 per decision, one decision per 10 minutes, 12 per day, nothing
after `until` (required). It counts hold jobs by asking SLURM and does nothing when it
cannot. A queued hold job counts only while SLURM expects it to start within
`renew_before` (or is too new to have been planned): one waiting weeks for a full
partition is not capacity. With `"fallback_presets": ["normal"]` a hold job is submitted
with the first of `preset` and these that SLURM would start in time, else the one it
would start soonest (`hive pool add PRESET --dry-run` shows SLURM's answer); a fallback
uses its script's own `--time`. A queued hold job that is not due in time still stands in
for a new one unless the new one would be there sooner — so a full cluster is not
answered with more queued jobs, and without `fallback_presets` nothing changes. With `"active_within": "48h"` it only acts while hive is in use (a task submitted
in that time, or still pending or running). `hive pool autoscale` shows what it would do. Other keys: `"prefer_partitions"`,
`"fair_share"`, `"exclude"`, `"auto_prune_days"` (default 14), `"log_keep_days"`.

A hold job on a quarantined node takes no task and is still charged. With
`"release_broken_hold_jobs": true` the scheduler cancels it once its own GPU has failed
three health checks in a row over at least an hour. SLURM is asked first, a hold job with
a task on it is never touched, at most four are cancelled per day, and none while more
GPU hold jobs are broken than working. `hive health` lists what was cancelled.

A quarantined node is never asked for. A node hive cancelled a hold job on is not asked
for again for 2 h — doubling, up to 24 h, with each further cancellation — even if it
leaves quarantine through another hold job in the meantime (one dead card, one good).
After that a new hold job may land there, on trial: cancelled after two failed checks.

### Keeping the queue tidy

```bash
hive prune --dry-run            # preview what would be removed
hive prune --older-than 7d      # drop terminal tasks finished >7d ago (default)
hive prune --keep 50            # or keep the 50 most-recent terminal tasks
```

The scheduler does this by itself for tasks finished more than `auto_prune_days` ago.
`prune` never touches pending/running tasks; task logs are kept unless `--logs` is given.
Runtime history stays in `events.jsonl` regardless.

## Configuration

| File | Location | Purpose |
|---|---|---|
| `pool_config.json` | `~/.hive/` | Preset sbatch scripts (local only, not in git) |
| `node_monitor.json` | `~/.hive/` | Node state DB (written by daemon + hive-dbpost) |
| `queue.json` | `~/.hive/` | Live task queue (written by hive-sched; trimmed by `hive prune`) |
| `events.jsonl` | `~/.hive/` | Durable append-only task/timing history (runtime stats source) |
| `pool-logs/` | `~/.hive/` | Hold-job stdout (redirected by `hive pool add`) |
| `feedback/` | `<repo>/` | Feedback inbox + triage (tracked in git) |

| Variable | Default | |
|---|---|---|
| `HIVE_DIR` | `~/.hive/` | Config/DB directory |
| `HIVE_PYTHON` | auto-detected | Python interpreter |

## ⚠️ Responsible Use

hive-cli is for **active, short-term debug sessions** — not permanent resource reservation.

- Release idle nodes when you're done: `hive pool release --idle`
- Reduce pool size during peak hours
- Hold jobs are visible in `squeue` to everyone

> Clusters work best when shared resources are borrowed, not owned.

## For AI Agents

See **[docs/agent_guide.md](docs/agent_guide.md)** for a step-by-step guide on how to install, configure, and use hive-cli inside an AI agent session.

A **Claude Code skill** is included and installed automatically. Once installed, invoke `/hive status`, `/hive submit "cmd"`, `/hive wait <id>` etc. directly in Claude Code.

## Tests

A deterministic **offline** test suite (mock SLURM + a shadow `HIVE_DIR`; never touches
`~/.hive` or a real cluster) covers the pollers, scheduler, queue CLI, walltime gate,
node-reclaim requeue, event log, and prune:

```bash
bash tests/run.sh        # exit 0 = all passed
```

There is no CI; run this before installing after changes.

## Requirements

- SLURM with `srun --overlap` support
- NVIDIA GPUs + `nvidia-smi`
- Python 3.6+

## License

MIT
