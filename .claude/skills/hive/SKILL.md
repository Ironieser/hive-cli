---
name: hive
description: Run GPU experiments on the SLURM cluster through hive — the pre-allocated node pool + task queue (hive submit / wait / list / logs / nodes / health). Use this whenever the user wants to train, fine-tune, evaluate or batch-infer on GPUs, mentions hive, hold jobs, the node pool, task IDs, or asks why a job is pending, stuck, slow, or died at CUDA init — even when they don't say "hive" and even if they phrase it as srun/sbatch. Also use it to check node status or cancel/inspect experiment tasks. Plain SLURM queue questions unrelated to running experiments belong to the slurm skill.
---

# hive — GPU node pool & experiment queue

hive keeps a pool of GPU nodes already allocated as long-lived SLURM "hold jobs" and
dispatches your commands onto them with `srun --overlap`, so an experiment starts in
seconds instead of waiting in the SLURM queue. You submit a command, hive picks a free
GPU, runs it, and records the exit code and log. Everything below is designed so a
single iteration costs you one short command and a few lines of output.

## The loop: submit → wait → branch

```bash
export HIVE_OWNER=my-agent-or-project      # once per session: tags every submit, scopes hive list
ID=$(hive submit -q --name train_v1 --est-runtime 2h \
      "python train.py --config v1.yaml --output_dir runs/v1 --resume")
hive wait "$ID" --pending-timeout 1800      # blocks; prints state changes, then the log TAIL
# exit code = the command's own (0 done) · 124 timeout · 125 dependency failed
#             · 75 never dispatched · 130 cancelled        → test for != 0
```

`hive wait` prints the last 40 log lines plus the header (node, cmd, GPU visibility). That
is usually enough to judge the run. Read more only when you need it:
`hive logs ID -n 200`, or `hive logs ID --full` for everything.

### Make every command resumable — before you submit

A hold job can be reclaimed by SLURM while your task runs. hive then requeues the task
onto another node and **re-runs the command from scratch** (up to 3 attempts); it cannot
resume a live process. So:

- training → checkpoint periodically and **load the latest checkpoint on start**;
- inference/batch → write outputs incrementally and **skip inputs already done**;
- pass `--est-runtime` so hive avoids nodes whose remaining walltime is too short.

A re-dispatch is visible as a `⚠` line in `hive wait`, `(re-disp xN)` in `hive list`, and
a banner in the log. A task whose *own command* crashes is `failed` and is not retried.

### Submit flags (all optional)

