"""Talk to a user's sessions: desktop popups, terminal messages and logout requests."""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from typing import Iterable, List, Optional, Sequence, Tuple

from .logind import Session
from .safety import Account

log = logging.getLogger(__name__)

GRAPHICAL_TYPES = ("x11", "wayland", "mir")
TTY_RE = re.compile(r"^(tty\d+|pts/\d+)$")

# Ways to ask a desktop to log out, as if the user had picked "Log out", without a
# confirmation dialog. Tried in order; the first one whose service answers wins.
# Applications still get the chance to save (or to block the logout, which is why
# the daemon falls back to terminating the session after logout_timeout).
LOGOUT_CALLS: Tuple[Tuple[str, str, str, Tuple[str, ...]], ...] = (
    # KDE Plasma 5.25+ and 6
    ("org.kde.Shutdown", "/Shutdown", "org.kde.Shutdown.logout", ()),
    # Older KDE Plasma 5: logout(confirm=no, type=logout, mode=default)
    ("org.kde.ksmserver", "/KSMServer", "org.kde.KSMServerInterface.logout",
     ("int32:0", "int32:0", "int32:0")),
    # GNOME, Cinnamon (Linux Mint) and MATE all implement this; 1 = no confirmation
    ("org.gnome.SessionManager", "/org/gnome/SessionManager",
     "org.gnome.SessionManager.Logout", ("uint32:1",)),
    # Xfce: Logout(show_dialog=false, allow_save=true)
    ("org.xfce.SessionManager", "/org/xfce/SessionManager",
     "org.xfce.Session.Manager.Logout", ("boolean:false", "boolean:true")),
)
# dbus-send errors meaning "this desktop is not running here": try the next call.
NOT_HERE_ERRORS = ("ServiceUnknown", "UnknownMethod", "UnknownObject", "UnknownInterface",
                   "NameHasNoOwner")


class Notifier:
    def __init__(self, notify_send: Optional[str] = None, setpriv: Optional[str] = None,
                 dbus_send: Optional[str] = None, timeout: float = 10):
        self.notify_send = notify_send or shutil.which("notify-send")
        self.setpriv = setpriv or shutil.which("setpriv")
        self.dbus_send = dbus_send or shutil.which("dbus-send")
        self.timeout = timeout

    def notify(self, account: Account, sessions: Iterable[Session], title: str, body: str) -> None:
        sessions = list(sessions)
        if any(s.type in GRAPHICAL_TYPES for s in sessions):
            self._desktop(account, sessions, title, body)
        for s in sessions:
            if s.type not in GRAPHICAL_TYPES and TTY_RE.match(s.tty):
                self._tty(s.tty, title, body)

    def request_logout(self, account: Account, sessions: Iterable[Session]) -> bool:
        """Ask the user's desktop to log out cleanly. True if a desktop accepted the request."""
        sessions = [s for s in sessions if s.type in GRAPHICAL_TYPES]
        if not sessions:
            return False
        if not (self.dbus_send and self.setpriv):
            log.warning("dbus-send or setpriv missing; cannot ask %s's desktop to log out",
                        account.name)
            return False
        for dest, path, method, args in LOGOUT_CALLS:
            result = self._run_as(account, sessions, [
                self.dbus_send, "--session", "--print-reply", "--reply-timeout=5000",
                f"--dest={dest}", path, method, *args])
            if result is None:
                return False
            rc, err = result
            # NoReply/Disconnected: the session went away while answering, i.e. it is logging out.
            if rc == 0 or "NoReply" in err or "Disconnected" in err:
                log.info("asked %s's desktop to log out via %s", account.name, dest)
                return True
            if not any(e in err for e in NOT_HERE_ERRORS):
                log.warning("logout request to %s for %s failed: %s", dest, account.name, err)
        log.warning("no known desktop answered a logout request for %s", account.name)
        return False

    def _desktop(self, account: Account, sessions: list, title: str, body: str) -> None:
        if not (self.notify_send and self.setpriv):
            log.warning("notify-send or setpriv missing; cannot notify %s on the desktop",
                        account.name)
            return
        result = self._run_as(account, sessions, [
            self.notify_send, "--urgency=critical", "--app-name=kidtime",
            "--icon=dialog-warning", title, body])
        if result is not None and result[0] != 0:
            log.warning("desktop notification for %s failed: %s", account.name, result[1])

    def _run_as(self, account: Account, sessions: Sequence[Session],
                command: List[str]) -> Optional[Tuple[int, str]]:
        """Run `command` as the user, connected to their session bus and display.

        Returns (exit status, stderr), or None if it could not be run at all.
        """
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
        cmd = [self.setpriv, f"--reuid={account.uid}", f"--regid={account.gid}",
               "--init-groups", *command]
        try:
            p = subprocess.run(cmd, env=env, capture_output=True, text=True,
                               timeout=self.timeout, cwd="/")
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("running %s as %s failed: %s", os.path.basename(command[0]),
                        account.name, e)
            return None
        return p.returncode, p.stderr.strip()

    def _tty(self, tty: str, title: str, body: str) -> None:
        try:
            fd = os.open(f"/dev/{tty}", os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
            try:
                os.write(fd, f"\r\n\a*** kidtime: {title} ***\r\n{body}\r\n".encode())
            finally:
                os.close(fd)
        except OSError as e:
            log.warning("could not write to /dev/%s: %s", tty, e)
