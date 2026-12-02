"""A stand-in for loginctl, driven by a JSON file named in $FAKE_LOGINCTL_DB.

The JSON holds {"sessions": {id: {property: value}}, "calls": [[argv...]], "fail": [cmd]}.
and "seats": {seat: active session id}. Every invocation is appended to "calls";
terminate-user removes the user's sessions. Invoked as ["systemctl", ...] it stands in
for systemctl and only records the call.
"""
import json
import os
import sys


def main(argv):
    path = os.environ["FAKE_LOGINCTL_DB"]
    with open(path) as f:
        db = json.load(f)
    args = [a for a in argv if a not in ("--no-pager", "--no-legend")]
    db.setdefault("calls", []).append(args)
    sessions = db.setdefault("sessions", {})
    rc = 0
    cmd = args[0] if args else ""
    if cmd in db.get("fail", []):
        print(f"Failed to {cmd}: Access denied", file=sys.stderr)
        rc = 1
    elif cmd == "list-sessions":
        for sid, p in sessions.items():
            print(f"{sid} {p.get('User', '')} {p.get('Name', '')} seat0 {p.get('TTY') or '-'}")
    elif cmd == "show-session":
        sid, props = args[1], [args[i + 1] for i, a in enumerate(args) if a == "-p"]
        if sid not in sessions:
            print(f"Failed to get session path: No session '{sid}' known", file=sys.stderr)
            rc = 1
        else:
            for prop in props:
                print(f"{prop}={sid if prop == 'Id' else sessions[sid].get(prop, '')}")
    elif cmd == "terminate-user":
        for sid in [s for s, p in sessions.items() if p.get("Name") == args[1]]:
            del sessions[sid]
    elif cmd == "show-seat":
        print(db.get("seats", {}).get(args[1], ""))  # only "-p ActiveSession --value" is used
    elif cmd == "activate":
        if args[1] not in sessions:
            print(f"No session '{args[1]}' known", file=sys.stderr)
            rc = 1
        else:
            db.setdefault("seats", {})[sessions[args[1]].get("Seat", "")] = args[1]
    elif cmd == "systemctl":
        pass
    else:
        print(f"Unknown command verb '{cmd}'.", file=sys.stderr)
        rc = 1
    with open(path, "w") as f:
        json.dump(db, f)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
