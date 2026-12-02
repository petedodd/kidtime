"""Parse the kidtime config file (INI format, stdlib configparser only)."""
from __future__ import annotations

import configparser
import os
import re
import stat
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

DEFAULT_CONFIG_PATH = "/etc/kidtime/kidtime.conf"
DEFAULT_STATE_DIR = "/var/lib/kidtime"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_GROUPS = {"weekday": DAYS[:5], "weekend": DAYS[5:]}
# Members of these groups are never touched, whatever the config says.
ALWAYS_PROTECTED_GROUPS = ("sudo", "wheel")
DEFAULT_PROTECTED_GROUPS = ("admin", "sudo", "wheel")
# Accounts below this UID are never touched; the config may raise it, not lower it.
MIN_UID_FLOOR = 1000

USERNAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}$")
RANGE_RE = re.compile(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$")
GENERAL_KEYS = {
    "dry_run", "poll_seconds", "warn_minutes", "grace_seconds",
    "count_sessions", "protected_groups", "min_uid", "state_dir",
    "logout_timeout", "recover_login_screen",
}
USER_KEYS = ("daily_minutes", "allowed_hours")

# (start, end) in minutes since midnight, end exclusive, end <= 1440.
Range = Tuple[int, int]


class ConfigError(Exception):
    pass


@dataclass
class UserPolicy:
    name: str
    # Per day ("mon".."sun"): minutes allowed, None = no daily budget.
    minutes: Dict[str, Optional[int]]
    # Per day: allowed time ranges, None = any time of day.
    hours: Dict[str, Optional[List[Range]]]

    @property
    def unrestricted(self) -> bool:
        return all(v is None for v in self.minutes.values()) and all(
            v is None for v in self.hours.values()
        )


@dataclass
class Config:
    users: Dict[str, UserPolicy] = field(default_factory=dict)
    dry_run: bool = False
    poll_seconds: int = 15
    warn_minutes: List[int] = field(default_factory=lambda: [5, 1])
    grace_seconds: int = 30
    count_sessions: str = "any"
    # Seconds between asking the desktop to log out and forcing it; 0 = force at once.
    logout_timeout: int = 20
    # After a logout, make sure the seat ends up showing the login screen.
    recover_login_screen: bool = True
    protected_groups: Tuple[str, ...] = DEFAULT_PROTECTED_GROUPS
    min_uid: int = MIN_UID_FLOOR
    state_dir: str = DEFAULT_STATE_DIR
    path: Optional[str] = None


def load_config(path: str = DEFAULT_CONFIG_PATH, check_perms: bool = True) -> Config:
    if check_perms:
        check_config_permissions(path)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise ConfigError(f"cannot read {path}: {e.strerror}") from None
    cfg = parse_config(text, source=path)
    cfg.path = path
    return cfg


def check_config_permissions(path: str) -> None:
    """Refuse a config that a non-root user could edit (they could exempt themselves)."""
    for p in (path, os.path.dirname(os.path.abspath(path))):
        try:
            st = os.stat(p)
        except OSError as e:
            raise ConfigError(f"cannot stat {p}: {e.strerror}") from None
        if st.st_uid != 0 or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ConfigError(f"{p} must be owned by root and not group/world-writable")


def parse_config(text: str, source: str = "<config>") -> Config:
    cp = configparser.ConfigParser(
        interpolation=None, inline_comment_prefixes=("#", ";"), empty_lines_in_values=False
    )
    try:
        cp.read_string(text, source=source)
    except configparser.Error as e:
        raise ConfigError(str(e)) from None
    if cp.defaults():
        raise ConfigError("[DEFAULT] section is not supported")

    cfg = Config()
    for section in cp.sections():
        if section == "kidtime":
            _parse_general(cfg, cp[section])
        elif section.startswith("user "):
            name = section[5:].strip()
            if not USERNAME_RE.match(name):
                raise ConfigError(f"[{section}]: invalid user name {name!r}")
            if name in cfg.users:
                raise ConfigError(f"[{section}]: user listed twice")
            cfg.users[name] = _parse_user(name, cp[section])
        else:
            raise ConfigError(f"unknown section [{section}] (expected [kidtime] or [user NAME])")
    return cfg


def _int(section: configparser.SectionProxy, key: str, lo: int, hi: int) -> int:
    try:
        value = int(section[key])
    except ValueError:
        raise ConfigError(f"[{section.name}] {key}: not an integer") from None
    if not lo <= value <= hi:
        raise ConfigError(f"[{section.name}] {key}: must be between {lo} and {hi}")
    return value


def _list(value: str) -> List[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def _parse_general(cfg: Config, section: configparser.SectionProxy) -> None:
    for key in section:
        if key not in GENERAL_KEYS:
            raise ConfigError(f"[kidtime]: unknown setting {key!r}")
    for key in ("dry_run", "recover_login_screen"):
        if key in section:
            try:
                setattr(cfg, key, section.getboolean(key))
            except ValueError:
                raise ConfigError(f"[kidtime] {key}: expected yes/no") from None
    if "logout_timeout" in section:
        cfg.logout_timeout = _int(section, "logout_timeout", 0, 300)
    if "poll_seconds" in section:
        # Must stay well under a minute so the 1-minute warning can fire.
        cfg.poll_seconds = _int(section, "poll_seconds", 5, 30)
    if "grace_seconds" in section:
        cfg.grace_seconds = _int(section, "grace_seconds", 0, 600)
    if "warn_minutes" in section:
        try:
            warn = {int(v) for v in _list(section["warn_minutes"])}
        except ValueError:
            raise ConfigError("[kidtime] warn_minutes: expected comma-separated integers") from None
        if any(not 1 <= w <= 120 for w in warn):
            raise ConfigError("[kidtime] warn_minutes: values must be between 1 and 120")
        cfg.warn_minutes = sorted(warn, reverse=True)
    if "count_sessions" in section:
        mode = section["count_sessions"].strip().lower()
        if mode not in ("any", "active"):
            raise ConfigError("[kidtime] count_sessions: expected 'any' or 'active'")
        cfg.count_sessions = mode
    if "protected_groups" in section:
        groups = set(_list(section["protected_groups"])) | set(ALWAYS_PROTECTED_GROUPS)
        cfg.protected_groups = tuple(sorted(groups))
    if "min_uid" in section:
        cfg.min_uid = _int(section, "min_uid", MIN_UID_FLOOR, 2**31)
    if "state_dir" in section:
        state_dir = section["state_dir"].strip()
        if not os.path.isabs(state_dir):
            raise ConfigError("[kidtime] state_dir: must be an absolute path")
        cfg.state_dir = state_dir


def _parse_user(name: str, section: configparser.SectionProxy) -> UserPolicy:
    minutes: Dict[str, Optional[int]] = {d: None for d in DAYS}
    hours: Dict[str, Optional[List[Range]]] = {d: None for d in DAYS}
    # Apply plain keys first, then weekday/weekend, then single days, so the most
    # specific setting wins regardless of the order in the file.
    by_level: Dict[int, list] = {0: [], 1: [], 2: []}
    for key, value in section.items():
        base, _, scope = key.partition(".")
        if base not in USER_KEYS:
            raise ConfigError(f"[user {name}]: unknown setting {key!r}")
        if not scope:
            days, level = DAYS, 0
        elif scope in DAY_GROUPS:
            days, level = DAY_GROUPS[scope], 1
        elif scope in DAYS:
            days, level = (scope,), 2
        else:
            raise ConfigError(
                f"[user {name}] {key}: unknown day {scope!r} (use mon..sun, weekday or weekend)"
            )
        try:
            parsed = parse_minutes(value) if base == "daily_minutes" else parse_hours(value)
        except ConfigError as e:
            raise ConfigError(f"[user {name}] {key}: {e}") from None
        by_level[level].append((base, days, parsed))
    for level in (0, 1, 2):
        for base, days, parsed in by_level[level]:
            target = minutes if base == "daily_minutes" else hours
            for d in days:
                target[d] = parsed
    return UserPolicy(name, minutes, hours)


def parse_minutes(text: str) -> Optional[int]:
    text = text.strip().lower()
    if text == "unlimited":
        return None
    try:
        value = int(text)
    except ValueError:
        raise ConfigError(f"expected a number of minutes or 'unlimited', got {text!r}") from None
    if not 0 <= value <= 1440:
        raise ConfigError("minutes must be between 0 and 1440")
    return value


def parse_hours(text: str) -> Optional[List[Range]]:
    """Parse "07:00-12:00, 15:00-20:00". "any" = no restriction, "none" = never."""
    text = text.strip().lower()
    if text == "any":
        return None
    if text == "none":
        return []
    ranges = []
    for part in _list(text):
        m = RANGE_RE.match(part)
        if not m:
            raise ConfigError(f"bad time range {part!r} (expected HH:MM-HH:MM, 'any' or 'none')")
        h1, m1, h2, m2 = map(int, m.groups())
        start, end = h1 * 60 + m1, h2 * 60 + m2
        if h1 > 23 or m1 > 59 or m2 > 59 or end > 1440:
            raise ConfigError(f"bad time in {part!r}")
        if end <= start:
            raise ConfigError(
                f"{part!r} ends before it starts; ranges cannot cross midnight, "
                "use e.g. 20:00-24:00 plus a 00:00-01:00 on the next day"
            )
        ranges.append((start, end))
    if not ranges:
        raise ConfigError("empty value (use 'any' or 'none')")
    ranges.sort()
    merged = [ranges[0]]
    for start, end in ranges[1:]:
        if start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def format_hours(ranges: Optional[List[Range]]) -> str:
    if ranges is None:
        return "any time"
    if not ranges:
        return "none"
    return ", ".join(
        f"{s // 60:02d}:{s % 60:02d}-{e // 60:02d}:{e % 60:02d}" for s, e in ranges
    )
