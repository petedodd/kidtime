"""Shared test fixtures: fake loginctl, fake user database, recording notifier."""
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

from kidtime.config import parse_config
from kidtime.daemon import Daemon
from kidtime.logind import Logind
from kidtime.safety import Account
from kidtime.state import StateStore

HERE = os.path.dirname(os.path.abspath(__file__))


class FakeUserDB:
    def __init__(self, accounts=None):
        self.accounts = {
            "alice": Account("alice", 1001, 1001, "/home/alice", frozenset({"alice", "users"})),
            "bob": Account("bob", 1002, 1002, "/home/bob", frozenset({"bob"})),
            "parent": Account("parent", 1000, 1000, "/home/parent", frozenset({"parent", "wheel"})),
            "sudoer": Account("sudoer", 1003, 1003, "/home/sudoer", frozenset({"sudoer", "sudo"})),
            "daemon": Account("daemon", 2, 2, "/", frozenset({"daemon"})),
        }
        if accounts:
            self.accounts.update(accounts)

    def lookup(self, name):
        return self.accounts.get(name)


class RecordingNotifier:
    def __init__(self):
        self.sent = []

    def notify(self, account, sessions, title, body):
        self.sent.append((account.name, title, body))


def session(name, uid, state="active", cls="user", type_="wayland", tty="", display=""):
    return {"Name": name, "User": str(uid), "State": state, "Class": cls, "Type": type_,
            "Remote": "no", "Active": "yes" if state == "active" else "no",
            "TTY": tty, "Display": display}


class FakeLoginctlTestCase(unittest.TestCase):
    """Provides self.tmp, a fake loginctl at self.loginctl, and helpers to drive it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kidtime-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.db_path = os.path.join(self.tmp, "loginctl.json")
        self.loginctl = os.path.join(self.tmp, "loginctl")
        with open(self.loginctl, "w") as f:
            f.write(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {HERE!r})\n"
                    "import fake_loginctl\nsys.exit(fake_loginctl.main(sys.argv[1:]))\n")
        os.chmod(self.loginctl, stat.S_IRWXU)
        os.environ["FAKE_LOGINCTL_DB"] = self.db_path
        self.addCleanup(os.environ.pop, "FAKE_LOGINCTL_DB", None)
        self.set_sessions({})

    def set_sessions(self, sessions, fail=()):
        with open(self.db_path, "w") as f:
            json.dump({"sessions": sessions, "calls": [], "fail": list(fail)}, f)

    def db(self):
        with open(self.db_path) as f:
            return json.load(f)

    def terminate_calls(self):
        return [c for c in self.db()["calls"] if c[0] == "terminate-user"]

    def make_daemon(self, config_text, userdb=None, dry_run=False):
        config = parse_config(config_text)
        config.state_dir = os.path.join(self.tmp, "state")
        self.notifier = RecordingNotifier()
        return Daemon(config, Logind(self.loginctl), self.notifier, userdb or FakeUserDB(),
                      store=StateStore(config.state_dir), dry_run=dry_run, check_perms=False)
