# hive-cli

> 面向 AI 编码 Agent 的个人 GPU 节点管理器，专为 SLURM 集群设计。预占节点池，零队列延迟提交实验。

[English](README.md)

## ⚠️ 共享集群使用规范

**hive-cli 适用于短期活跃调试，不应用于长期占用资源。**

在共享 HPC 集群上预占节点会影响所有排队等待的用户，请遵守以下准则：

- **及时释放空闲节点。** 如果 `hive nodes` 显示节点 `IDLE` 超过 30–60 分钟且你没有在积极迭代，请运行 `hive pool release --idle` 归还节点。
- **保持短期使用。** 占卡作业应以小时计，而不是天。
- **高峰期不要囤积节点。** 队列积压时，缩减节点池大小，一两个节点足够大多数调试工作。
- **保持透明。** 你的占卡作业在 `squeue` 中对所有用户可见。

> 占卡是为了消除排队等待的摩擦，不是为了独占资源。不在积极迭代时，请放手。

---

## 为什么需要它

AI 编码 Agent（Claude Code、Cursor 等）需要高频的「改代码→跑实验→看结果」循环。SLURM 的排队延迟（几秒到几小时）完全打断这个节奏。hive-cli 预先申请 GPU 节点作为持久 session，提供轻量接口调度、监控和管理实验——每次重跑无需重新排队。

## 安装

```bash
git clone git@github.com:Ironieser/hive-cli.git
cd hive-cli && bash install.sh
```

安装到 `~/.local/share/hive-cli/`，在 `~/bin/` 创建 `hive` 软链接。

## 命令

### 节点池管理

```bash
hive pool init                          # 首次使用：创建 ~/.hive/pool_config.json
hive pool add                           # sbatch 一个新占卡作业（默认 preset）
hive pool add highgpu                   # 使用指定 preset
hive pool add ~/my.slurm                # 直接传 slurm 脚本路径
hive pool add --count 3 --time 12:00:00 # 同时提交 3 个，覆盖时长
hive pool add --exclude evc22,evc[40-43] # 不落在这些节点上（已隔离的节点会自动排除）
hive pool autoscale                      # 自动补充的当前设置，以及它现在会做什么
hive pool release 584954                # scancel 指定占卡作业
hive pool release --idle                # 自动 scancel 所有空闲节点
hive pool config                        # 查看 preset 配置，验证脚本路径
```

**首次配置**：运行 `hive pool init` 后编辑 `~/.hive/pool_config.json`：

```json
{
  "default": "normal",
  "presets": {
    "normal":  { "script": "~/1_normal_gpu.slurm", "description": "普通分区" },
    "highgpu": { "script": "~/1_gpu.slurm",        "description": "高端 GPU 分区" }
  }
}
```

> `pool_config.json` 仅本地保存，不会被提交到 git。

### 节点监控

```bash
hive nodes                  # 一次性节点状态表（自动启动后台 daemon）
hive top                    # 交互式实时监控（类 htop，q 退出）
hive poll                   # 立即强制刷新
hive daemon start|stop|status|logs
```

```
  JOBID   NODE   PART     ELAPSED  STATUS  GPU%  MEM       LEFT    TASK
  ──────────────────────────────────────────────────────────────────────
  582228  n1     highgpu  3d13h    BUSY    87%   42G/80G   8h12m   python train.py ...
  584954  n2     normal   2h20m    IDLE     0%    0G/80G   21h40m  —
```

`LEFT` 是该节点被 SLURM 回收前的剩余墙钟时间（不足 1 小时标红）。

### 任务队列

直接提交实验，调度器自动找空闲节点运行，无需手动分配。

```bash
hive submit "python train.py --config exp/v1.yaml"      # 提交命令（= queue submit 的快捷方式）
hive submit job.hive                                     # 提交 .hive 脚本
hive submit --priority 10 --name train "python train.py"  # 优先级越高越先派发（默认 0）
hive submit --need-mb 40000 "python train_big.py"       # 等到有 ≥40 GB 空闲显存再派发
hive submit --est-runtime 2h "python train.py"          # 运行时长估计 → 墙钟感知调度（或 'auto'）
hive list                                               # 队列：活跃任务 + 最近 10 条已结束（设了 $HIVE_OWNER 只看自己的）
hive list --owner projA   |   --owner all               # 某个 agent/项目的任务 / 所有人的
hive list --limit 50  |  --all  |  --state failed       # 更多历史 / 全部 / 按状态过滤
hive logs 3 -f                                          # 实时跟踪日志
hive wait 3                                             # 阻塞到完成 → 打印日志，以任务退出码退出
hive wait 3 --pending-timeout 600                       # 600s 还没派发就放弃（退出码 75）
hive stats [NAME]                                       # 已完成任务的运行时长（min/median/P90/max）
hive cancel 3                                           # 取消 pending/running 任务
hive prune --older-than 7d                              # 清理旧的终态任务（历史保留在 events.jsonl）
hive queue daemon start|stop|status|logs               # 管理调度器（submit 会自动拉起）
```

