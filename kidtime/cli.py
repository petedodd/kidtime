"""Command line interface: status, extend, reset, check, daemon, tray."""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from datetime import datetime
from typing import List, Optional

from . import __version__
from .config import DEFAULT_CONFIG_PATH, ConfigError, format_hours, load_config
from .daemon import Daemon
from .logind import Logind, LoginctlError
from .notify import Notifier
from .policy import compute_remaining, day_key
from .safety import UserDB, check_target
from .state import StateStore, UserState


class CLIError(Exception):
    pass


def fmt_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "unlimited"
    seconds = max(0, int(seconds))
    if 0 < seconds < 60:
        return f"{seconds}s"
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{minutes}m"


def require_root() -> None:
    if os.geteuid() != 0:
        raise CLIError("this command must be run as root (try sudo)")


def loginctl_binary() -> str:
    # Overridable so tests can substitute a fake loginctl.
    return os.environ.get("KIDTIME_LOGINCTL", "loginctl")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kidtime",
                                description="Per-user login time limits via systemd-logind.")
    p.add_argument("-c", "--config", default=os.environ.get("KIDTIME_CONFIG", DEFAULT_CONFIG_PATH),
                   help=f"config file (default {DEFAULT_CONFIG_PATH})")
    p.add_argument("--version", action="version", version=f"kidtime {__version__}")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    st = sub.add_parser("status", help="show today's usage and remaining time")
    st.add_argument("users", nargs="*", help="limit to these users")
    st.add_argument("--json", action="store_true", help="machine-readable output")

    ex = sub.add_parser("extend", help="give a user extra minutes today (negative to take away)")
    ex.add_argument("user")
    ex.add_argument("minutes", type=int)
    ex.add_argument("--anytime", action="store_true",
                    help="also allow use outside the allowed hours for these minutes")

    rs = sub.add_parser("reset", help="clear a user's usage and extensions for today")
    rs.add_argument("user")

    sub.add_parser("check", help="validate the config and show who would be managed")

    d = sub.add_parser("daemon", help="run the enforcement loop (used by kidtime.service)")
    d.add_argument("--dry-run", action="store_true",
                   help="log what would happen instead of notifying/terminating")
    d.add_argument("--once", action="store_true", help="run a single poll and exit")

    sub.add_parser("tray", help="show your remaining time in the panel (started at login)")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except (ConfigError, CLIError) as e:
        print(f"kidtime: {e}", file=sys.stderr)
        return 2


def _load(args, strict: bool):
    # Permissions only matter when root acts on the config.
    return load_config(args.config, check_perms=strict and os.geteuid() == 0)


def cmd_status(args) -> int:
    config = _load(args, strict=False)
    unknown = [u for u in args.users if u not in config.users]
    if unknown:
        raise CLIError(f"not in config: {', '.join(unknown)}")
    now = datetime.now()
    state = StateStore(config.state_dir).read(now.date())
    try:
        sessions = Logind(loginctl_binary()).sessions()
    except LoginctlError:
        sessions = None
    userdb = UserDB()
    rows = []
    for name in args.users or config.users:
        policy = config.users[name]
        account, reason = check_target(name, config, userdb)
        u = state.users.get(name, UserState())
        rem = compute_remaining(policy, u, now)
        day = day_key(now)
        rows.append({
            "user": name,
            "managed": account is not None,
            "ignored_reason": reason or None,
            "used_seconds": int(u.used_seconds),
            "daily_minutes": policy.minutes[day],
            "extra_minutes": u.extra_minutes,
            "allowed_hours": format_hours(policy.hours[day]),
            "remaining_seconds": None if rem.seconds is None else int(rem.seconds),
            "limited_by": rem.reason,
            "sessions": None if sessions is None else sum(
                1 for s in sessions if s.name == name and s.counts(config.count_sessions)),
        })
    if args.json:
        print(json.dumps({"date": state.date, "dry_run": config.dry_run, "users": rows}, indent=2))
        return 0
    if config.dry_run:
        print("(dry-run mode: nobody will be notified or logged out)")
    for r in rows:
        if not r["managed"]:
            print(f"{r['user']}: IGNORED - {r['ignored_reason']}")
            continue
        budget = ("unlimited" if r["daily_minutes"] is None
                  else fmt_duration(r["daily_minutes"] * 60))
        extra = f" {r['extra_minutes']:+d}m extra" if r["extra_minutes"] else ""
        sess = "?" if r["sessions"] is None else r["sessions"]
        print(f"{r['user']}: used {fmt_duration(r['used_seconds']) if r['used_seconds'] else '0m'}"
              f" of {budget}{extra}; remaining {fmt_duration(r['remaining_seconds'])}"
              f" ({r['limited_by']}); hours today {r['allowed_hours']}; sessions {sess}")
    return 0


