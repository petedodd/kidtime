import unittest
from datetime import datetime

from kidtime.config import parse_config
from kidtime.policy import compute_remaining
from kidtime.state import UserState

MONDAY = datetime(2026, 10, 12, 16, 0)  # a Monday, 16:00


def policy(text):
    return parse_config("[user alice]\n" + text).users["alice"]


class PolicyTests(unittest.TestCase):
    def test_unlimited(self):
        rem = compute_remaining(policy(""), UserState(used_seconds=99999), MONDAY)
        self.assertIsNone(rem.seconds)

    def test_budget_limits(self):
        p = policy("daily_minutes = 60\nallowed_hours = 07:00-20:00\n")
        rem = compute_remaining(p, UserState(used_seconds=50 * 60), MONDAY)
        self.assertEqual(rem.seconds, 600)
        self.assertEqual(rem.reason, "daily time")

    def test_budget_exhausted(self):
        rem = compute_remaining(policy("daily_minutes = 60\n"), UserState(used_seconds=4000), MONDAY)
        self.assertEqual(rem.seconds, 0)
        self.assertEqual(rem.reason, "daily time used up")

    def test_extra_minutes_add_to_budget(self):
        p = policy("daily_minutes = 60\n")
        rem = compute_remaining(p, UserState(used_seconds=3600, extra_minutes=15), MONDAY)
        self.assertEqual(rem.seconds, 900)

    def test_window_limits(self):
        p = policy("daily_minutes = 600\nallowed_hours = 07:00-16:10\n")
        rem = compute_remaining(p, UserState(), MONDAY)
        self.assertEqual(rem.seconds, 600)
        self.assertEqual(rem.reason, "allowed hours end")

    def test_outside_hours(self):
        p = policy("allowed_hours = 07:00-08:00, 18:00-20:00\n")
        rem = compute_remaining(p, UserState(), MONDAY)
        self.assertEqual(rem.seconds, 0)
        self.assertEqual(rem.reason, "outside allowed hours")

    def test_hours_none(self):
        rem = compute_remaining(policy("allowed_hours = none\n"), UserState(), MONDAY)
        self.assertEqual(rem.seconds, 0)

    def test_per_day(self):
        p = policy("allowed_hours = none\nallowed_hours.mon = any\n")
        self.assertIsNone(compute_remaining(p, UserState(), MONDAY).seconds)

    def test_override_ignores_hours(self):
        p = policy("allowed_hours = 07:00-08:00\n")
        u = UserState(override_until=MONDAY.timestamp() + 1800)
        rem = compute_remaining(p, u, MONDAY)
        self.assertEqual(rem.seconds, 1800)

    def test_expired_override_ignored(self):
        p = policy("allowed_hours = 07:00-08:00\n")
        u = UserState(override_until=MONDAY.timestamp() - 1)
        self.assertEqual(compute_remaining(p, u, MONDAY).seconds, 0)

    def test_range_ending_at_midnight_continues_into_next_day(self):
        p = policy("allowed_hours = 00:00-01:00, 23:00-24:00\n")
        late = datetime(2026, 10, 12, 23, 30)
        self.assertEqual(compute_remaining(p, UserState(), late).seconds, 90 * 60)


if __name__ == "__main__":
    unittest.main()
