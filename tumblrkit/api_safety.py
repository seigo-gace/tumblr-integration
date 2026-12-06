"""Persistent, fail-closed limits for deliberate Tumblr read operations.

Local safety thresholds are deliberately below provider quotas; not a ban guarantee.
The same SQLite file must be shared by all read adapter processes on Gserver.
"""
from pathlib import Path
from contextlib import closing
import os
import stat
import sqlite3
import time

class TumblrBudgetCooldown(ValueError):
    """Only a local preflight gap; no request has been issued."""
    def __init__(self, seconds):
        super().__init__("tumblr_budget_cooldown")
        self.retry_after_seconds=seconds


class TumblrBudgetWait(ValueError):
    """Known next local reservation time; no provider request was sent."""
    def __init__(self,code,seconds):
        super().__init__(code)
        self.retry_after_seconds=seconds


class TumblrReadBudget:
    # One intentional read fetches owner identity plus posts (2 API calls).
    MAX_HOURLY_CALLS = 12
    MAX_DAILY_CALLS = 30
    MIN_OPERATION_GAP = 60
    LIMIT_PAUSE_SECONDS = 24 * 60 * 60

    def __init__(self, path, clock=None):
        self.path = Path(path)
        self.clock = clock or time.time

    def _open(self):
        folder = self.path.parent
        if (folder.is_symlink() or not folder.is_dir() or
                folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077):
            raise ValueError("tumblr_budget_directory_unsafe")
        if self.path.is_symlink():
            raise ValueError("tumblr_budget_symlink")
        if not self.path.exists():
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                             getattr(os, "O_NOFOLLOW", 0), 0o600)
                os.close(fd)
            except FileExistsError:
                pass
        info = self.path.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077):
            raise ValueError("tumblr_budget_file_unsafe")
        return sqlite3.connect(self.path, timeout=3, isolation_level=None)

    def reserve(self, calls=2):
        # Owner-approved one-shot engagements can require source preflight,
        # a single write and an independent readback: reserve all three
        # attempts atomically before any provider call. A community UUID
        # operation adds one identity lookup; hourly/daily caps are unchanged.
        if type(calls) is not int or calls not in (1, 2, 3, 4):
            raise ValueError("tumblr_read_cost_mismatch")
        now = int(self.clock())
        hour, day = now // 3600, now // 86400
        try:
            with closing(self._open()) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS tumblr_api_read_budget "
                           "(period TEXT NOT NULL, bucket INTEGER NOT NULL, calls INTEGER NOT NULL, "
                           "PRIMARY KEY(period,bucket))")
                db.execute("CREATE TABLE IF NOT EXISTS tumblr_api_read_control "
                           "(id INTEGER PRIMARY KEY CHECK(id=1), last_attempt INTEGER NOT NULL, "
                           "blocked_until INTEGER NOT NULL)")
                last = db.execute("SELECT last_attempt,blocked_until FROM tumblr_api_read_control WHERE id=1").fetchone()
                if last and now < last[1]:
                    raise TumblrBudgetWait("tumblr_budget_cooldown",last[1]-now)
                if last and now-last[0] < self.MIN_OPERATION_GAP:
                    delay=last[0]+self.MIN_OPERATION_GAP-now
                    if 1<=delay<=self.MIN_OPERATION_GAP:
                        raise TumblrBudgetCooldown(delay)
                    raise ValueError("tumblr_budget_cooldown")
                wait_until=0
                for period,bucket,max_calls in (("hour",hour,self.MAX_HOURLY_CALLS),
                                                ("day",day,self.MAX_DAILY_CALLS)):
                    row = db.execute("SELECT calls FROM tumblr_api_read_budget WHERE period=? AND bucket=?",
                                     (period,bucket)).fetchone()
                    if (row[0] if row else 0)+calls > max_calls:
                        wait_until=max(wait_until,(bucket+1)*(3600 if period=="hour" else 86400))
                if wait_until:
                    raise TumblrBudgetWait("tumblr_budget_exhausted",wait_until-now)
                for period,bucket in (("hour",hour),("day",day)):
                    db.execute("INSERT INTO tumblr_api_read_budget(period,bucket,calls) VALUES(?,?,?) "
                               "ON CONFLICT(period,bucket) DO UPDATE SET calls=calls+excluded.calls",
                               (period,bucket,calls))
                db.execute("INSERT INTO tumblr_api_read_control(id,last_attempt,blocked_until) VALUES(1,?,0) "
                           "ON CONFLICT(id) DO UPDATE SET last_attempt=excluded.last_attempt", (now,))
                db.execute("COMMIT")
        except (sqlite3.Error, OSError) as exc:
            raise ValueError("tumblr_budget_unavailable") from None

    def pause_after_limit(self):
        now = int(self.clock())
        try:
            with self._open() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS tumblr_api_read_control "
                           "(id INTEGER PRIMARY KEY CHECK(id=1), last_attempt INTEGER NOT NULL, "
                           "blocked_until INTEGER NOT NULL)")
                db.execute("INSERT INTO tumblr_api_read_control(id,last_attempt,blocked_until) VALUES(1,?,?) "
                           "ON CONFLICT(id) DO UPDATE SET blocked_until=MAX(blocked_until,excluded.blocked_until)",
                           (now,now+self.LIMIT_PAUSE_SECONDS))
                db.execute("COMMIT")
        except (sqlite3.Error, OSError):
            raise ValueError("tumblr_budget_unavailable") from None