def _managed_user(config, name: str):
    if name not in config.users:
        raise CLIError(f"{name} is not in the config")
    account, reason = check_target(name, config, UserDB())
    if account is None:
        raise CLIError(f"{name} is not managed by kidtime: {reason}")


def cmd_extend(args) -> int:
    require_root()
    config = _load(args, strict=True)
    _managed_user(config, args.user)
    if args.minutes == 0:
        raise CLIError("minutes must not be 0")
    if args.anytime and args.minutes < 0:
        raise CLIError("--anytime needs a positive number of minutes")
    now = datetime.now()
    with StateStore(config.state_dir).transaction(now.date()) as state:
        u = state.user(args.user)
        u.extra_minutes += args.minutes
        if args.anytime:
            u.override_until = max(u.override_until, now.timestamp()) + args.minutes * 60
        rem = compute_remaining(config.users[args.user], u, now)
    print(f"{args.user}: {args.minutes:+d} minutes today"
          f"{' (allowed hours ignored)' if args.anytime else ''};"
          f" remaining now {fmt_duration(rem.seconds)} ({rem.reason})")
    return 0


def cmd_reset(args) -> int:
    require_root()
    config = _load(args, strict=True)
    _managed_user(config, args.user)
    now = datetime.now()
    with StateStore(config.state_dir).transaction(now.date()) as state:
        state.users[args.user] = UserState()
    print(f"{args.user}: today's usage and extensions cleared")
    return 0


def cmd_check(args) -> int:
    config = _load(args, strict=True)
    print(f"config {args.config}: OK")
    if os.geteuid() != 0:
        print("  (not root: ownership/permission check skipped)")
    print(f"  dry_run={'yes' if config.dry_run else 'no'} poll={config.poll_seconds}s"
          f" warn={','.join(map(str, config.warn_minutes))}m grace={config.grace_seconds}s"
          f" count_sessions={config.count_sessions}")
    print(f"  protected groups: {', '.join(config.protected_groups)}; min UID {config.min_uid}")
    for tool in ("loginctl", "notify-send", "setpriv"):
        print(f"  {tool}: {shutil.which(tool) or 'MISSING'}")
    if not config.users:
        print("  no [user NAME] sections: nobody is limited")
    userdb = UserDB()
    for name, policy in config.users.items():
        account, reason = check_target(name, config, userdb)
        if account is None:
            print(f"  user {name}: IGNORED - {reason}")
            continue
        note = " (no limits set)" if policy.unrestricted else ""
        print(f"  user {name}: managed (UID {account.uid}){note}")
        for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"):
            minutes = policy.minutes[day]
            print(f"    {day}: {'unlimited' if minutes is None else f'{minutes}m'}"
                  f" within {format_hours(policy.hours[day])}")
    return 0


def cmd_daemon(args) -> int:
    require_root()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    config = _load(args, strict=True)
    daemon = Daemon(config, Logind(loginctl_binary()), Notifier(), UserDB(),
                    dry_run=args.dry_run, check_perms=True)
    if args.once:
        daemon.tick()
    else:
        daemon.run()
    return 0


def cmd_tray(args) -> int:
    logging.basicConfig(level=logging.WARNING, format="kidtime tray: %(message)s")
    from .tray import run  # imports Qt, so only when needed
    try:
        return run(args.config)
    except ImportError as e:
        raise CLIError(str(e)) from None


COMMANDS = {
    "status": cmd_status,
    "extend": cmd_extend,
    "reset": cmd_reset,
    "check": cmd_check,
    "daemon": cmd_daemon,
    "tray": cmd_tray,
}
