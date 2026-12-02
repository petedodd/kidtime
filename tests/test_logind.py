import unittest

from kidtime.logind import Logind, LoginctlError

from helpers import FakeLoginctlTestCase, session


class LogindTests(FakeLoginctlTestCase):
    def test_lists_and_parses_sessions(self):
        self.set_sessions({
            "2": session("alice", 1001, display=":0", type_="x11"),
            "c3": session("bob", 1002, type_="tty", tty="tty3", state="online"),
        })
        sessions = {s.id: s for s in Logind(self.loginctl).sessions()}
        self.assertEqual(set(sessions), {"2", "c3"})
        alice = sessions["2"]
        self.assertEqual((alice.name, alice.uid, alice.type, alice.display), ("alice", 1001, "x11", ":0"))
        self.assertTrue(alice.active)
        self.assertEqual(sessions["c3"].tty, "tty3")
        self.assertFalse(sessions["c3"].active)

    def test_counts_filters_non_user_sessions(self):
        self.set_sessions({
            "1": session("alice", 1001),
            "2": session("alice", 1001, cls="manager"),  # user@.service, systemd >= 256
            "3": session("gdm", 120, cls="greeter"),
            "4": session("alice", 1001, state="closing"),
            "5": session("alice", 1001, state="online"),
        })
        sessions = {s.id: s for s in Logind(self.loginctl).sessions()}
        self.assertEqual({i for i, s in sessions.items() if s.counts("any")}, {"1", "5"})
        self.assertEqual({i for i, s in sessions.items() if s.counts("active")}, {"1"})

    def test_terminate_user(self):
        self.set_sessions({"1": session("alice", 1001), "2": session("bob", 1002)})
        Logind(self.loginctl).terminate_user("alice")
        self.assertEqual(self.terminate_calls(), [["terminate-user", "alice"]])
        self.assertEqual([s.name for s in Logind(self.loginctl).sessions()], ["bob"])

    def test_failures_raise(self):
        self.set_sessions({}, fail=["terminate-user", "list-sessions"])
        with self.assertRaises(LoginctlError):
            Logind(self.loginctl).terminate_user("alice")
        with self.assertRaises(LoginctlError):
            Logind(self.loginctl).sessions()

    def test_missing_binary(self):
        with self.assertRaises(LoginctlError):
            Logind("/nonexistent/loginctl").sessions()


if __name__ == "__main__":
    unittest.main()
