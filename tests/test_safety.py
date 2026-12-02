import unittest

from kidtime.config import parse_config
from kidtime.safety import Account, check_target

from helpers import FakeUserDB

CONFIG = parse_config(
    "[user alice]\ndaily_minutes = 60\n"
    "[user parent]\ndaily_minutes = 60\n"
    "[user sudoer]\ndaily_minutes = 60\n"
    "[user daemon]\ndaily_minutes = 60\n"
    "[user ghost]\ndaily_minutes = 60\n"
)


class SafetyTests(unittest.TestCase):
    def check(self, name, config=CONFIG):
        return check_target(name, config, FakeUserDB())

    def test_regular_child_is_managed(self):
        account, reason = self.check("alice")
        self.assertEqual(account.uid, 1001)
        self.assertEqual(reason, "")

    def test_not_in_config(self):
        self.assertEqual(self.check("bob"), (None, "not listed in the config"))

    def test_wheel_member_protected(self):
        account, reason = self.check("parent")
        self.assertIsNone(account)
        self.assertIn("wheel", reason)

    def test_sudo_member_protected(self):
        account, reason = self.check("sudoer")
        self.assertIsNone(account)
        self.assertIn("sudo", reason)

    def test_system_uid_protected(self):
        account, reason = self.check("daemon")
        self.assertIsNone(account)
        self.assertIn("UID 2", reason)

    def test_nobody_protected(self):
        userdb = FakeUserDB({"nobody": Account("nobody", 65534, 65534, "/", frozenset())})
        config = parse_config("[user nobody]\ndaily_minutes = 5\n")
        self.assertIsNone(check_target("nobody", config, userdb)[0])

    def test_missing_user(self):
        self.assertEqual(self.check("ghost"), (None, "no such user"))

    def test_raised_min_uid(self):
        config = parse_config("[kidtime]\nmin_uid = 1002\n[user alice]\ndaily_minutes = 5\n")
        self.assertIsNone(self.check("alice", config)[0])

    def test_custom_protected_group(self):
        config = parse_config("[kidtime]\nprotected_groups = users\n[user alice]\n")
        account, reason = self.check("alice", config)
        self.assertIsNone(account)
        self.assertIn("users", reason)


if __name__ == "__main__":
    unittest.main()