`hive wait` 以任务自身的退出码退出（**0** 表示成功），保留值见下方表格。

**`.hive` 脚本格式**（类比 SLURM 的 `#SBATCH` 指令）：

```bash
#!/bin/bash
#HIVE workdir=/path/to/project
#HIVE priority=5           # 越大越先派发（默认 0）
#HIVE name=train-v1        # 也是运行时长历史的键（hive stats / --est-runtime auto）
#HIVE need_mb=25000        # 可选：派发前要求的最小空闲显存 (MiB)
#HIVE est_runtime=2h       # 可选：运行时长估计 → 不会派发到快过期的节点
#HIVE gpus=1               # 可选：任务可见的 GPU 数（默认 1，多余的卡会被隐藏）

python train.py --config exp/v1.yaml
```

**任务日志**位于 `~/.hive/logs/task-<id>.log`，包含完整的 stdout/stderr、
srun 错误信息以及执行 header/footer（节点、工作目录、退出码）。

**调度原理**：`hive-sched` 后台进程每 30 秒读取节点状态，通过 `srun --overlap`
将 pending 任务分配到 IDLE 节点；心跳文件（每 30s 更新）用于检测崩溃任务（5
分钟超时 → 标记 FAILED）。调度器**不会**派发到已被占用 >5GB 的卡（僵尸进程或
其它用户的进程），并在派发前对不确定的节点做一次实时探测；无法派发的任务会在
`hive list` 的 NODE 列显示原因（如 `waiting_for_mem` / `gpu_dirty`）。详见
[`docs/status_model.md`](docs/status_model.md)。

### 墙钟感知调度 & 运行时长历史

占卡作业会过期。如果任务带了运行时长估计，调度器**不会**把它派发到剩余墙钟低于
`估计 + 10 分钟` 的节点——而是以 `insufficient_walltime` 挂起,避免跑到一半被回收：

```bash
hive submit --name train --est-runtime 4h "python train.py"   # 2h / 90m / 1-12:00:00 / 14400
hive submit --name train --est-runtime auto "python train.py" # 取该 name 历史的 P90
hive stats train                                              # 查看历史（count/min/median/P90/max）
```

估计是可选的——不填则保持墙钟无感知调度（行为不变）。每个完成的任务会把真实的
**排队**和**运行**时长写入持久化追加日志(`~/.hive/events.jsonl`),`hive stats` 与
`--est-runtime auto` 都从它读取——所以历史在 `hive prune` 后依然保留。

### 容错：节点回收 & 断点丢失

如果节点在任务**运行中**被回收,hive 会自动把任务重投到另一个活节点。但 SLURM 无法
恢复进程——它从头开始跑——所以 hive 会明确告知：

- `hive wait` 打印 `⚠`（挂起时还会打印拦截原因）；
- `hive list` 标记 `(re-disp xN)`；
- 任务日志写入 banner。

**把长作业都设计成可续跑**,并带上 `--est-runtime`,让调度器一开始就避开快过期的节点:

- **训练** —— 定期存 checkpoint,启动时加载最新的(`--resume`),重投后从断点续跑。
- **推理 / 批处理** —— 增量写输出,并做到**幂等**:启动时跳过已经有输出的输入,重跑只补
  缺失的部分,绝不重复或损坏已完成的结果。

任务**自身命令**崩溃(节点还活着)则标记 `failed`,**不**重试。

### 流水线、参数扫描、多节点、资源限制

