"""The enforcement loop run by kidtime.service."""
from __future__ import annotations

import logging
import math
import os
import signal
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set, Tuple

from .config import Config, ConfigError, load_config
from .logind import Logind, LoginctlError, Session
from .notify import Notifier
from .policy import compute_remaining
from .safety import Account, UserDB, check_target
from .state import StateStore, UserState

log = logging.getLogger("kidtime")

# Never count more than this many poll intervals per tick (suspend, stalls, clock jumps).
MAX_TICK_FACTOR = 3
# A warning fires again only once remaining time is this far above its threshold
# (i.e. after `kidtime extend`), so ordinary jitter cannot repeat it.
REARM_MARGIN = 60
# How often dry-run mode repeats "would terminate" while a user stays logged in.
DRY_RUN_REPEAT = 300


class Daemon:
    def __init__(self, config: Config, logind: Logind, notifier: Notifier, userdb: UserDB,
                 store: Optional[StateStore] = None, dry_run: bool = False,
                 check_perms: bool = True):
        self.config = config
        self.logind = logind
        self.notifier = notifier
        self.userdb = userdb
        self.store = store or StateStore(config.state_dir)
        self.force_dry_run = dry_run
        self.check_perms = check_perms
        self._last_mono: Optional[float] = None
        self._reported: Set[Tuple[str, str]] = set()
        self._config_mtime = self._mtime()
        self._reload_requested = False
        self._stopping = False
        self._wake = threading.Event()

    @property
    def dry_run(self) -> bool:
        return self.force_dry_run or self.config.dry_run

    # -- main loop ---------------------------------------------------------

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self._on_stop)
        signal.signal(signal.SIGINT, self._on_stop)
        signal.signal(signal.SIGHUP, self._on_reload)
        self._log_startup()
        while not self._stopping:
            self._maybe_reload()
            try:
                self.tick()
            except Exception:
                log.exception("tick failed")
            self._wake.wait(self.config.poll_seconds)
            self._wake.clear()
        log.info("stopping")

    def _on_stop(self, signum, frame) -> None:
        self._stopping = True
        self._wake.set()

    def _on_reload(self, signum, frame) -> None:
        self._reload_requested = True
        self._wake.set()

    def _mtime(self) -> Optional[float]:
        try:
            return os.stat(self.config.path).st_mtime if self.config.path else None
        except OSError:
            return None

    def _maybe_reload(self) -> None:
        mtime = self._mtime()
        if not self._reload_requested and mtime == self._config_mtime:
            return
        self._reload_requested = False
        self._config_mtime = mtime
        try:
            new = load_config(self.config.path, check_perms=self.check_perms)
        except ConfigError as e:
            log.error("config reload failed, keeping previous config: %s", e)
            return
        if new.state_dir != self.config.state_dir:
            self.store = StateStore(new.state_dir)
        self.config = new
        self._reported.clear()
        log.info("config reloaded")
        self._log_startup()

    def _log_startup(self) -> None:
        log.info("kidtime managing %d user(s), poll every %ds%s", len(self.config.users),
                 self.config.poll_seconds, " [DRY RUN]" if self.dry_run else "")
        for name in self.config.users:
            account, reason = check_target(name, self.config, self.userdb)
            if account is None:
                self._report_once(name, reason)

    def _report_once(self, name: str, reason: str) -> None:
        if (name, reason) not in self._reported:
            self._reported.add((name, reason))
            log.warning("ignoring user %s: %s", name, reason)

    # -- one polling step --------------------------------------------------

    def tick(self, now: Optional[datetime] = None, mono: Optional[float] = None) -> None:
        now = now or datetime.now()
        mono = time.monotonic() if mono is None else mono
        if self._last_mono is None:
            delta = 0.0
        else:
            delta = max(0.0, min(mono - self._last_mono,
                                 self.config.poll_seconds * MAX_TICK_FACTOR))
        self._last_mono = mono

        try:
            sessions = self.logind.sessions()
        except LoginctlError as e:
            log.error("cannot list sessions: %s", e)
            return
        by_user: Dict[str, List[Session]] = {}
        for s in sessions:
            if s.counts(self.config.count_sessions):
                by_user.setdefault(s.name, []).append(s)

        with self.store.transaction(now.date()) as state:
            for name, policy in self.config.users.items():
                account, reason = check_target(name, self.config, self.userdb)
                if account is None:
                    self._report_once(name, reason)
                    continue
                mine = [s for s in by_user.get(name, []) if s.uid == account.uid]
                self._handle_user(account, policy, state.user(name), mine, delta, now)

    def _handle_user(self, account: Account, policy, u: UserState, sessions: List[Session],
                     delta: float, now: datetime) -> None:
        if not sessions:
            u.kick_at = None
            return
        u.used_seconds += delta
        rem = compute_remaining(policy, u, now)
        if rem.seconds is None:
            u.warned, u.kick_at = [], None
            return
        ts = now.timestamp()

        if rem.seconds > 0:
            u.kick_at = None
            self._warn(account, u, sessions, rem.seconds, rem.reason, now)
            return

        if u.kick_at is None:
            # Already warned: terminate at expiry. Otherwise (e.g. logged in outside
            # allowed hours) give a short grace period so the message can be read.
            grace = 0 if u.warned else self.config.grace_seconds
            u.kick_at = ts + grace
            if grace:
                self._notify(account, sessions, "Time is up",
                             f"{rem.reason.capitalize()}. You will be logged out in "
                             f"{grace} seconds - save your work now.")
        if ts >= u.kick_at:
            if self._terminate(account, rem.reason):
                u.warned, u.kick_at = [], None
                if self.dry_run:
                    u.kick_at = ts + DRY_RUN_REPEAT

    def _warn(self, account: Account, u: UserState, sessions: List[Session],
              seconds: float, reason: str, now: datetime) -> None:
        u.warned = [t for t in u.warned if seconds <= t * 60 + REARM_MARGIN]
        due = [t for t in self.config.warn_minutes if seconds <= t * 60]
        new = [t for t in due if t not in u.warned]
        if not new:
            return
        minutes = max(1, math.ceil(seconds / 60))
        at = (now + timedelta(seconds=seconds)).strftime("%H:%M")
        self._notify(account, sessions,
                     f"{minutes} minute{'s' if minutes != 1 else ''} left",
                     f"{reason.capitalize()} - you will be logged out at {at}. Save your work.")
        u.warned = sorted(set(u.warned) | set(due), reverse=True)

    # -- side effects (suppressed in dry-run mode) -------------------------

    def _notify(self, account: Account, sessions: List[Session], title: str, body: str) -> None:
        if self.dry_run:
            log.info("DRY-RUN: would notify %s: %s - %s", account.name, title, body)
            return
        log.info("notifying %s: %s - %s", account.name, title, body)
        try:
            self.notifier.notify(account, sessions, title, body)
        except Exception:
            log.exception("notification to %s failed", account.name)

    def _terminate(self, account: Account, reason: str) -> bool:
        # Last line of defence before the one irreversible action: re-check everything.
        fresh, why = check_target(account.name, self.config, self.userdb)
        if fresh is None or fresh.uid != account.uid:
            log.error("refusing to terminate %s: %s", account.name, why or "UID changed")
            return False
        if self.dry_run:
            log.warning("DRY-RUN: would terminate all sessions of %s (%s)", account.name, reason)
            return True
        try:
            self.logind.terminate_user(account.name)
        except LoginctlError as e:
            log.error("failed to terminate %s, will retry: %s", account.name, e)
            return False
        log.warning("terminated all sessions of %s (%s)", account.name, reason)
        return True
