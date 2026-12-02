import os
import shutil
import tempfile
import unittest
from datetime import datetime
from unittest import mock

from kidtime import tray
from kidtime.state import StateStore

from helpers import FakeUserDB

NOW = datetime(2026, 10, 12, 16, 0)  # Monday


class TrayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kidtime-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.conf = os.path.join(self.tmp, "kidtime.conf")
        with open(self.conf, "w") as f:
            f.write(f"[kidtime]\nstate_dir = {self.tmp}\n"
                    "[user alice]\ndaily_minutes = 60\n[user parent]\ndaily_minutes = 10\n")
        patcher = mock.patch.object(tray, "UserDB", FakeUserDB)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_icon_text(self):
        self.assertEqual(tray.icon_text(None), "")
        self.assertEqual(tray.icon_text(0), "0")
        self.assertEqual(tray.icon_text(30), "1")
        self.assertEqual(tray.icon_text(45 * 60), "45")
        self.assertEqual(tray.icon_text(59 * 60 + 1), "1h")
        self.assertEqual(tray.icon_text(150 * 60), "2h")

    def test_levels(self):
        self.assertEqual(tray.level(tray.TrayStatus(3600, "", False)), "ok")
        self.assertEqual(tray.level(tray.TrayStatus(600, "", False)), "low")
        self.assertEqual(tray.level(tray.TrayStatus(120, "", False)), "out")
        self.assertEqual(tray.level(tray.TrayStatus(None, "", False)), "unknown")

    def test_reads_remaining_time(self):
        with StateStore(self.tmp).transaction(NOW.date()) as state:
            state.user("alice").used_seconds = 15 * 60
        status = tray.read_status("alice", self.conf, NOW)
        self.assertEqual(status.seconds, 45 * 60)
        title, detail = tray.describe(status, NOW)
        self.assertEqual(title, "kidtime: 45 minutes left")
        self.assertIn("logged out at 16:45", detail)

    def test_not_limited_users_get_nothing(self):
        for user in ("bob", "parent"):  # not in config; protected admin
            with self.assertRaises(tray.NotLimited):
                tray.read_status(user, self.conf, NOW)


if __name__ == "__main__":
    unittest.main()
