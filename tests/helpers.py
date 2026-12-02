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
        self.logout_requests = []
        self.logout_ok = False  # whether a desktop "accepts" logout requests
        self.on_logout = None  # called with the account name when one is accepted

    def notify(self, account, sessions, title, body):
        self.sent.append((account.name, title, body))

    def request_logout(self, account, sessions):
        self.logout_requests.append(account.name)
        if self.logout_ok and self.on_logout:
            self.on_logout(account.name)
        return self.logout_ok


def session(name, uid, state="active", cls="user", type_="wayland", tty="", display="",
            seat="seat0"):
    return {"Name": name, "User": str(uid), "State": state, "Class": cls, "Type": type_,
            "Remote": "no", "Active": "yes" if state == "active" else "no",
            "TTY": tty, "Display": display, "Seat": seat if cls in ("user", "greeter") else ""}


class FakeLoginctlTestCase(unittest.TestCase):
    """Provides self.tmp, a fake loginctl at self.loginctl, and helpers to drive it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kidtime-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.db_path = os.path.join(self.tmp, "loginctl.json")
        self.loginctl = os.path.join(self.tmp, "loginctl")
        self.systemctl = os.path.join(self.tmp, "systemctl")
        for path, prefix in ((self.loginctl, ""), (self.systemctl, "'systemctl', ")):
            with open(path, "w") as f:
                f.write(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {HERE!r})\n"
                        f"import fake_loginctl\nsys.exit(fake_loginctl.main([{prefix}*sys.argv[1:]]))\n")
            os.chmod(path, stat.S_IRWXU)
        os.environ["FAKE_LOGINCTL_DB"] = self.db_path
        self.addCleanup(os.environ.pop, "FAKE_LOGINCTL_DB", None)
        self.set_sessions({})

    def set_sessions(self, sessions, fail=(), active=None):
        """`active` is seat0's ActiveSession; by default the first user session there."""
        if active is None:
            active = next((i for i, p in sessions.items()
                           if p.get("Seat") == "seat0" and p.get("Class") == "user"), "")
        with open(self.db_path, "w") as f:
            json.dump({"sessions": sessions, "calls": [], "fail": list(fail),
                       "seats": {"seat0": active}}, f)

    def update_db(self, fn):
        db = self.db()
        fn(db)
        with open(self.db_path, "w") as f:
            json.dump(db, f)

    def calls(self, verb):
        return [c for c in self.db()["calls"] if c[0] == verb]

    def db(self):
        with open(self.db_path) as f:
            return json.load(f)

    def terminate_calls(self):
        return [c for c in self.db()["calls"] if c[0] == "terminate-user"]

    def make_daemon(self, config_text, userdb=None, dry_run=False):
        config = parse_config(config_text)
        config.state_dir = os.path.join(self.tmp, "state")
        self.notifier = RecordingNotifier()
        return Daemon(config, Logind(self.loginctl, systemctl=self.systemctl), self.notifier, userdb or FakeUserDB(),
                      store=StateStore(config.state_dir), dry_run=dry_run, check_perms=False)
