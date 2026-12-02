"""A panel/system tray icon showing a limited user's remaining time.

Started for every user from /etc/xdg/autostart; exits at once for anyone kidtime
does not limit. Runs as the logged-in user and only reads the config and the
state file (both world-readable), so it needs no privileges.

Uses Qt's QSystemTrayIcon, which shows up natively on KDE Plasma and Cinnamon,
and on GNOME with the AppIndicator extension (enabled by default on Ubuntu).
"""
from __future__ import annotations

import logging
import math
import os
import pwd
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional, Tuple

from .config import ConfigError, load_config
from .policy import compute_remaining
from .safety import UserDB, check_target
from .state import StateStore

log = logging.getLogger("kidtime.tray")

REFRESH_MS = 15_000
# How long to wait at login for the panel's tray to appear before giving up.
TRAY_WAIT_MS = 120_000
# Colours: plenty of time, getting low, nearly out, unknown.
COLOURS = {"ok": "#2e7d32", "low": "#ef6c00", "out": "#c62828", "unknown": "#616161"}
LOW_MINUTES = 15
OUT_MINUTES = 5


class NotLimited(Exception):
    """This user has no kidtime limits, so there is nothing to show."""


@dataclass
class TrayStatus:
    seconds: Optional[float]  # None = unlimited today
    reason: str
    dry_run: bool
    error: str = ""


def read_status(user: str, config_path: str, now: datetime) -> TrayStatus:
    """Remaining time for `user` right now. Raises NotLimited if kidtime ignores them."""
    try:
        config = load_config(config_path, check_perms=False)
    except ConfigError as e:
        return TrayStatus(None, "", False, error=str(e))
    if user not in config.users:
        raise NotLimited(user)
    account, _ = check_target(user, config, UserDB())
    if account is None:
        raise NotLimited(user)
    ustate = StateStore(config.state_dir).read(now.date()).user(user)
    rem = compute_remaining(config.users[user], ustate, now)
    return TrayStatus(rem.seconds, rem.reason, config.dry_run)


def icon_text(seconds: Optional[float]) -> str:
    """Short text for the icon: minutes under an hour ("45"), else whole hours ("1h").

    Tray icons are tiny (about 22px), so anything longer is unreadable; the tooltip
    has the exact time.
    """
    if seconds is None:
        return ""
    minutes = max(0, math.ceil(seconds / 60))
    if minutes < 60:
        return str(minutes)
    return f"{minutes // 60}h"


def level(status: TrayStatus) -> str:
    if status.error or status.seconds is None:
        return "unknown"
    if status.seconds <= OUT_MINUTES * 60:
        return "out"
    if status.seconds <= LOW_MINUTES * 60:
        return "low"
    return "ok"


def describe(status: TrayStatus, now: datetime) -> Tuple[str, str]:
    """(title, detail) for the tooltip."""
    if status.error:
        return "kidtime", f"Cannot read the time limits: {status.error}"
    if status.seconds is None:
        return "kidtime", "No time limit today"
    minutes = max(0, math.ceil(status.seconds / 60))
    if minutes >= 60:
        left = f"{minutes // 60}h {minutes % 60:02d}m left"
    else:
        left = f"{minutes} minute{'s' if minutes != 1 else ''} left"
    at = (now + timedelta(seconds=status.seconds)).strftime("%H:%M")
    detail = f"{status.reason.capitalize()} - you will be logged out at {at}."
    if status.dry_run:
        detail += "\n(Not enforced yet: kidtime is in dry-run mode.)"
    return f"kidtime: {left}", detail


def _qt():
    """Import whichever Qt binding is installed."""
    errors = []
    for name in ("PyQt6", "PySide6", "PyQt5"):
        try:
            gui = __import__(f"{name}.QtGui", fromlist=["QtGui"])
            widgets = __import__(f"{name}.QtWidgets", fromlist=["QtWidgets"])
            core = __import__(f"{name}.QtCore", fromlist=["QtCore"])
            return core, gui, widgets
        except ImportError as e:
            errors.append(str(e))
    raise ImportError("no Qt binding for Python found (install PyQt6): " + "; ".join(errors))


def render_icon(QtCore, QtGui, text: str, colour: str, size: int = 64):
    """A rounded square in `colour` with `text` as large as fits."""
    pix = QtGui.QPixmap(size, size)
    pix.fill(QtGui.QColor(0, 0, 0, 0))
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QColor(colour))
    p.drawRoundedRect(QtCore.QRectF(0, 0, size, size), size * 0.2, size * 0.2)
    if text:
        font = QtGui.QFont()
        font.setBold(True)
        pad = size * 0.08
        for px in range(int(size * 0.8), 6, -1):
            font.setPixelSize(px)
            m = QtGui.QFontMetrics(font)
            if m.horizontalAdvance(text) <= size - 2 * pad and m.capHeight() <= size - 2 * pad:
                break
        p.setFont(font)
        p.setPen(QtGui.QColor("white"))
        p.drawText(QtCore.QRectF(0, 0, size, size), int(QtCore.Qt.AlignmentFlag.AlignCenter), text)
    p.end()
    return QtGui.QIcon(pix)


def run(config_path: str) -> int:
    user = pwd.getpwuid(os.getuid()).pw_name
    try:
        read_status(user, config_path, datetime.now())
    except NotLimited:
        return 0  # nothing to show for this user

    QtCore, QtGui, QtWidgets = _qt()
    app = QtWidgets.QApplication(sys.argv[:1])
    app.setApplicationName("kidtime")
    app.setQuitOnLastWindowClosed(False)
    tray = QtWidgets.QSystemTrayIcon()
    menu = QtWidgets.QMenu()
    title_action = menu.addAction("kidtime")
    title_action.setEnabled(False)
    detail_action = menu.addAction("")
    detail_action.setEnabled(False)
    tray.setContextMenu(menu)
    last = {"key": None}

    def refresh() -> None:
        now = datetime.now()
        try:
            status = read_status(user, config_path, now)
        except NotLimited:
            app.quit()  # limits removed from the config
            return
        except Exception as e:  # keep the icon alive whatever happens
            log.exception("reading status failed")
            status = TrayStatus(None, "", False, error=str(e))
        if status.seconds is None and not status.error:
            tray.hide()  # no limit today
            return
        text, colour = icon_text(status.seconds), COLOURS[level(status)]
        if status.error:
            text = "?"
        if last["key"] != (text, colour):
            tray.setIcon(render_icon(QtCore, QtGui, text, colour))
            last["key"] = (text, colour)
        title, detail = describe(status, now)
        tray.setToolTip(f"{title}\n{detail}")
        title_action.setText(title)
        detail_action.setText(detail.split("\n")[0])
        tray.show()

    waited = {"ms": 0}

    def start() -> None:
        # At login the panel may not be up yet.
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            waited["ms"] += 2000
            if waited["ms"] > TRAY_WAIT_MS:
                log.error("no system tray available; exiting")
                app.quit()
            else:
                QtCore.QTimer.singleShot(2000, start)
            return
        refresh()
        timer.start(REFRESH_MS)

    timer = QtCore.QTimer()
    timer.timeout.connect(refresh)
    QtCore.QTimer.singleShot(0, start)
    return app.exec()
