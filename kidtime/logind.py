"""Thin wrapper around the loginctl command line tool."""
from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass
from typing import Dict, List, Optional

log = logging.getLogger(__name__)

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
PROPERTIES = ("Id", "Name", "User", "State", "Class", "Type", "Remote", "Active", "TTY", "Display",
              "Seat")


class LoginctlError(Exception):
    pass


@dataclass
class Session:
    id: str
    name: str
    uid: int
    state: str  # online / active / closing
    session_class: str  # user, greeter, lock-screen, manager, background, ...
    type: str  # x11, wayland, tty, unspecified, ...
    remote: bool
    active: bool
    tty: str
    display: str
    seat: str = ""

    @classmethod
    def from_props(cls, p: Dict[str, str]) -> "Session":
        try:
            uid = int(p.get("User", ""))
        except ValueError:
            uid = -1
        return cls(
            id=p.get("Id", ""),
            name=p.get("Name", ""),
            uid=uid,
            state=p.get("State", ""),
            session_class=p.get("Class", ""),
            type=p.get("Type", ""),
            remote=p.get("Remote") == "yes",
            active=p.get("Active") == "yes",
            tty=p.get("TTY", ""),
            display=p.get("Display", ""),
            seat=p.get("Seat", ""),
        )

    def counts(self, mode: str = "any") -> bool:
        """Whether this session uses up the user's time.

        Only real login sessions count: systemd >= 256 also lists a "manager"
        session for every user@.service, and greeters/lock screens are excluded.
        """
        if not self.session_class.startswith("user"):
            return False
        if mode == "active":
            return self.active
        return self.state in ("active", "online")


class Logind:
    def __init__(self, binary: str = "loginctl", timeout: float = 15,
                 systemctl: str = "systemctl"):
        self.binary = binary
        self.timeout = timeout
        self.systemctl = systemctl

    def _run(self, *args: str, binary: Optional[str] = None) -> str:
        cmd = [binary or self.binary, "--no-pager", *args]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise LoginctlError(f"{' '.join(cmd)}: {e}") from None
        if p.returncode != 0:
            raise LoginctlError(f"{' '.join(cmd)}: {p.stderr.strip() or 'exit ' + str(p.returncode)}")
        return p.stdout

    def session_ids(self) -> List[str]:
        out = self._run("list-sessions", "--no-legend")
        ids = []
        for line in out.splitlines():
            fields = line.split()
            if fields and SESSION_ID_RE.match(fields[0]):
                ids.append(fields[0])
        return ids

    def show_session(self, session_id: str) -> Optional[Session]:
        args = ["show-session", session_id]
        for prop in PROPERTIES:
            args += ["-p", prop]
        try:
            out = self._run(*args)
        except LoginctlError as e:
            # Sessions can disappear between list-sessions and show-session.
            log.debug("skipping session %s: %s", session_id, e)
            return None
        props = {}
        for line in out.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                props[key] = value
        return Session.from_props(props)

    def sessions(self) -> List[Session]:
        return [s for s in map(self.show_session, self.session_ids()) if s is not None]

    def terminate_user(self, name: str) -> None:
        self._run("terminate-user", name)

    def active_session(self, seat: str) -> str:
        """The id of the session in the foreground on `seat`, or "" if there is none."""
        if not SESSION_ID_RE.match(seat):
            raise LoginctlError(f"invalid seat name {seat!r}")
        return self._run("show-seat", seat, "-p", "ActiveSession", "--value").strip()

    def activate(self, session_id: str) -> None:
        """Bring a session to the foreground (switches to its VT)."""
        if not SESSION_ID_RE.match(session_id):
            raise LoginctlError(f"invalid session id {session_id!r}")
        self._run("activate", session_id)

    def restart_display_manager(self) -> None:
        self._run("restart", "display-manager.service", binary=self.systemctl)
