"""hive_autoscale — keep the pool at a wanted size (checklist B1).

Hold jobs expire; nothing replaced them, so a week after `hive pool add` the pool was
empty again, tasks sat at `pool_empty`, and the agents went back to sbatch. With

    "autoscale": {"enabled": true, "preset": "highgpu", "min_nodes": 6, "max_nodes": 8,
                  "time": "7-00:00:00", "renew_before": "12h", "until": "2026-10-12"}

in pool_config.json the scheduler submits hold jobs (through `hive pool add`, so with
its exclusions and log paths) whenever fewer than `min_nodes` are usable.

  usable = hold jobs that run on a node that is neither quarantined nor slow and have
           more than `renew_before` of walltime left, plus the queued ones SLURM expects
           to start within `renew_before` (or that are too new for SLURM to have said)

A queued hold job used to count whatever its prospects: twelve of them waiting three
weeks for a full partition read as "29 usable of 10 wanted" while eleven of the fourteen
running ones were a day and a half from expiring (2026-10-09). With

    "fallback_presets": ["normal"]

a hold job is submitted with the first of `preset` + these that SLURM would start within
`renew_before`, else the one it would start soonest (asked through `hive pool add
--dry-run`, so with the same exclusions). A fallback uses its script's own --time.

A queued hold job that is not on its way still stands in for a new one, unless a new one
would be there sooner (`covers`): it is ahead in the same partition, or SLURM starts it
no later. So a full cluster is not answered with ever more queued hold jobs — and
without "fallback_presets" SLURM is not asked and every queued hold job counts, as it
always did.

It spends allocation with nobody watching, so it is built to do NOTHING whenever it is
not sure:

  * It counts hold jobs by asking SLURM (`observe`), never from the node DB — the DB
    is empty when the poller is down and minutes behind when it is not, and both made
    it submit past `max_nodes`. A hold job is a job of the user whose stdout is under
    pool-logs/; the user's other jobs are not counted and not touched.
  * If SLURM cannot be asked, if its own state file cannot be read or WRITTEN, or if
    the configuration is not exactly valid, it submits nothing.
  * What it is about to submit is written to the state file BEFORE it submits, and
    also kept in memory, so no failure afterwards can make it forget.
  * Bounds: `max_nodes` hold jobs in total (usable or not), MAX_PER_RUN per decision,
    MAX_PER_DAY per 24 h, one decision per EVERY_SECS, and `until`, which is required.
  * `"active_within": "48h"` ties it to use: hold jobs are only submitted while somebody
    has submitted a task in that time. A pool nobody uses runs out by itself, and the
    first task submitted afterwards brings it back at the next decision.
"""

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import hive_health as hh

HIVE_DIR   = os.environ.get("HIVE_DIR", os.path.expanduser("~/.hive"))
STATE_FILE = os.path.join(HIVE_DIR, "autoscale_state.json")
POOL_BIN   = os.path.join(os.path.dirname(os.path.realpath(__file__)), "hive-pool")

EVERY_SECS     = 600
QUEUE_GRACE    = 1800        # a queued hold job this new counts: SLURM has not planned it yet
MIN_HORIZON    = 3600        # ...and so does one due to start within this, whatever renew_before
MAX_PER_RUN    = 2
MAX_PER_DAY    = 12
MAX_NODES_CAP  = 64          # no configuration may ask for more hold jobs than this
SUBMIT_TIMEOUT = 120

# What this process did, whatever happens to the state file.
_mem = {"last_run": 0.0, "submitted": []}