| Flag | Why you'd set it |
|---|---|
| `--owner NAME` | who this task belongs to (agent / project); defaults to `$HIVE_OWNER`. Several agents share one queue — this is how you find yours again |
| `--name NAME` | groups runtime history → `hive stats NAME`, `--est-runtime auto` |
| `--est-runtime 2h\|90m\|auto` | walltime-aware placement (`auto` = P90 of NAME's history) |
| `--need-mb 60000\|auto` | hold until a GPU has that much free memory (`auto` = measured peak of NAME's past runs + 10 %) |
| `--gpus N` | GPUs the task gets (default **1**). A multi-GPU hold job runs several tasks at once, one set of cards each; your task sees only its own |
| `--timeout 2h` | kill the task after that much run time (failed, exit 124) — use it for anything that can hang |
| `--notify CMD` | run CMD when the task finishes or is requeued (`HIVE_TASK_*` env; runs on the scheduler host; default `$HIVE_NOTIFY`) |
| `--after ID,ID` | pipeline: run only after those tasks ended done (fails with them, exit 125). `--after aN` = after the whole array N. `--after-any` = whatever their outcome |
| `--array 0-9%4` | sweep: one task per index (`$HIVE_ARRAY_INDEX`, single-quote the command), at most 4 at once. `hive wait --array ID`, `hive cancel --array ID` |
| `--max-running N` | cap for the whole owner: at most N of its tasks run at once (`export HIVE_MAX_RUNNING=N`) |
| `--allow-slow` | accept a SLOW node (CUDA init takes minutes there, then normal speed). Automatic for `--est-runtime` ≥ 1h; `--no-slow` to refuse. Give long training / serving jobs an estimate so they use these nodes and leave the fast ones for short runs |
| `--nodes N` | multi-node task: N members start together, one node each, with `$HIVE_GANG_RANK/SIZE/HOSTS`; one fails → all stop; one partition. `--same-node`: all on ONE node (several 1-GPU hold jobs; host memory, not NVLink) |
| `--preemptible` / `--preempt` | a long low-priority task agrees to be stopped and requeued / an urgent one (give it `--priority` > 0) may stop such a task |
| `--begin 2h\|08:00` | not before that time |
| `--cpus N` `--mem MB` | CPUs (default 1; bound to cores of its own) and memory the task takes from its hold job; it waits (`waiting_for_cpu`) while they are taken |
| `--gpus 0` | a CPU task: runs ONLY on a hold job without a GPU (many at once, by CPUs), never on a GPU hold job. None in the pool → it waits (`no_cpu_hold_job`) |
| `--warn-before 10m` | SIGUSR1 to every process of the command that long before its node expires; your program must handle it (to checkpoint) |
| `--exclude NODES` / `--nodelist NODES` / `--partition P` | not on these nodes / only on these nodes / only in this partition |
| `--workdir DIR` | cwd on the node (default: cwd at submit; must exist on the node) |
| `--priority N` | higher dispatches first |

Multi-line jobs go in a `.hive` file (`#HIVE name=… / est_runtime=… / gpus=…` directives,
then plain bash) and are submitted with `hive submit job.hive`. Full syntax:
[references/cli.md](references/cli.md).

## Reading state without flooding your context

These commands are sized for agents; prefer them over `cat ~/.hive/…` or `squeue`.

| Need | Command | Size |
|---|---|---|
| my tasks | `hive list` | active + last 10 finished, **only `$HIVE_OWNER`'s when set** (`--owner NAME`, `--owner all`, `--limit N`, `--state failed`) |
| one task's verdict | `hive wait ID` / `hive logs ID -n 50` | header + tail |
| several tasks / a sweep | `hive wait ID ID …` / `hive wait --array ID` | one line per task, no logs; exit 1 if any did not end done |
| is the pool healthy | `hive nodes` | one line per hold job + summary |
| why is it pending | `hive list` → NODE column shows the `pending_reason` | — |
| will the pool be refilled | `hive pool autoscale` | what autoscale keeps, and what it would submit now |
| bad nodes | `hive health` | one line per node |
| how long do runs take | `hive stats NAME` | one line per name |

`hive logs ID` with no flags prints a log whole only if it is ≤ 200 lines; otherwise the
header and the last 100 lines with an omission notice.

## When a task is PENDING

The NODE column of `hive list` says why. The common ones:

| reason | meaning → what to do |
|---|---|
| `pool_empty` | the pool has no hold job. If `hive pool autoscale` says it is on, it submits hold jobs within 10 min of your submit (they then wait in the SLURM queue); need more, or sooner → `hive pool add highgpu` |
| `held` | somebody ran `hive hold` on it → `hive unhold ID` |
| `no_dispatchable_node` | every hold job is busy → `hive nodes`; wait or `hive pool add` |
| `waiting_for_mem` / `insufficient_gpus` / `insufficient_cpus` / `insufficient_ram` / `insufficient_walltime` | your task's requirement isn't met by any node → lower it or `hive pool add …` |
| `gpu_dirty` / `node_busy_on_verify` | a card looked free but isn't (co-tenant / zombie) → wait |
| `gpu_unresponsive` / `cuda_unavailable_on_verify` / `node_quarantined` | the node's GPU is broken; hive quarantines it → `hive health` (it also lists hold jobs hive cancelled for a dead GPU, if `release_broken_hold_jobs` is on), then `hive pool add` for a replacement |
| `infra_failure_redispatch` | node reclaimed mid-run; re-running elsewhere (progress lost unless checkpointed) |

Full table and node STATUS legend (`BUSY/CLAIM/IDLE/WARN/PFAIL/QUAR/CPU`):
[references/cli.md](references/cli.md). Stuck with free nodes? See
[references/troubleshooting.md](references/troubleshooting.md).

## Bad nodes are handled for you — but report what you see

Some nodes read IDLE yet kill every task at CUDA init (`CUDA-capable device(s) is/are busy
or unavailable`, `CUDA unknown error`). hive creates a real CUDA context before every
dispatch and quarantines a node that fails; two fast task deaths with that signature also
quarantine it, and the tripping task is re-run elsewhere. It re-probes quarantined nodes
every 10 min and releases them when healthy. If you still see a node killing tasks:

```bash
hive health report evc43 --reason "tasks die at CUDA init"   # quarantine now
hive health check evc43                                      # probe it right now
```

Don't `scancel` the hold job for this — the node, not the job, is at fault.

## Rules that keep the pool usable

1. **Never `scancel` hold jobs.** Use `hive pool release` — and only a human at a TTY can
   run it (it refuses non-interactive use; there is no `--yes`). Ask the user.
2. **Never put `srun` in the command.** hive already dispatches with `srun --overlap`.
3. **Stage big models to node-local `/tmp` inside the command** before loading; loading
   from Lustre is slow and can stall. Example in [references/cli.md](references/cli.md).
4. **`--workdir` must exist on the compute node** (home / Lustre paths are fine; a `/tmp`
   path from the submit node is not).
5. Concurrent `hive submit` from many agents/nodes is safe (one shared queue, one
   scheduler, one poller, all cluster-wide singletons). Don't start extra daemons by hand.
6. **Hit a hive bug or rough edge? File it**, don't work around it silently:
   `hive feedback "one line"` or `hive feedback submit --title … --severity … --task ID`.

## References (read when you need the detail)

- [references/cli.md](references/cli.md) — every command and flag, `.hive` directives,
  log format, all `pending_reason` values, node STATUS legend, daemons & multi-node.
- [references/troubleshooting.md](references/troubleshooting.md) — symptom → check → fix,
  scheduler health, quarantine mechanics, checkpoint-loss on reclaim.
- [references/state.md](references/state.md) — reading `~/.hive/*.json` programmatically
  (fields, which timestamps to use).
