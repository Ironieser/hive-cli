"""Locks and atomic JSON files in the shared ~/.hive, safe ACROSS nodes.

Why this exists: on this cluster /lustre is mounted with `localflock`, so flock() only
excludes processes on the SAME node. Agents run hive from many nodes and the scheduler
runs on one, so `queue.lock` excluded nothing between them. On 2026-11-02 00:47 a
`hive submit` on one node and the scheduler's cycle on another wrote `queue.json.tmp`
at the same time; the file renamed into place was the scheduler's queue followed by
the tail of the CLI's, and every reader saw an empty queue for eight hours.

`SharedLock(path)` keeps the flock on `path` (same-node waiters queue in the kernel)
and adds a lock that holds across nodes: the directory `path + ".d"`. mkdir is atomic
on the shared FS — Lustre's metadata server decides, whatever the client mount says.
The holder writes `owner` (host, pid, token) inside it and rewrites it every
RENEW_SECS from a thread, so a waiter can tell a dead holder from a slow one without
trusting another node's clock: an `owner` that has not changed for LEASE_SECS of the
WAITER's own monotonic clock is abandoned. Two faster ways to see it:
  * the holder is on this host and its pid is gone — while we hold the flock, a live
    holder on this host is impossible;
  * its own timestamp is older than ABANDONED_SECS, far beyond any clock skew.
An abandoned lock is broken by renaming the directory away (atomic: only one waiter
wins). The holder checks the lock is still its own before every write (`check()`), so
one that stalled past its lease never writes over the state of the one that broke it.

`write_json` writes through a host+pid-scoped temp file: two writers, even unlocked,
can no longer interleave into one file. `load_json_strict` raises on a file that
exists but does not parse; callers must never read such a file as "empty" — the next
save would have replaced 3,656 tasks with none and restarted task ids at 1.
"""
import fcntl
import json
import logging
import os
import shutil
import socket
import sys
import threading
import time
import uuid

LEASE_SECS = 60.0        # owner unchanged this long, by the waiter's clock = abandoned
RENEW_SECS = 10.0        # how often the holder rewrites `owner`
ABANDONED_SECS = 600.0   # owner's own timestamp older than this = abandoned at once
WAIT_NOTE_SECS = 30.0    # tell the user what we are waiting for after this long
BREAKER_STALE_SECS = 10.0  # a `.break` turn older than this belongs to a dead breaker

HOST = socket.gethostname()


class LockLost(RuntimeError):
    """The lock was broken while we held it (we stalled past the lease): nothing we
    computed under it may be written."""


class CorruptFile(RuntimeError):
    """A state file exists but is not valid JSON."""


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except (PermissionError, ValueError, TypeError, OverflowError):
        return True     # exists but not ours, or unreadable: do not call it dead


MISSING = "\0missing"    # _read2: the file does not exist (as opposed to unreadable)
_HELD = set()            # tokens of the locks this process holds right now


def _read2(path, tries=3):
    """The file's text, MISSING if it does not exist, None if it could not be read
    (after a few tries). A read error is no evidence of anything: treated as "lost",
    one used to abandon a cycle and leave the lock behind for a full lease."""
    for i in range(tries):
        try:
            with open(path) as f:
                return f.read()
        except FileNotFoundError:
            return MISSING
        except OSError:
            time.sleep(0.05 * (i + 1))
    return None


def _parse_owner(raw):
    if raw is None or raw is MISSING:
        return None
    try:
        o = json.loads(raw)
        return o if isinstance(o, dict) else None
    except (TypeError, ValueError):
        return None