def _secs(text):
    """'12h' / '90m' / '2d' / '3600' / '7-00:00:00' → seconds, or None."""
    text = str(text).strip().lower()
    m = re.fullmatch(r"(?:(\d+)-)?(\d+):(\d{2}):(\d{2})", text)
    if m:
        d, h, mi, s = (int(x or 0) for x in m.groups())
        return d * 86400 + h * 3600 + mi * 60 + s
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", text)
    if not m:
        return None
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def check_settings():
    """(settings or None, why it is off). Anything that is not exactly valid is off:
    `"enabled": "false"` used to switch it ON."""
    try:
        with open(os.path.join(HIVE_DIR, "pool_config.json")) as f:
            cfg = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None, "pool_config.json cannot be read"
    a = cfg.get("autoscale") if isinstance(cfg, dict) else None
    if not isinstance(a, dict):
        return None, 'no "autoscale" block in pool_config.json'
    if a.get("enabled") is not True:
        return None, '"enabled" is not true (it must be the JSON value true)'
    preset = a.get("preset") or cfg.get("default")
    if not isinstance(preset, str) or preset not in (cfg.get("presets") or {}):
        return None, f'preset "{preset}" is not defined under "presets"'
    lo, hi = a.get("min_nodes"), a.get("max_nodes")
    if isinstance(lo, bool) or not isinstance(lo, int) or lo < 1:
        return None, '"min_nodes" must be a whole number >= 1'
    if hi is None:
        hi = lo + 2          # room to replace the ones that are about to expire
    if isinstance(hi, bool) or not isinstance(hi, int) or hi < lo or hi > MAX_NODES_CAP:
        return None, f'"max_nodes" must be a whole number from min_nodes to {MAX_NODES_CAP}'
    wall = _secs(a.get("time")) if a.get("time") else None
    if a.get("time") and not wall:
        return None, f'"time" "{a.get("time")}" cannot be read'
    renew = _secs(a.get("renew_before", "12h"))
    if renew is None or renew < 0:
        return None, '"renew_before" cannot be read'
    if wall and renew >= wall:
        return None, ('"renew_before" is not shorter than "time": every new hold job would '
                      'count as about to expire')
    until = a.get("until")
    if not until or not isinstance(until, str):
        return None, '"until" (a date) is required: autoscale never runs without an end'
    try:
        end = datetime.fromisoformat(until)
        if len(until) <= 10:
            end = end.replace(hour=23, minute=59, second=59)
    except ValueError:
        return None, f'"until" "{until}" is not a date'
    if time.time() > end.timestamp():
        return None, f'"until" {until} has passed'
    active = None
    if a.get("active_within") not in (None, "", 0):
        active = _secs(a.get("active_within"))
        if not active or active <= 0:
            return None, f'"active_within" "{a.get("active_within")}" cannot be read'
    fallback = a.get("fallback_presets")
    if fallback is None:
        fallback = []
    if not isinstance(fallback, list) or any(
            not isinstance(p, str) or p not in (cfg.get("presets") or {}) for p in fallback):
        return None, '"fallback_presets" must be a list of presets defined under "presets"'
    fallback = [p for i, p in enumerate(fallback) if p != preset and p not in fallback[:i]]
    for p in fallback:
        # A fallback runs for its script's own time: if that is within renew_before, each
        # of its hold jobs is "about to expire" from its first second and never usable.
        own = _script_time((cfg["presets"][p] or {}).get("script") if isinstance(cfg["presets"][p], dict) else None)
        if own is not None and own <= max(renew, MIN_HORIZON):
            return None, (f'fallback preset "{p}" asks for less time than "renew_before": its '
                          f'hold jobs would never count as usable')
    return {"preset": preset, "min_nodes": lo, "max_nodes": hi, "time": str(a.get("time") or ""),
            "renew_before": renew, "until": until, "active_within": active,
            "fallback_presets": fallback}, None


def _slurm_time(text):
    """A SLURM time limit in seconds — "minutes", "minutes:seconds", "h:m:s", "days-hours",
    "days-h:m", "days-h:m:s" — or None (UNLIMITED, anything else)."""
    text = str(text).strip().strip("\"'")
    m = re.fullmatch(r"(?:(\d+)-)?(\d+)(?::(\d+))?(?::(\d+))?", text)
    if not m:
        return None
    d, a, b, c = m.group(1), int(m.group(2)), m.group(3), m.group(4)
    if d is not None:                                   # days-hours[:minutes[:seconds]]
        return int(d) * 86400 + a * 3600 + int(b or 0) * 60 + int(c or 0)
    if c is not None:                                   # hours:minutes:seconds
        return a * 3600 + int(b) * 60 + int(c)
    return a * 60 + int(b or 0)                         # minutes[:seconds]


