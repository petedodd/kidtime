import os
import tempfile
import unittest

from kidtime.config import ConfigError, check_config_permissions, format_hours, parse_config


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        cfg = parse_config("")
        self.assertEqual(cfg.users, {})
        self.assertFalse(cfg.dry_run)
        self.assertEqual(cfg.warn_minutes, [5, 1])
        self.assertIn("wheel", cfg.protected_groups)
        self.assertIn("sudo", cfg.protected_groups)

    def test_general_settings(self):
        cfg = parse_config("[kidtime]\ndry_run = yes\npoll_seconds = 10\nwarn_minutes = 1, 10, 5\n"
                           "count_sessions = active\nmin_uid = 2000\n")
        self.assertTrue(cfg.dry_run)
        self.assertEqual(cfg.poll_seconds, 10)
        self.assertEqual(cfg.warn_minutes, [10, 5, 1])
        self.assertEqual(cfg.count_sessions, "active")
        self.assertEqual(cfg.min_uid, 2000)

    def test_sudo_and_wheel_cannot_be_unprotected(self):
        cfg = parse_config("[kidtime]\nprotected_groups = admins\n")
        self.assertEqual(set(cfg.protected_groups), {"admins", "sudo", "wheel"})

    def test_min_uid_cannot_be_lowered(self):
        with self.assertRaises(ConfigError):
            parse_config("[kidtime]\nmin_uid = 500\n")

    def test_per_day_overrides_most_specific_wins(self):
        cfg = parse_config(
            "[user alice]\n"
            "allowed_hours.sat = 09:00-10:00\n"  # before the general key on purpose
            "daily_minutes = 60\n"
            "daily_minutes.weekend = 120\n"
            "daily_minutes.sun = unlimited\n"
            "allowed_hours = 07:00-12:00, 11:00-13:00, 15:00-20:00  # comment\n"
            "allowed_hours.weekend = any\n"
        )
        p = cfg.users["alice"]
        self.assertEqual(p.minutes["mon"], 60)
        self.assertEqual(p.minutes["sat"], 120)
        self.assertIsNone(p.minutes["sun"])
        self.assertEqual(p.hours["mon"], [(420, 780), (900, 1200)])  # overlap merged
        self.assertEqual(p.hours["sat"], [(540, 600)])
        self.assertIsNone(p.hours["sun"])

    def test_hours_none_and_midnight_end(self):
        cfg = parse_config("[user alice]\nallowed_hours = none\nallowed_hours.fri = 20:00-24:00\n")
        self.assertEqual(cfg.users["alice"].hours["mon"], [])
        self.assertEqual(cfg.users["alice"].hours["fri"], [(1200, 1440)])

    def test_errors(self):
        bad = [
            "[user alice]\nallowed_hours = 20:00-02:00\n",  # crosses midnight
            "[user alice]\nallowed_hours = 7-8\n",
            "[user alice]\nallowed_hours = 25:00-26:00\n",
            "[user alice]\ndaily_minutes = lots\n",
            "[user alice]\ndaily_minutes.funday = 5\n",
            "[user alice]\nbedtime = 9\n",
            "[user ../etc]\ndaily_minutes = 5\n",
            "[kidtime]\npoll_seconds = 120\n",
            "[kidtime]\ntypo = 1\n",
            "[kidtime]\ndry_run = maybe\n",
            "[someone]\n",
            "[DEFAULT]\ndaily_minutes = 5\n",
            "[user alice]\n[user alice]\n",
        ]
        for text in bad:
            with self.subTest(text=text), self.assertRaises(ConfigError):
                parse_config(text)

    def test_format_hours(self):
        self.assertEqual(format_hours(None), "any time")
        self.assertEqual(format_hours([]), "none")
        self.assertEqual(format_hours([(420, 480), (1200, 1440)]), "07:00-08:00, 20:00-24:00")

    @unittest.skipIf(os.geteuid() == 0, "file would be root-owned")
    def test_permission_check_rejects_user_owned_config(self):
        with tempfile.NamedTemporaryFile("w", suffix=".conf") as f:
            with self.assertRaisesRegex(ConfigError, "owned by root"):
                check_config_permissions(f.name)


if __name__ == "__main__":
    unittest.main()