class SharedLock:
    """Exclusive lock on a file in the shared HIVE_DIR, held across nodes.

    Not re-entrant (neither was the flock it replaces). `with SharedLock(p) as lk:` —
    call `lk.check()` right before writing anything the lock protects."""

    def __init__(self, path):
        self.path = path
        self.dir = path + ".d"
        self.owner = os.path.join(self.dir, "owner")
        self._fd = None
        self._dfd = None         # the lock directory WE created: a renewal after the
                                 # lock was broken lands in the broken one, never in
                                 # the next holder's
        self._token = None
        self._stop = None
        self._thread = None
        self._lost = False
        self._brk_seen = None

    # ── acquire / release ──────────────────────────────────────────────────────
    def __enter__(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self._fd = open(self.path, "a")
        fcntl.flock(self._fd, fcntl.LOCK_EX)
        try:
            self._acquire_dir()
        except BaseException:
            self._unflock()
            raise
        self._lost = False
        self._stop = threading.Event()
        try:
            self._thread = threading.Thread(target=self._renew_loop, name="lock-renew",
                                            daemon=True)
            self._thread.start()
        except BaseException:
            self._thread = None
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        try:
            if self._stop is not None:
                self._stop.set()
            if self._thread is not None:
                self._thread.join(timeout=5)
            self._release_dir()
        finally:
            if self._dfd is not None:
                os.close(self._dfd)
                self._dfd = None
            self._unflock()
        return False

    def _unflock(self):
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                self._fd.close()
                self._fd = None

    def _write_owner(self, n):
        rec = {"host": HOST, "pid": os.getpid(), "token": self._token, "n": n,
               "t": time.time()}
        tmp = f"owner.{HOST}.{os.getpid()}.tmp"
        dfd = self._dfd
        with open(tmp, "w", opener=lambda p, fl: os.open(p, fl, 0o644, dir_fd=dfd)) as f:
            json.dump(rec, f)
        os.replace(tmp, "owner", src_dir_fd=dfd, dst_dir_fd=dfd)

    def _acquire_dir(self):
        self._token = f"{HOST}:{os.getpid()}:{uuid.uuid4().hex}"
        last_raw, seen = object(), time.monotonic()
        started, noted, delay = time.monotonic(), False, 0.02
        while True:
            try:
                os.mkdir(self.dir)
            except FileExistsError:
                pass
            except FileNotFoundError:
                os.makedirs(os.path.dirname(self.dir) or ".", exist_ok=True)
                continue
            else:
                try:
                    self._dfd = os.open(self.dir, os.O_RDONLY | os.O_DIRECTORY)
                    self._write_owner(0)
                except BaseException:
                    if self._dfd is not None:
                        os.close(self._dfd)
                        self._dfd = None
                    shutil.rmtree(self.dir, ignore_errors=True)
                    raise
                _HELD.add(self._token)
                return
            now = time.monotonic()          # BEFORE the read: a stall after it must
            raw = _read2(self.owner)        # not count as time the owner stood still
            # raw None = could not be read. A moment of that is no evidence; an owner
            # unreadable for a whole lease is (EACCES/ESTALE would else hang every
            # waiter for good), so it is tracked like any other unchanging content.
            if raw != last_raw:
                last_raw, seen = raw, now
            o = _parse_owner(raw)
            why = None
            if now - seen >= LEASE_SECS:
                why = f"unchanged for {int(now - seen)}s"
            elif o and o.get("host") == HOST and not _pid_alive(o.get("pid")):
                why = "its process is gone"
            elif o and o.get("host") == HOST and o.get("pid") == os.getpid() \
                    and o.get("token") not in _HELD:
                why = "left behind by this process"
            elif o and isinstance(o.get("t"), (int, float)) \
                    and time.time() - o["t"] > ABANDONED_SECS:
                why = f"last renewed {int(time.time() - o['t'])}s ago"
            if why:
                self._break(raw, o, why)
                last_raw, seen, delay = object(), time.monotonic(), 0.02
                continue
            if not noted and now - started > WAIT_NOTE_SECS:
                noted = True
                who = f"{o.get('host')} pid {o.get('pid')}" if o else "a process starting up"
                msg = f"hive: waiting for {os.path.basename(self.path)} (held by {who})"
                logging.warning(msg)
                if not logging.getLogger().handlers:
                    print(msg, file=sys.stderr)
            time.sleep(delay)
            delay = min(delay * 1.5, 0.25)

    def _break(self, raw, o, why):
        """Move an abandoned lock out of the way. Breakers take turns (`.break`
        directory), and each looks again under that turn: a lock that was renewed,
        released or already broken and taken anew since we judged it is left alone.
        Without the turn, two waiters that judged the same dead lock could both get in:
        the slower one's rename moved the faster one's fresh lock away."""
        brk = self.dir + ".break"
        try:
            os.mkdir(brk)
        except FileExistsError:
            self._clear_stale_breaker(brk)
            return
        except OSError as e:
            logging.warning("could not break lock %s: %s", self.dir, e)
            time.sleep(0.5)
            return
        try:
            if _read2(self.owner) != raw:
                return
            grave = f"{self.dir}.stale.{HOST}.{os.getpid()}.{uuid.uuid4().hex[:8]}"
            try:
                os.rename(self.dir, grave)
            except FileNotFoundError:
                return
            except OSError as e:
                logging.warning("could not break lock %s: %s", self.dir, e)
                time.sleep(0.5)
                return
            who = f"{o.get('host')}:{o.get('pid')}" if o else "unknown"
            if _read2(os.path.join(grave, "owner")) != raw:
                # Renewed in the instant between our look and the rename: its holder
                # finds out at its next check() and writes nothing.
                logging.warning("broke lock %s as it was renewed (was %s)", self.dir, who)
            else:
                logging.warning("broke abandoned lock %s held by %s (%s)",
                                self.dir, who, why)
            shutil.rmtree(grave, ignore_errors=True)
        finally:
            try:
                os.rmdir(brk)
            except OSError:
                pass

    def _clear_stale_breaker(self, brk):
        """A breaker takes milliseconds; a `.break` that stays BREAKER_STALE_SECS (by
        our clock) belongs to one that died in between."""
        try:
            st = os.stat(brk)
        except OSError:
            self._brk_seen = None
            return
        ident, now = (st.st_ino, st.st_mtime_ns), time.monotonic()
        if self._brk_seen is None or self._brk_seen[0] != ident:
            self._brk_seen = (ident, now)       # a turn we have not timed yet
        elif now - self._brk_seen[1] > BREAKER_STALE_SECS:
            self._brk_seen = None
            try:
                os.rmdir(brk)
            except OSError:
                pass

    def _state(self, tries=3):
        """'mine', 'other', 'gone' (no owner where ours was: broken) or 'unknown'
        (could not read it — not evidence that we lost it)."""
        raw = _read2(self.owner, tries)
        if raw is None:
            return "unknown"
        if raw is MISSING:
            return "gone"
        o = _parse_owner(raw)
        if o is None:
            return "unknown"
        return "mine" if o.get("token") == self._token else "other"

    def _release_dir(self):
        _HELD.discard(self._token)
        if self._lost:
            return
        st = self._state(tries=6)
        if st != "mine":
            if st == "unknown":     # left behind; the next waiter on this host breaks
                logging.warning("could not confirm lock %s on release; left to expire",
                                self.dir)
            return
        grave = f"{self.dir}.rel.{HOST}.{os.getpid()}.{uuid.uuid4().hex[:8]}"
        try:
            os.rename(self.dir, grave)
        except OSError:
            return
        o = _parse_owner(_read2(os.path.join(grave, "owner")))
        if o and o.get("token") != self._token:
            # We stalled past the lease between the look and the rename and moved the
            # NEXT holder's lock: give it back (if nobody has taken the name since).
            logging.error("release of %s moved another holder's lock; restoring it",
                          self.dir)
            if not os.path.exists(self.dir):
                try:
                    os.rename(grave, self.dir)
                    return
                except OSError:
                    pass
        shutil.rmtree(grave, ignore_errors=True)

    def _renew_loop(self):
        n = 0
        while not self._stop.wait(RENEW_SECS):
            try:
                st = self._state()
                if st in ("other", "gone"):
                    self._lost = True
                    logging.error("lock %s was taken from this process", self.dir)
                    return
                n += 1
                self._write_owner(n)    # into OUR directory (dir fd), whatever st says
            except OSError:
                pass        # one missed renewal is far from the lease; try again

    # ── for writers ────────────────────────────────────────────────────────────
    def check(self):
        """Raise LockLost unless this process still holds the lock."""
        if not self._lost:
            for i in range(4):
                st = self._state()
                if st == "mine":
                    return
                if st in ("other", "gone"):
                    self._lost = True
                    break
                time.sleep(0.2 * (i + 1))
        raise LockLost(f"{os.path.basename(self.path)} is no longer held by this "
                       f"process (it stalled past the {int(LEASE_SECS)}s lease, or the "
                       "lock could not be read); nothing written")


def write_json(path, data, indent=None, lock=None):
    """Atomically replace `path` with `data`. The temp file is named for this host and
    process, so concurrent writers can never produce a mix of both. With `lock`, the
    lock is verified just before the rename."""
    tmp = f"{path}.{HOST}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(data, f, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        if lock is not None:
            lock.check()
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def refuse_if_corrupt(path):
    """Raise CorruptFile if `path` exists and does not parse. For files whose readers
    fall back to "empty" (node_health.json, pool_excludes.json): a writer that read
    that fallback must not save it over the real, damaged state."""
    raw = _read2(path)
    if raw is MISSING:
        return
    if raw is None:
        raise CorruptFile(f"{path} could not be read; not overwritten")
    try:
        json.loads(raw)
    except ValueError as e:
        raise CorruptFile(f"{path} is not valid JSON ({e}); hive will not write to it "
                          "until it is repaired") from None


def load_json_strict(path, default):
    """`default` (a fresh copy) if `path` does not exist; its content if it parses;
    CorruptFile otherwise. Never a silent "empty" for a file that is there."""
    try:
        with open(path) as f:
            raw = f.read()
    except FileNotFoundError:
        return json.loads(json.dumps(default))
    try:
        return json.loads(raw)
    except ValueError as e:
        raise CorruptFile(f"{path} is not valid JSON ({e}); hive will not write to it "
                          "until it is repaired") from None
