"""The enforcement loop run by kidtime.service."""
from __future__ import annotations

import logging
import math
import os
import signal
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set, Tuple

from .config import Config, ConfigError, load_config
from .logind import Logind, LoginctlError, Session
from .notify import GRAPHICAL_TYPES, Notifier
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
# After a logout, how long to keep checking that the seat shows a login screen.
SEAT_WATCH_SECONDS = 180
# How long a seat may sit with no login screen and nobody on it before the display
# manager is restarted.
DM_RESTART_AFTER = 30


@dataclass
class SeatWatch:
    """A seat on which kidtime logged someone out, to be checked for a login screen."""
    uid: int
    started: float
    gone_at: Optional[float] = None  # when the user's sessions on the seat had all gone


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
        self._seat_watches: Dict[str, SeatWatch] = {}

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
        self._check_seats(sessions, now.timestamp())

    def _handle_user(self, account: Account, policy, u: UserState, sessions: List[Session],
                     delta: float, now: datetime) -> None:
        if not sessions:
            u.kick_at = u.logout_requested_at = None
            return
        u.used_seconds += delta
        rem = compute_remaining(policy, u, now)
        if rem.seconds is None:
            u.warned, u.kick_at, u.logout_requested_at = [], None, None
            return
        ts = now.timestamp()

        if rem.seconds > 0:
            u.kick_at = u.logout_requested_at = None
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
        if ts < u.kick_at:
            return
        # First ask the desktop to log out as if the user had chosen to, which lets
        # the display manager return to the login screen normally. Force it only if
        # the session is still there logout_timeout seconds later.
        if u.logout_requested_at is None and self.config.logout_timeout > 0:
            if self._request_logout(account, sessions, rem.reason):
                u.logout_requested_at = ts
                u.kick_at = ts + self.config.logout_timeout
                u.warned = []
                self._watch_seats(account, sessions, ts)
                return
        if self._terminate(account, rem.reason):
            self._watch_seats(account, sessions, ts)
            u.warned, u.kick_at, u.logout_requested_at = [], None, None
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

    def _request_logout(self, account: Account, sessions: List[Session], reason: str) -> bool:
        fresh, why = check_target(account.name, self.config, self.userdb)
        if fresh is None or fresh.uid != account.uid:
            return False  # _terminate will log and refuse
        if self.dry_run:
            if any(s.type in GRAPHICAL_TYPES for s in sessions):
                log.warning("DRY-RUN: would ask %s's desktop to log out (%s)", account.name, reason)
                return True
            return False
        try:
            ok = self.notifier.request_logout(account, sessions)
        except Exception:
            log.exception("logout request for %s failed", account.name)
            return False
        if ok:
            log.warning("asked %s's desktop to log out (%s); forcing in %ds if still there",
                        account.name, reason, self.config.logout_timeout)
        return ok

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

    # -- getting the login screen back after a logout -----------------------

    def _watch_seats(self, account: Account, sessions: List[Session], ts: float) -> None:
        if self.dry_run or not self.config.recover_login_screen:
            return
        for s in sessions:
            if s.seat and s.type in GRAPHICAL_TYPES:
                w = self._seat_watches.get(s.seat)
                if w is None or w.uid != account.uid:
                    self._seat_watches[s.seat] = SeatWatch(account.uid, ts)

    def _check_seats(self, sessions: List[Session], ts: float) -> None:
        """Make sure seats we logged someone out of end up showing something usable.

        Killing a desktop session can leave the screen on the dead session's VT (a
        black screen), or the display manager may fail to bring its greeter back.
        """
        if not self.config.recover_login_screen:
            self._seat_watches.clear()
        for seat, w in list(self._seat_watches.items()):
            if ts > w.started + self.config.logout_timeout + SEAT_WATCH_SECONDS:
                log.info("seat %s: stopped watching for the login screen", seat)
                del self._seat_watches[seat]
                continue
            here = [s for s in sessions if s.seat == seat and s.state != "closing"]
            if any(s.uid == w.uid for s in here):
                continue  # still logging out
            if w.gone_at is None:
                w.gone_at = ts
            try:
                active = self.logind.active_session(seat)
            except LoginctlError as e:
                log.error("seat %s: %s", seat, e)
                continue
            if active and any(s.id == active for s in here):
                log.info("seat %s: session %s is in the foreground after logout", seat, active)
                del self._seat_watches[seat]
                continue
            # Nothing usable in front: switch to the login screen, or failing that to
            # another user's (locked) session on this seat.
            target = (next((s for s in here if s.session_class == "greeter"), None)
                      or next((s for s in here if s.session_class.startswith("user")), None))
            try:
                if target is not None:
                    log.warning("seat %s: nothing in the foreground after logout; "
                                "switching to %s session %s", seat, target.session_class,
                                target.id)
                    self.logind.activate(target.id)
                elif ts - w.gone_at >= DM_RESTART_AFTER:
                    log.warning("seat %s: no login screen %ds after logout and nobody else "
                                "on the seat; restarting the display manager",
                                seat, int(ts - w.gone_at))
                    self.logind.restart_display_manager()
                else:
                    continue  # give the display manager time to start its greeter
            except LoginctlError as e:
                log.error("seat %s: recovery failed, will retry: %s", seat, e)
                continue
            del self._seat_watches[seat]
