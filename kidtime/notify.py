"""Tell a user their time is running out: desktop popups and terminal messages."""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from typing import Iterable, Optional

from .logind import Session
from .safety import Account

log = logging.getLogger(__name__)

GRAPHICAL_TYPES = ("x11", "wayland", "mir")
TTY_RE = re.compile(r"^(tty\d+|pts/\d+)$")


class Notifier:
    def __init__(self, notify_send: Optional[str] = None, setpriv: Optional[str] = None,
                 timeout: float = 10):
        self.notify_send = notify_send or shutil.which("notify-send")
        self.setpriv = setpriv or shutil.which("setpriv")
        self.timeout = timeout

    def notify(self, account: Account, sessions: Iterable[Session], title: str, body: str) -> None:
        sessions = list(sessions)
        if any(s.type in GRAPHICAL_TYPES for s in sessions):
            self._desktop(account, sessions, title, body)
        for s in sessions:
            if s.type not in GRAPHICAL_TYPES and TTY_RE.match(s.tty):
                self._tty(s.tty, title, body)

    def _desktop(self, account: Account, sessions: list, title: str, body: str) -> None:
        if not (self.notify_send and self.setpriv):
            log.warning("notify-send or setpriv missing; cannot notify %s on the desktop",
                        account.name)
            return
        runtime = f"/run/user/{account.uid}"
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": account.home,
            "USER": account.name,
            "LOGNAME": account.name,
            "XDG_RUNTIME_DIR": runtime,
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus",
        }
        display = next((s.display for s in sessions if s.display), "")
        if display:
            env["DISPLAY"] = display
        # setpriv drops to the user without going through PAM (unlike su/runuser).
        cmd = [
            self.setpriv, f"--reuid={account.uid}", f"--regid={account.gid}", "--init-groups",
            self.notify_send, "--urgency=critical", "--app-name=kidtime",
            "--icon=dialog-warning", title, body,
        ]
        try:
            p = subprocess.run(cmd, env=env, capture_output=True, text=True,
                               timeout=self.timeout, cwd="/")
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("desktop notification for %s failed: %s", account.name, e)
            return
        if p.returncode != 0:
            log.warning("desktop notification for %s failed: %s", account.name, p.stderr.strip())

    def _tty(self, tty: str, title: str, body: str) -> None:
        try:
            fd = os.open(f"/dev/{tty}", os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
            try:
                os.write(fd, f"\r\n\a*** kidtime: {title} ***\r\n{body}\r\n".encode())
            finally:
                os.close(fd)
        except OSError as e:
            log.warning("could not write to /dev/%s: %s", tty, e)
