"""Per-day usage state shared by the daemon and the CLI.

The file is replaced atomically, so readers never need the lock; writers take an
exclusive flock so `kidtime extend` cannot race the daemon's accounting.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Dict, Iterator, List, Optional

log = logging.getLogger(__name__)


@dataclass
class UserState:
    used_seconds: float = 0.0
    extra_minutes: int = 0
    # Epoch seconds; allowed hours are ignored until then (`extend --anytime`).
    override_until: float = 0.0
    # Warning thresholds (minutes) already shown for the current countdown.
    warned: List[int] = field(default_factory=list)
    # Epoch seconds at which sessions get terminated, once time has run out.
    kick_at: Optional[float] = None
    # Epoch seconds at which the desktop was asked to log out (kick_at is then the deadline).
    logout_requested_at: Optional[float] = None

    @classmethod
    def from_dict(cls, d: dict) -> "UserState":
        return cls(
            used_seconds=float(d.get("used_seconds", 0)),
            extra_minutes=int(d.get("extra_minutes", 0)),
            override_until=float(d.get("override_until", 0)),
            warned=[int(w) for w in d.get("warned", [])],
            kick_at=None if d.get("kick_at") is None else float(d["kick_at"]),
            logout_requested_at=(None if d.get("logout_requested_at") is None
                                 else float(d["logout_requested_at"])),
        )


@dataclass
class State:
    date: str
    users: Dict[str, UserState] = field(default_factory=dict)

    def user(self, name: str) -> UserState:
        return self.users.setdefault(name, UserState())

    def to_dict(self) -> dict:
        return {"date": self.date, "users": {n: asdict(u) for n, u in self.users.items()}}


class StateStore:
    def __init__(self, directory: str):
        self.directory = directory
        self.path = os.path.join(directory, "state.json")
        self.lock_path = os.path.join(directory, "state.lock")

    def read(self, today: date) -> State:
        return self._load(today)

    @contextlib.contextmanager
    def transaction(self, today: date) -> Iterator[State]:
        """Lock, load, yield for modification, then save (not saved if the body raises)."""
        os.makedirs(self.directory, mode=0o755, exist_ok=True)
        with open(self.lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self._load(today)
            yield state
            self._save(state)

    def _load(self, today: date) -> State:
        fresh = State(today.isoformat())
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            if raw.get("date") != fresh.date:
                return fresh  # new day: everything resets
            users = {n: UserState.from_dict(u) for n, u in raw.get("users", {}).items()}
            return State(fresh.date, users)
        except FileNotFoundError:
            return fresh
        except (OSError, ValueError, TypeError, AttributeError) as e:
            log.warning("ignoring unreadable state file %s: %s", self.path, e)
            return fresh

    def _save(self, state: State) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".state.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(state.to_dict(), f, indent=1, sort_keys=True)
                f.flush()
                os.fchmod(f.fileno(), 0o644)
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
