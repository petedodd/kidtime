import json
import logging
import os
import shutil
import stat
import sys
import tempfile
import unittest

from kidtime.logind import Session
from kidtime.notify import Notifier
from kidtime.safety import Account

logging.getLogger("kidtime").addHandler(logging.NullHandler())

ALICE = Account("alice", 1001, 1001, "/home/alice", frozenset({"alice"}))

# Stand-in for setpriv: skip its --options and run the rest.
FAKE_SETPRIV = """#!{py}
import os, sys
args = sys.argv[1:]
while args and args[0].startswith("--"):
    args.pop(0)
os.execv(args[0], args)
"""
# Stand-in for dbus-send: answers per destination from $FAKE_DBUS (JSON), logs calls.
FAKE_DBUS = """#!{py}
import json, os, sys
cfg = json.load(open(os.environ.get("FAKE_DBUS_CFG", "{cfg}")))
dest = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--dest="))
with open("{log}", "a") as f:
    f.write(json.dumps([sys.argv[1:], os.environ["DBUS_SESSION_BUS_ADDRESS"]]) + "\\n")
answer = cfg.get(dest, "org.freedesktop.DBus.Error.ServiceUnknown")
if answer:
    print("Error " + answer + ": ...", file=sys.stderr)
    sys.exit(1)
"""


def gui(type_="wayland"):
    return Session("2", "alice", 1001, "active", "user", type_, False, True, "", "", "seat0")


class RequestLogoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kidtime-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.cfg = os.path.join(self.tmp, "dbus.json")
        self.log = os.path.join(self.tmp, "calls")
        paths = {}
        for name, text in (("setpriv", FAKE_SETPRIV), ("dbus-send", FAKE_DBUS)):
            paths[name] = os.path.join(self.tmp, name)
            with open(paths[name], "w") as f:
                f.write(text.format(py=sys.executable, cfg=self.cfg, log=self.log))
            os.chmod(paths[name], stat.S_IRWXU)
        self.notifier = Notifier(notify_send="/bin/true", setpriv=paths["setpriv"],
                                 dbus_send=paths["dbus-send"])

    def answers(self, mapping):
        with open(self.cfg, "w") as f:
            json.dump(mapping, f)

    def dests(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            calls = [json.loads(line) for line in f]
        for argv, bus in calls:
            self.assertEqual(bus, "unix:path=/run/user/1001/bus")
        return [next(a[7:] for a in argv if a.startswith("--dest=")) for argv, _ in calls]

    def test_kde_answers_first(self):
        self.answers({"org.kde.Shutdown": ""})
        self.assertTrue(self.notifier.request_logout(ALICE, [gui()]))
        self.assertEqual(self.dests(), ["org.kde.Shutdown"])

    def test_falls_through_to_gnome_session_manager(self):
        self.answers({"org.gnome.SessionManager": ""})
        self.assertTrue(self.notifier.request_logout(ALICE, [gui("x11")]))
        self.assertEqual(self.dests(), ["org.kde.Shutdown", "org.kde.ksmserver",
                                        "org.gnome.SessionManager"])

    def test_no_reply_counts_as_logging_out(self):
        self.answers({"org.kde.Shutdown": "org.freedesktop.DBus.Error.NoReply"})
        self.assertTrue(self.notifier.request_logout(ALICE, [gui()]))

    def test_nothing_answers(self):
        self.answers({})
        self.assertFalse(self.notifier.request_logout(ALICE, [gui()]))
        self.assertEqual(len(self.dests()), 4)

    def test_text_sessions_are_not_asked(self):
        self.answers({"org.kde.Shutdown": ""})
        self.assertFalse(self.notifier.request_logout(ALICE, [gui("tty")]))
        self.assertEqual(self.dests(), [])


if __name__ == "__main__":
    unittest.main()
