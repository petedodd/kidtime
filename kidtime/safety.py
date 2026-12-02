"""Decide whether kidtime is allowed to act on an account at all."""
from __future__ import annotations

import grp
import os
import pwd
from dataclasses import dataclass
from typing import FrozenSet, Optional, Tuple

from .config import ALWAYS_PROTECTED_GROUPS, MIN_UID_FLOOR, Config

# "nobody" and the overflow/invalid UIDs sit above 1000 but are system accounts.
RESERVED_UIDS = frozenset({65534, 65535, 4294967294, 4294967295})


@dataclass(frozen=True)
class Account:
    name: str
    uid: int
    gid: int
    home: str
    groups: FrozenSet[str]


class UserDB:
    def lookup(self, name: str) -> Optional[Account]:
        try:
            pw = pwd.getpwnam(name)
        except KeyError:
            return None
        try:
            gids = set(os.getgrouplist(name, pw.pw_gid))
        except OSError:
            gids = {pw.pw_gid} | {g.gr_gid for g in grp.getgrall() if name in g.gr_mem}
        groups = set()
        for gid in gids:
            try:
                groups.add(grp.getgrgid(gid).gr_name)
            except KeyError:
                pass
        return Account(name, pw.pw_uid, pw.pw_gid, pw.pw_dir, frozenset(groups))


def check_target(name: str, config: Config, userdb: UserDB) -> Tuple[Optional[Account], str]:
    """Return (account, "") if kidtime may act on `name`, else (None, reason)."""
    if name not in config.users:
        return None, "not listed in the config"
    account = userdb.lookup(name)
    if account is None:
        return None, "no such user"
    min_uid = max(MIN_UID_FLOOR, config.min_uid)
    if account.uid < min_uid:
        return None, f"UID {account.uid} is below {min_uid} (system account)"
    if account.uid in RESERVED_UIDS:
        return None, f"UID {account.uid} is reserved (nobody/overflow)"
    protected = set(config.protected_groups) | set(ALWAYS_PROTECTED_GROUPS)
    hits = sorted(account.groups & protected)
    if hits:
        return None, f"member of admin group(s): {', '.join(hits)}"
    return account, ""
