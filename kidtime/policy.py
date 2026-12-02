"""Work out how much time a user has left right now."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from .config import DAYS, UserPolicy
from .state import UserState


@dataclass
class Remaining:
    seconds: Optional[float]  # None = unlimited
    reason: str  # what is limiting the time, for messages
    budget_seconds: Optional[float]
    window_seconds: Optional[float]


def day_key(now: datetime) -> str:
    return DAYS[now.weekday()]


def compute_remaining(policy: UserPolicy, ustate: UserState, now: datetime) -> Remaining:
    day = day_key(now)

    budget = None
    if policy.minutes[day] is not None:
        allowed = (policy.minutes[day] + ustate.extra_minutes) * 60
        budget = max(0.0, allowed - ustate.used_seconds)

    window = _window_left(policy, now)
    override_left = ustate.override_until - now.timestamp()
    if window is not None and override_left > 0:
        window = max(window, override_left)

    if window is not None and (budget is None or window < budget):
        reason = "outside allowed hours" if window <= 0 else "allowed hours end"
        return Remaining(window, reason, budget, window)
    if budget is not None:
        return Remaining(budget, "daily time used up" if budget <= 0 else "daily time", budget, window)
    return Remaining(None, "unlimited", budget, window)


def _window_left(policy: UserPolicy, now: datetime) -> Optional[float]:
    """Seconds until the current allowed range ends; 0 if outside; None if unrestricted."""
    ranges = policy.hours[day_key(now)]
    if ranges is None:
        return None
    secs = now.hour * 3600 + now.minute * 60 + now.second + now.microsecond / 1e6
    for start, end in ranges:
        if start * 60 <= secs < end * 60:
            left = end * 60 - secs
            if end == 1440:
                # A range ending at midnight may continue into tomorrow's first range.
                tomorrow = policy.hours[DAYS[(now.weekday() + 1) % 7]]
                if tomorrow is None:
                    return None
                if tomorrow and tomorrow[0][0] == 0:
                    left += tomorrow[0][1] * 60
            return left
    return 0.0