def _script_time(script):
    """The time limit a hold-job script asks for (#SBATCH --time / -t, anywhere on the
    line; the shortest if it says so twice), in seconds; None if it does not say or it
    cannot be read."""
    found = []
    try:
        with open(os.path.expanduser(script)) as f:
            for line in f:
                if not re.match(r"#SBATCH\s", line):
                    continue
                line = line.split(" #")[0]
                for m in re.finditer(r"(?:\s--time(?:=|\s+)|\s-t\s*)(\"[^\"]*\"|'[^']*'|\S+)", line):
                    t = _slurm_time(m.group(1))
                    if t is not None:
                        found.append(t)
    except (OSError, TypeError):
        return None
    return min(found) if found else None


def settings():
    return check_settings()[0]


def load_state():
    """The state, {} if there is none yet, None if the file exists and cannot be
    trusted — then nothing is submitted, for a lost state is a lost daily limit."""
    if not os.path.exists(STATE_FILE):
        return {"last_run": 0.0, "submitted": []}
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
        if not isinstance(s, dict):
            return None
        s["last_run"] = float(s.get("last_run") or 0)
        s["submitted"] = [float(t) for t in (s.get("submitted") or [])]
        return s
    except (OSError, ValueError, TypeError):
        return None


def save_state(state):
    tmp = STATE_FILE + f".{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def _left_secs(text):
    """squeue %L → seconds; -1 unlimited; None unknown."""
    text = (text or "").strip()
    if text.upper() in ("UNLIMITED", "INFINITE"):
        return -1
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d{2})", text)
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _epoch(text):
    """squeue %S / %V (local time, as this process reads it) → epoch; None for N/A."""
    try:
        return datetime.fromisoformat((text or "").strip()).timestamp()
    except ValueError:
        return None


def observe():
    """The hold jobs as SLURM sees them now: [{jid, state, node, left, start, queued_at, part}],
    or None if SLURM could not be asked. Only jobs whose stdout is under pool-logs/.
    `start` is when SLURM expects a queued one to start, None if it does not say."""
    out = hh._slurm(["squeue", "-h", "-u", os.environ.get("USER", ""), "-t", "R,PD",
                     "-o", "%i|%T|%L|%N|%S|%V|%P"])
    if out is None:
        return None
    jobs = []
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) < 4 or not parts[0].isdigit():
            continue
        info = hh._slurm(["scontrol", "show", "job", parts[0]])
        if info is None:
            return None                          # cannot tell what it is: do not guess
        m = re.search(r"^\s*StdOut=(\S+)", info, flags=re.M)
        if not m or not m.group(1).startswith(hh.POOL_LOG_DIR + os.sep):
            continue
        # A hold job without a GPU is not what min_nodes / max_nodes are about — but
        # only on SLURM's word: CPUs are named and a GPU nowhere (TRES, TresPerNode /
        # TresPerJob, Gres — not every cluster has GPUs in its TRES). Anything else counts.
        tres = re.search(r"^\s*(?:Alloc|Req)?TRES=(\S+)", info, flags=re.M)
        names_gpu = re.search(r"\b(?:\w*TRES|TresPer\w+|Gres)=\S*gpu", info, flags=re.I)
        if tres and "cpu=" in tres.group(1) and not names_gpu:
            continue
        jobs.append({"jid": parts[0], "state": parts[1].upper(), "node": parts[3],
                     "left": _left_secs(parts[2]),
                     "start": _epoch(parts[4]) if len(parts) > 4 else None,
                     "queued_at": _epoch(parts[5]) if len(parts) > 5 else None,
                     "part": parts[6].strip() if len(parts) > 6 else ""})
    return jobs


