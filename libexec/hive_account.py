"""hive_account — which SLURM account new hold jobs are charged to.

    "accounts": ["chenchen", "ai"]          # pool_config.json, in order of preference

(`"account": "x"` alone means ["x"]; neither = no --account, SLURM's default.)

Each account has an allocation (GrpTRESMins) that a non-admin cannot read the total of,
so the only evidence that one is used up is SLURM's: a queued job of the user charged to
it waits with a reason like AssocGrpGRESMinutes / AssocGrpCPUMinutesLimit /
AssocGrpBillingMinutes. Seen on ANY of the user's queued jobs, the account is "spent"
for the rest of the month (usage is reset monthly: PriorityUsageResetPeriod=MONTHLY on
Newton), and:

  * `hive pool add` (so autoscale too) and the health canary use the first account of
    the list that is not spent; all spent = the last one;
  * a queued HOLD job (stdout under pool-logs/) waiting on a spent account is cancelled
    when another account is left — it never started, and Newton's job_submit plugin
    refuses `scontrol update Account=` ("Changing resource requests is not permitted").
    A queued hold job that waits for nothing would also stand in for the new one
    autoscale submits instead (hive_autoscale.covers). The user's other jobs are only
    read, never touched.
"""

import json
import os
import re
import subprocess
import time

HIVE_DIR     = os.environ.get("HIVE_DIR", os.path.expanduser("~/.hive"))
STATE_FILE   = os.path.join(HIVE_DIR, "account_state.json")
POOL_LOG_DIR = os.path.join(HIVE_DIR, "pool-logs")
SLURM_CMD_TIMEOUT = 15

# Allocation used up: AssocGrp<TRES>Minutes[Limit]. Not the RunMinutes ones — those cap
# what runs at once and clear by themselves.
SPENT_RE = re.compile(r"^AssocGrp(?!\w*RunMin)\w*Minutes")


def _slurm(argv):
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=SLURM_CMD_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return out.stdout if out.returncode == 0 else None


def _month(now=None):
    return time.strftime("%Y-%m", time.localtime(now if now is not None else time.time()))


def configured():
    """The accounts of pool_config.json, in order; [] if none is set."""
    try:
        with open(os.path.join(HIVE_DIR, "pool_config.json")) as f:
            cfg = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(cfg, dict):
        return []
    accs = cfg.get("accounts")
    if not isinstance(accs, list):
        accs = [cfg.get("account")]
    seen = []
    for a in accs:
        if isinstance(a, str) and a.strip() and a.strip() not in seen:
            seen.append(a.strip())
    return seen


def load_state():
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
        return s if isinstance(s, dict) and isinstance(s.get("spent"), dict) else {"spent": {}}
    except (OSError, ValueError):
        return {"spent": {}}


def spent(now=None):
    """The accounts seen used up this month."""
    month = _month(now)
    return {a for a, m in load_state()["spent"].items() if m == month}


def mark_spent(accounts, now=None):
    s = load_state()
    month = _month(now)
    s["spent"] = {a: m for a, m in s["spent"].items() if m == month}
    for a in accounts:
        s["spent"][a] = month
    tmp = STATE_FILE + f".{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(s, f)
    os.replace(tmp, STATE_FILE)


def current(now=None):
    """The account a new hold job is charged to, or None (pass no --account)."""
    accs = configured()
    if not accs:
        return None
    gone = spent(now)
    return next((a for a in accs if a not in gone), accs[-1])


def _is_hold_job(jid):
    info = _slurm(["scontrol", "show", "job", jid])
    if not info:
        return False
    m = re.search(r"^\s*StdOut=(\S+)", info, flags=re.M)
    return bool(m and m.group(1).startswith(POOL_LOG_DIR + os.sep))


def sync(now=None):
    """Mark the accounts SLURM says are used up; cancel queued hold jobs waiting on one
    when another account is left. Returns {"spent": [newly spent], "cancelled":
    {jid: account}}, or None if SLURM could not be asked."""
    accs = configured()
    if not accs:
        return {"spent": [], "cancelled": {}}
    out = _slurm(["squeue", "-h", "-u", os.environ.get("USER", ""), "-t", "PD",
                  "-o", "%i|%a|%r"])
    if out is None:
        return None
    stuck = []
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) == 3 and parts[0].isdigit() and parts[1] in accs \
                and SPENT_RE.match(parts[2].strip()):
            stuck.append((parts[0], parts[1]))
    before = spent(now)
    new = sorted({a for _, a in stuck} - before)
    if new:
        mark_spent(new, now)
    target = current(now)
    cancelled = {}
    for jid, acct in stuck:
        if acct == target or not _is_hold_job(jid):
            continue
        if _slurm(["scancel", jid]) is not None:
            cancelled[jid] = acct
    return {"spent": new, "cancelled": cancelled}