```bash
ID=$(hive submit -q --name train "python train.py")           # -q 只输出任务 ID
hive submit --after $ID "python eval.py"                       # train 成功结束后才运行
hive submit --after-any $ID "bash cleanup.sh"                  # 不论成败都运行
hive submit --array 0-9%4 'python train.py --seed $HIVE_ARRAY_INDEX'   # 参数扫描，同时最多 4 个
hive submit --after a120 "python report.py"                    # 等整个数组 120 跑完
hive wait --array 120        |  hive wait 3 4 5                # 每个任务一行，不打印日志
hive cancel --array 120      |  hive cancel --force 3          # --force：调度器无响应时使用
hive submit --nodes 4 'python ddp.py --rank $HIVE_GANG_RANK'   # 4 个节点，同时启动
hive submit --nodes 2 --same-node 'python ddp.py …'            # 2 个 hold job，可以在同一节点上
hive submit --timeout 2h --notify 'curl -d "$HIVE_TASK_NAME $HIVE_TASK_STATE" URL' "python x.py"
hive submit --gpus 2 --cpus 4 --mem 32000 "python x.py"        # GPU 数、CPU 数、内存 (MiB)
hive submit --gpus 0 --cpus 8 "python preprocess.py"           # CPU 任务：跑在无 GPU 的 hold job 上，按 CPU 数记账
hive submit --begin 08:00 --warn-before 10m "python x.py"      # 8 点后才启动；节点到期前 10 分钟发 SIGUSR1
hive submit --priority 9 --preempt "python urgent.py"          # 可以挤掉 --preemptible 的任务
hive submit --preemptible --est-runtime 12h "python long.py"   # 同意被挤掉并重新排队
hive submit --max-running 3 …   (或 export HIVE_MAX_RUNNING=3) # 该 owner 最多同时运行 3 个任务
hive submit --exclude evc22 --no-slow "python x.py"            # 不上这些节点 / 不上慢节点
hive submit --nodelist evc104 | --partition highgpu "…"        # 只在这些节点 / 这个分区上运行
hive hold 3 | hive unhold 3 | hive priority 10 3               # 调整尚未启动的任务
```

| `hive wait ID` 的退出码 | 含义 |
|---|---|
| 命令自身的退出码 | `0` = 成功 |
| `124` | 超过 `--timeout` 被终止 |
| `125` | 未运行：它 `--after` 的任务没有成功结束 |
| `126` | 未运行：所属多节点任务的另一个成员失败（已在运行的成员以 `cancelled` 结束）|
| `75` / `130` / `2` | 一直未派发（`--pending-timeout`）/ 被取消 / 任务不存在 |

拥有 N 张卡的 hold job 最多同时运行 N 个单卡任务，每个任务只能看到自己的卡。
`hive stats` 按任务名显示运行时长和实测的显存峰值，`--est-runtime auto` 与
`--need-mb auto` 的取值来自这里。

### 节点健康

hive 自己维护一份坏节点名单（`hive health`）。每次派发前都会读取 GPU 状态并创建一个
CUDA context，两步各有时限：

| 节点状态 | 观察到的现象 | hive 的处理 |
|---|---|---|
| `QUAR` | GPU 无响应、列不出设备，或无法创建 CUDA context | 不派发；每 10 分钟重新探测；新的 hold job 会避开该节点 |
| `SLOW` | 能创建 context，但需要几分钟 | 只接 `--est-runtime` ≥ 1h 或带 `--allow-slow` 的任务，且排在所有快节点之后 |
| 正常 | — | — |

节点上没有 hold job 时，靠两种方式恢复：SLURM 报告该节点已重启，或者一个小的
`hive_canary` 作业在上面探测通过。pool_config.json 写 `"accounts": ["chenchen", "ai"]` 时，hold job 记到本月第一个还没被 SLURM 报告额度用完
（排队原因为 `AssocGrp…Minutes`）的账户；卡在已用完账户上排队的 hold job 会被取消，由 autoscale 在下一个账户上补交。canary 也用这个账户，
并按 `"partition_min_gpus"`（如 `{"highgpu": 4}`）申请该分区要求的最少卡数——有的集群不带这些会直接拒绝作业。

被隔离节点上的 hold job 接不了任务，却仍在计费。在 `~/.hive/pool_config.json` 中写入
`"release_broken_hold_jobs": true` 后，只要某个 hold job 自己的 GPU 连续三次健康检查失败
且持续至少一小时，调度器就会自动取消它。取消前会先向 SLURM 核实；上面有任务的 hold job
不会被取消；每天最多取消 4 个；坏的 GPU hold job 比好的还多时一个都不取消。
`hive health` 会列出被取消的作业。

被隔离的节点不会被申请。调度器在某节点取消过 hold job 之后，2 小时内不再向该节点申请
新的 hold job（每再取消一次就加倍，最长 24 小时），即使期间节点通过另一个 hold job 探测
正常而解除隔离也不提前放开（一张坏卡、一张好卡的节点）。到期后可以再次申请，但新 hold
job 处于试用期：连续两次检查失败就取消它。

### 节点池自动补充

```json
"autoscale": {"enabled": true, "preset": "highgpu", "min_nodes": 6, "max_nodes": 8,
              "time": "7-00:00:00", "renew_before": "12h", "until": "2026-12-31"}
```