EVENTS_FILE   = os.path.join(HIVE_DIR, "events.jsonl")
QUEUE_FILE    = os.path.join(HIVE_DIR, "queue.json")
IGNORE_OWNERS = ("hive-selftest",)     # hive's own checks are not somebody using it
TAIL_BYTES    = 512 * 1024


def last_submit():
    """Epoch of the latest task submission, or None if there is none on record (or the
    record cannot be read: then nothing is assumed to have happened). Pending and
    running tasks count as of now — they are use, however long ago they were queued."""
    latest = None
    try:
        with open(QUEUE_FILE) as f:
            tasks = json.load(f).get("tasks", {})
        for t in tasks.values():
            if t.get("owner") in IGNORE_OWNERS:
                continue
            if t.get("state") in ("pending", "running"):
                return time.time()
            ts = t.get("submitted_ts")
            if isinstance(ts, (int, float)) and (latest is None or ts > latest):
                latest = float(ts)
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with open(EVENTS_FILE, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            lines = f.read().decode("utf-8", errors="replace").splitlines()[1:]
        for line in reversed(lines):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("event") == "submit" and e.get("owner") not in IGNORE_OWNERS \
                    and isinstance(e.get("t"), (int, float)):
                if latest is None or e["t"] > latest:
                    latest = float(e["t"])
                break
    except OSError:
        pass
    return latest


def horizon(cfg):
    """How far ahead the pool is planned: a hold job counts if it will be there then."""
    return max(cfg["renew_before"], MIN_HORIZON)


def on_its_way(job, cfg, now):
    """Is a queued hold job capacity? While it is too new for SLURM to have planned it,
    or SLURM expects it to start within the horizon. One SLURM says nothing about at all
    (no start, no submit time) counts: not knowing is never a reason to submit. A start
    in the past is a plan SLURM did not keep, and says nothing."""
    start, since = job.get("start"), job.get("queued_at")
    if start is not None and start < now:
        start = None
    if since is not None and 0 <= now - since < QUEUE_GRACE:
        return True
    if start is not None:
        return start - now <= horizon(cfg)
    return since is None


def covers(job, offer, now):
    """Does a queued hold job that is NOT on its way still stand in for a new one?
    `offer` is what SLURM says about a hold job submitted now, (start, partition). It
    does unless a new one would demonstrably be there sooner, which takes all of: SLURM
    named a start and a partition for the new one; this one is known to wait elsewhere
    (in the same partition it is ahead, whatever the estimate says — `%P` may be a list);
    and SLURM has no plan for this one that is still ahead of us and no later than the
    offer. Anything not known = it stands in."""
    if offer is None or offer[0] is None or not offer[1]:
        return True
    parts = [p for p in (job.get("part") or "").split(",") if p]
    if not parts or offer[1] in parts:
        return True
    start = job.get("start")
    return start is not None and now <= start <= offer[0]


# An offer no queued hold job stands in for: the most plan() can say (is SLURM worth asking?)
NOBODY_COVERS = (0.0, "\0nowhere")


def plan(cfg, jobs, unusable_nodes, submitted, now=None, offer=None):
    """How many hold jobs to submit now, and why: (n, text). `jobs` is observe()'s
    answer (None = SLURM could not be asked); `submitted` the epochs of autoscale's own
    earlier submissions; `offer` see covers(). Without an offer (SLURM was not asked, or
    did not say) every queued hold job counts as usable — figures and text as they
    always were."""
    now = now if now is not None else time.time()
    if jobs is None:
        return 0, "SLURM could not be asked for the hold jobs"
    usable = waiting = covered = 0
    for j in jobs:
        if j["state"] == "PENDING":
            if offer is None or on_its_way(j, cfg, now):
                usable += 1
            else:
                waiting += 1
                covered += 1 if covers(j, offer, now) else 0
        elif j["state"] == "RUNNING" and j["node"] not in unusable_nodes \
                and (j["left"] is None or j["left"] < 0 or j["left"] > cfg["renew_before"]):
            usable += 1
    total = len(jobs)
    lately = [t for t in submitted if now - t < 86400]
    figures = f"{usable} usable of {cfg['min_nodes']} wanted"
    if waiting:
        figures += f", {waiting} queued with no start in time"
    want = cfg["min_nodes"] - usable - covered
    if want <= 0:
        return 0, figures + (" — a new hold job would not be there sooner"
                             if usable < cfg["min_nodes"] else "")
    room = cfg["max_nodes"] - total
    if room <= 0:
        return 0, (f"{figures}, but {total} hold jobs exist (max_nodes {cfg['max_nodes']}): the "
                   f"unusable ones take the room — `hive nodes` shows them, `hive pool release` "
                   f"frees them" + ("; the queued ones count too, `scancel` those not wanted"
                                    if waiting else ""))
    if len(lately) >= MAX_PER_DAY:
        return 0, f"{len(lately)} hold jobs submitted in the last 24 h (limit {MAX_PER_DAY})"
    n = min(want, room, MAX_PER_RUN, MAX_PER_DAY - len(lately))
    return n, f"{figures}, {total} in total"


def start_estimate(preset, wall):
    """What SLURM says about a hold job of this preset submitted now: (start epoch,
    partition), (None, "") if it does not say both. Through `hive pool add --dry-run`: the
    same script, time and exclusions as the real thing — without them SLURM names a
    quarantined node, whose cards are always free, and says hours when it is days."""
    argv = [sys.executable or "python3", POOL_BIN, "add", preset, "--dry-run"]
    if wall:
        argv += ["--time", wall]
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=SUBMIT_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return None, ""
    said = (res.stdout or "") + (res.stderr or "")
    m = re.search(r"to start at (\S+)", said)
    start = _epoch(m.group(1)) if m and res.returncode == 0 else None
    part = re.search(r"in partition (\S+)", said)
    if start is None or not part:
        return None, ""
    return start, part.group(1)


def choose_preset(cfg, now=None):
    """Which preset the next hold jobs are submitted with: (preset, time, offer, text);
    `offer` is SLURM's answer for it (see covers), None when SLURM was not asked — which
    it is not without "fallback_presets". With them: the first that would start within
    the horizon, so the preferred partition wins whenever it is good enough. None in
    time: the one that starts soonest — but only if SLURM answered for every preset.
    Otherwise the configured one, with no offer: one failed question must not move the
    pool to another partition, in either direction."""
    now = now if now is not None else time.time()
    if not cfg.get("fallback_presets"):
        return cfg["preset"], cfg["time"], None, ""
    cands = [(cfg["preset"], cfg["time"])] + [(p, "") for p in cfg["fallback_presets"]]
    ests = [start_estimate(p, wall) for p, wall in cands]
    said = ", ".join(f"{p} " + ("start unknown" if e is None else
                                f"would start in {max(0.0, e - now) / 3600:.1f}h")
                     for (p, _), (e, _part) in zip(cands, ests))
    pick = next((i for i, (e, _p) in enumerate(ests) if e is not None and e - now <= horizon(cfg)), None)
    if pick is None:
        if any(e is None for e, _p in ests):
            return cands[0][0], cands[0][1], None, said
        pick = min((e, i) for i, (e, _p) in enumerate(ests) if e is not None)[1]
    return cands[pick][0], cands[pick][1], ests[pick], said


def plan_choice(cfg, jobs, unusable_nodes, submitted, now=None):
    """plan(), and with which preset: (n, text, preset, time). SLURM is asked about the
    presets only when there is something to submit at all. The scheduler and `hive pool
    autoscale` both decide through this."""
    now = now if now is not None else time.time()
    preset, wall = cfg["preset"], cfg["time"]
    if not cfg.get("fallback_presets"):
        n, why = plan(cfg, jobs, unusable_nodes, submitted, now)
        return n, why, preset, wall
    n, why = plan(cfg, jobs, unusable_nodes, submitted, now, offer=NOBODY_COVERS)
    if n > 0:
        preset, wall, offer, said = choose_preset(cfg, now)
        n, why = plan(cfg, jobs, unusable_nodes, submitted, now, offer=offer)
        why += f" [{preset}: {said}]"
    return n, why, preset, wall


def decide(unusable_nodes, now=None):
    """What a run would do, without doing it: (n, text, cfg, state, jobs). The preset to
    do it with is left in cfg["use"] = (preset, time)."""
    now = now if now is not None else time.time()
    cfg, off = check_settings()
    if cfg is None:
        return 0, f"off: {off}", None, None, None
    state = load_state()
    if state is None:
        return 0, f"{STATE_FILE} cannot be read — not submitting until it is repaired or removed", \
            cfg, None, None
    last = max(state["last_run"], _mem["last_run"])
    if now - last < EVERY_SECS:
        return 0, f"not due (next decision in {int(EVERY_SECS - (now - last))}s)", cfg, state, None
    if cfg.get("active_within"):
        seen = last_submit()
        if seen is None or now - seen > cfg["active_within"]:
            ago = "never" if seen is None else f"{(now - seen) / 3600:.0f}h ago"
            return 0, (f"idle: the last task was submitted {ago}, and the pool is only kept "
                       f"while hive was used in the last {cfg['active_within'] / 3600:g}h"), \
                cfg, state, []
    jobs = observe()
    submitted = sorted(set(state["submitted"]) | set(_mem["submitted"]))
    n, why, preset, wall = plan_choice(cfg, jobs, unusable_nodes, submitted, now)
    cfg["use"] = (preset, wall)
    return n, why, cfg, state, jobs


def run(unusable_nodes, log=None, now=None):
    """Decide and act. Returns (submitted, text). Asks SLURM and may run
    `hive pool add`: call it from a thread, not under queue.lock."""
    now = now if now is not None else time.time()
    n, why, cfg, state, jobs = decide(unusable_nodes, now)
    if cfg is None or state is None or why.startswith("not due"):
        return 0, why
    submitted = sorted(t for t in set(state["submitted"]) | set(_mem["submitted"]) if now - t < 86400)
    _mem["last_run"] = now
    state.update(last_run=now, last_decision=f"{n}: {why}", submitted=submitted + [now] * n)
    _mem["submitted"] = list(state["submitted"])
    try:
        save_state(state)              # BEFORE submitting: what cannot be recorded is not done
    except OSError as e:
        return 0, f"state cannot be written ({e}) — not submitting"
    if n <= 0:
        return 0, why
    before = len(jobs or [])
    preset, wall = cfg.get("use") or (cfg["preset"], cfg["time"])
    argv = [sys.executable or "python3", POOL_BIN, "add", preset, "--count", str(n)]
    if wall:
        argv += ["--time", wall]
    said, trouble = 0, ""
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=SUBMIT_TIMEOUT)
        said = (res.stdout or "").count("Submitted batch job")
        if res.returncode != 0 or said == 0:
            trouble = " — hive pool add: " + ((res.stderr or res.stdout or "").strip()[-200:] or "failed")
    except (subprocess.TimeoutExpired, OSError) as e:
        trouble = f" — hive pool add: {e}"
    # How many there really are now, whatever `hive pool add` said or did not get to say.
    after = observe()
    seen = max(0, len(after) - before) if after is not None else n
    done = max(said, seen) if (said or after is not None) else n
    # The n recorded above stay recorded if we cannot tell; otherwise exactly `done`.
    state["submitted"] = submitted + [now] * (done if after is not None else max(done, n))
    _mem["submitted"] = list(state["submitted"])
    try:
        save_state(state)
    except OSError:
        pass                           # the larger figure written before stands
    if log:
        log("Autoscale: submitted %d hold job(s) [%s] — %s%s", done, preset, why, trouble)
    return done, why + trouble
