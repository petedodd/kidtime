import logging
import unittest
from datetime import datetime, timedelta

from kidtime.state import StateStore

from helpers import FakeLoginctlTestCase, FakeUserDB, session

logging.getLogger("kidtime").addHandler(logging.NullHandler())
logging.getLogger("kidtime").propagate = False

START = datetime(2026, 10, 12, 16, 0)  # Monday 16:00
CONFIG = """
[kidtime]
poll_seconds = 15
warn_minutes = 5, 1
grace_seconds = 30
[user alice]
daily_minutes = 10
allowed_hours = 07:00-20:00
"""


class DaemonTests(FakeLoginctlTestCase):
    def run_ticks(self, daemon, seconds, start=START, step=15, offset=0):
        """Tick every `step` seconds from start+offset for `seconds` seconds (inclusive)."""
        for t in range(offset, offset + seconds + 1, step):
            daemon.tick(now=start + timedelta(seconds=t), mono=float(t))

    def used(self, daemon, name="alice", day=START):
        return StateStore(daemon.config.state_dir).read(day.date()).user(name).used_seconds

    def titles(self):
        return [title for _, title, _ in self.notifier.sent]

    def test_warns_at_5_and_1_minutes_then_terminates_at_expiry(self):
        self.set_sessions({"2": session("alice", 1001), "3": session("alice", 1001, cls="manager")})
        d = self.make_daemon(CONFIG)
        self.run_ticks(d, 299)
        self.assertEqual(self.notifier.sent, [])
        self.run_ticks(d, 0, offset=300)
        self.assertEqual(self.titles(), ["5 minutes left"])
        self.run_ticks(d, 255, offset=315)
        self.assertEqual(self.titles(), ["5 minutes left", "1 minute left"])
        self.assertEqual(self.terminate_calls(), [])
        self.run_ticks(d, 0, offset=600)
        self.assertEqual(self.terminate_calls(), [["terminate-user", "alice"]])
        # Logged out: no more accounting, warnings or terminations.
        self.run_ticks(d, 300, offset=615)
        self.assertEqual(len(self.titles()), 2)
        self.assertEqual(len(self.terminate_calls()), 1)
        self.assertEqual(self.used(d), 600)

    def test_only_most_urgent_warning_when_both_due(self):
        self.set_sessions({"2": session("alice", 1001)})
        d = self.make_daemon(CONFIG.replace("allowed_hours = 07:00-20:00", "allowed_hours = 07:00-16:01"))
        d.tick(now=START, mono=0)
        self.assertEqual(self.titles(), ["1 minute left"])
        d.tick(now=START + timedelta(seconds=15), mono=15)
        self.assertEqual(len(self.notifier.sent), 1)

    def test_login_outside_hours_gets_grace_then_terminated(self):
        self.set_sessions({"2": session("alice", 1001)})
        d = self.make_daemon(CONFIG)
        night = datetime(2026, 10, 12, 21, 0)
        self.run_ticks(d, 15, start=night)
        self.assertEqual(self.titles(), ["Time is up"])
        self.assertIn("30 seconds", self.notifier.sent[0][2])
        self.assertEqual(self.terminate_calls(), [])
        self.run_ticks(d, 0, start=night, offset=30)
        self.assertEqual(self.terminate_calls(), [["terminate-user", "alice"]])

    def test_extend_rearms_warnings_and_prevents_termination(self):
        self.set_sessions({"2": session("alice", 1001)})
        d = self.make_daemon(CONFIG)
        self.run_ticks(d, 570)  # 30s left, both warnings shown
        self.assertEqual(len(self.notifier.sent), 2)
        with d.store.transaction(START.date()) as state:
            state.user("alice").extra_minutes += 10
        self.run_ticks(d, 600, offset=585)
        self.assertEqual(self.terminate_calls(), [])
        self.assertEqual(self.titles(), ["5 minutes left", "1 minute left"] * 2)
        self.run_ticks(d, 15, offset=1200)
        self.assertEqual(len(self.terminate_calls()), 1)

    def test_never_terminates_protected_users(self):
        self.set_sessions({
            "1": session("parent", 1000), "2": session("sudoer", 1003),
            "3": session("daemon", 2), "4": session("bob", 1002),
        })
        d = self.make_daemon(
            "[user parent]\ndaily_minutes = 0\n[user sudoer]\ndaily_minutes = 0\n"
            "[user daemon]\nallowed_hours = none\n"
            # bob has a session but is not in the config at all
        )
        self.run_ticks(d, 120)
        self.assertEqual(self.terminate_calls(), [])
        self.assertEqual(self.notifier.sent, [])
        state = StateStore(d.config.state_dir).read(START.date())
        self.assertEqual(state.users, {})

    def test_user_who_becomes_admin_is_not_terminated(self):
        self.set_sessions({"2": session("alice", 1001)})
        userdb = FakeUserDB()
        d = self.make_daemon(CONFIG, userdb=userdb)
        self.run_ticks(d, 300)
        alice = userdb.accounts["alice"]
        userdb.accounts["alice"] = alice.__class__(alice.name, alice.uid, alice.gid, alice.home,
                                                   alice.groups | {"wheel"})
        self.run_ticks(d, 600, offset=315)
        self.assertEqual(self.terminate_calls(), [])

    def test_dry_run_has_no_side_effects(self):
        self.set_sessions({"2": session("alice", 1001)})
        d = self.make_daemon(CONFIG.replace("[kidtime]", "[kidtime]\ndry_run = yes"))
        with self.assertLogs("kidtime", "INFO") as logs:
            self.run_ticks(d, 885)  # repeats "would terminate" only every 5 minutes
        self.assertEqual(self.notifier.sent, [])
        self.assertEqual(self.terminate_calls(), [])
        self.assertEqual(self.used(d), 885)
        text = "\n".join(logs.output)
        self.assertIn("DRY-RUN: would notify alice: 5 minutes left", text)
        self.assertEqual(text.count("DRY-RUN: would terminate"), 1)

    def test_dry_run_flag_overrides_config(self):
        self.set_sessions({"2": session("alice", 1001)})
        d = self.make_daemon(CONFIG.replace("daily_minutes = 10", "daily_minutes = 0"), dry_run=True)
        with self.assertLogs("kidtime", "INFO"):
            self.run_ticks(d, 60)
        self.assertEqual(self.terminate_calls(), [])

    def test_no_session_no_usage(self):
        d = self.make_daemon(CONFIG)
        self.run_ticks(d, 600)
        self.assertEqual(self.used(d), 0)
        self.set_sessions({"2": session("alice", 1001, cls="manager")})
        self.run_ticks(d, 600, offset=615)
        self.assertEqual(self.used(d), 0)

    def test_session_with_mismatched_uid_ignored(self):
        self.set_sessions({"2": session("alice", 4242)})
        d = self.make_daemon(CONFIG)
        self.run_ticks(d, 120)
        self.assertEqual(self.used(d), 0)

    def test_gap_between_ticks_is_capped(self):
        self.set_sessions({"2": session("alice", 1001)})
        d = self.make_daemon(CONFIG)
        d.tick(now=START, mono=0.0)
        d.tick(now=START + timedelta(hours=2), mono=7200.0)  # e.g. resumed from suspend
        self.assertEqual(self.used(d, day=START), 45)

    def test_new_day_resets_usage(self):
        self.set_sessions({"2": session("alice", 1001)})
        d = self.make_daemon(CONFIG)
        self.run_ticks(d, 120)
        tomorrow = START + timedelta(days=1)
        d.tick(now=tomorrow, mono=135.0)
        self.assertEqual(self.used(d, day=tomorrow), 15)

    def test_failed_terminate_is_retried(self):
        self.set_sessions({"2": session("alice", 1001)}, fail=["terminate-user"])
        d = self.make_daemon(CONFIG.replace("daily_minutes = 10", "daily_minutes = 0"))
        with self.assertLogs("kidtime", "ERROR"):
            self.run_ticks(d, 60)
        self.assertGreaterEqual(len(self.terminate_calls()), 2)

    def test_loginctl_failure_does_not_crash(self):
        self.set_sessions({}, fail=["list-sessions"])
        d = self.make_daemon(CONFIG)
        with self.assertLogs("kidtime", "ERROR"):
            d.tick(now=START, mono=0)


if __name__ == "__main__":
    unittest.main()