写入 `~/.hive/pool_config.json` 后，调度器会自动维持 `min_nodes` 个可用的 hold job，并在
它们到期前提交替换的。它会自行提交作业，因此有多重上限：总数不超过 `max_nodes`，每次
最多 2 个，每 10 分钟决策一次，每天最多 12 个，`until`（必填）之后停止。它通过查询
SLURM 来统计 hold job，查询不到时什么都不做。排队中的 hold job 只有在 SLURM 预计它
`renew_before` 之内能开始（或刚提交、SLURM 还没来得及排）时才算数：在满载分区里等几周的
作业不是可用容量。加上 `"fallback_presets": ["normal"]` 后，新 hold job 会用 `preset` 和这些
备选里第一个能及时开始的预设提交，都不能及时开始时用最早开始的那个（`hive pool add 预设
--dry-run` 显示 SLURM 的估计）；备选预设使用其脚本自己的 `--time`。不能及时开始的排队作业
仍然顶替一个新作业，除非新作业能更早到位——所以集群全满时不会越排越多；不配置
`fallback_presets` 时行为与以前完全相同。加上 `"active_within": "48h"` 后，只有在这段时间内
有任务提交（或仍有任务在排队、运行）时才会补充。`hive pool autoscale` 显示它当前会做什么。
其他配置项：`"prefer_partitions"`、`"fair_share"`、`"exclude"`、`"auto_prune_days"`
（默认 14）、`"log_keep_days"`。

### 保持队列整洁

```bash
hive prune --dry-run            # 预览会清掉哪些
hive prune --older-than 7d      # 清理结束超过 7 天的终态任务（默认）
hive prune --keep 50            # 或只保留最近 50 个终态任务
```

`prune` 绝不动 pending/running 任务；默认保留任务日志(加 `--logs` 才删)。运行时长历史
始终保留在 `events.jsonl`。

### SLURM 队列面板

```bash
hive jobs           # 查看自己的作业
hive jobs -a        # 查看所有用户
hive jobs -r        # 仅显示运行中
hive jobs -p gpu    # 按分区过滤
```

### 反馈 (feedback)

在使用 hive 时遇到 bug 或不顺手的地方？提交反馈给维护本仓库的 agent 处理：

```bash
hive feedback "list 的 CMD 列被截断"                      # 一句话快速提交
hive feedback submit --title "OOM-blind dispatch" \
    --severity high --tags scheduler,oom --task 42       # 结构化提交
hive feedback list                                       # 查看已提交的反馈
```

每次提交会自动附带 hive 版本与队列/节点状态快照。反馈存入 `feedback/inbox/`，
参见 [`feedback/TRIAGE.md`](feedback/TRIAGE.md)。

调度器会自动清理结束超过 `auto_prune_days` 天的任务（默认 14 天）。

## 文件说明

| 文件 | 位置 | 说明 |
|---|---|---|
| `pool_config.json` | `~/.hive/` | 占卡脚本 preset（本地，不进 git）|
| `node_monitor.json` | `~/.hive/` | 节点状态数据库（daemon + hive-dbpost 写入）|
| `queue.json` | `~/.hive/` | 实时任务队列（hive-sched 写入；由 `hive prune` 清理）|
| `events.jsonl` | `~/.hive/` | 持久化追加的任务/时长历史（运行时长统计来源）|
| `pool-logs/` | `~/.hive/` | 占卡作业 stdout（由 `hive pool add` 重定向）|
| `logs/task-<id>.log` | `~/.hive/` | 各任务的完整日志 |
| `feedback/` | `<repo>/` | 反馈收件箱与分诊（纳入 git）|

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `HIVE_DIR` | `~/.hive/` | 配置/数据目录 |
| `HIVE_PYTHON` | 自动检测 | Python 解释器路径 |

## AI Agent 使用指南

请参阅 **[docs/agent_guide.md](docs/agent_guide.md)**，了解如何在 AI agent session 中安装、配置和使用 hive-cli。

安装时会自动安装 **Claude Code skill**。安装完成后，在 Claude Code 中直接使用：`/hive status`、`/hive submit "cmd"`、`/hive wait <id>` 等命令。

## 测试

一套确定性的**离线**测试（mock SLURM + 影子 `HIVE_DIR`，绝不碰 `~/.hive` 或真实集群），
覆盖 poller、调度器、队列 CLI、walltime 门控、节点回收重投、事件日志与 prune：

```bash
bash tests/run.sh        # 退出码 0 = 全部通过
```

仓库无 CI；改动后安装前请先跑一遍。

## 系统要求

- SLURM（支持 `srun --overlap`）
- NVIDIA GPU + `nvidia-smi`
- Python 3.6+

## License

MIT
