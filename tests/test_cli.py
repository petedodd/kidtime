import contextlib
import io
import json
import os
import unittest
from datetime import date
from unittest import mock

from kidtime import cli
from kidtime.state import StateStore

from helpers import FakeLoginctlTestCase, FakeUserDB, session

REAL_REQUIRE_ROOT = cli.require_root


class CLITests(FakeLoginctlTestCase):
    def setUp(self):
        super().setUp()
        self.state_dir = os.path.join(self.tmp, "state")
        self.config = os.path.join(self.tmp, "kidtime.conf")
        with open(self.config, "w") as f:
            f.write(f"[kidtime]\nstate_dir = {self.state_dir}\n"
                    "[user alice]\ndaily_minutes = 60\n"
                    "[user parent]\ndaily_minutes = 60\n")
        for patcher in (mock.patch.object(cli, "UserDB", FakeUserDB),
                        mock.patch.object(cli, "require_root", lambda: None),
                        mock.patch.dict(os.environ, {"KIDTIME_LOGINCTL": self.loginctl})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["-c", self.config, *args])
        return rc, out.getvalue(), err.getvalue()

    def alice_state(self):
        return StateStore(self.state_dir).read(date.today()).user("alice")

    def test_status(self):
        self.set_sessions({"2": session("alice", 1001)})
        rc, out, _ = self.run_cli("status")
        self.assertEqual(rc, 0)
        self.assertIn("alice: used 0m of 1h00m", out)
        self.assertIn("sessions 1", out)
        self.assertIn("parent: IGNORED - member of admin group(s): wheel", out)

    def test_status_json(self):
        rc, out, _ = self.run_cli("status", "--json", "alice")
        self.assertEqual(rc, 0)
        row = json.loads(out)["users"][0]
        self.assertEqual((row["user"], row["managed"], row["daily_minutes"]), ("alice", True, 60))

    def test_status_unknown_user(self):
        rc, _, err = self.run_cli("status", "mallory")
        self.assertEqual(rc, 2)
        self.assertIn("not in config", err)

    def test_extend_and_reset(self):
        rc, out, _ = self.run_cli("extend", "alice", "30")
        self.assertEqual(rc, 0)
        self.assertIn("+30 minutes", out)
        self.assertEqual(self.alice_state().extra_minutes, 30)
        self.run_cli("extend", "alice", "-10")
        self.assertEqual(self.alice_state().extra_minutes, 20)
        rc, _, _ = self.run_cli("extend", "alice", "15", "--anytime")
        self.assertEqual(rc, 0)
        self.assertGreater(self.alice_state().override_until, 0)
        rc, _, _ = self.run_cli("reset", "alice")
        self.assertEqual(rc, 0)
        self.assertEqual(self.alice_state().extra_minutes, 0)

    def test_extend_refuses_protected_or_unknown_users(self):
        for user in ("parent", "bob"):
            rc, _, err = self.run_cli("extend", user, "10")
            self.assertEqual(rc, 2, user)
        self.assertFalse(os.path.exists(os.path.join(self.state_dir, "state.json")))

    def test_check(self):
        rc, out, _ = self.run_cli("check")
        self.assertEqual(rc, 0)
        self.assertIn("user alice: managed (UID 1001)", out)
        self.assertIn("user parent: IGNORED", out)

    def test_bad_config_reported(self):
        with open(self.config, "a") as f:
            f.write("bogus = 1\n")
        rc, _, err = self.run_cli("check")
        self.assertEqual(rc, 2)
        self.assertIn("unknown setting", err)

    def test_root_required_for_changes(self):
        with mock.patch.object(cli, "require_root", REAL_REQUIRE_ROOT), \
                mock.patch.object(cli.os, "geteuid", return_value=1000):
            rc, _, err = self.run_cli("extend", "alice", "5")
        self.assertEqual(rc, 2)
        self.assertIn("root", err)


class FormatTests(unittest.TestCase):
    def test_fmt_duration(self):
        self.assertEqual(cli.fmt_duration(None), "unlimited")
        self.assertEqual(cli.fmt_duration(42), "42s")
        self.assertEqual(cli.fmt_duration(300), "5m")
        self.assertEqual(cli.fmt_duration(3900), "1h05m")


if __name__ == "__main__":
    unittest.main()
