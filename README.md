# kidtime

Per-user login time limits for Linux, enforced through systemd-logind (`loginctl`).
No PAM changes: kidtime watches sessions and ends them when time runs out.

- Allowed hours and a daily minute budget per user, with weekday/weekend/per-day overrides
- Warnings at 5 and 1 minutes (desktop popup via `notify-send`, and a message on text terminals)
- Remaining time shown as a panel/tray icon (green, then amber under 15 minutes, red under 5)
- When time runs out the desktop is asked to log out normally, so the login screen comes back
  for the next person; `loginctl terminate-user` only if that hasn't worked after 20 seconds
- Logging in again with no time left gets a short grace notice and is logged out again
- `kidtime status`, `kidtime extend`, `kidtime reset`, `kidtime check`
- Dry-run mode, on by default after install

Tested on CachyOS/Arch. The installer also handles Debian, Ubuntu and Linux Mint (plus Fedora and openSUSE). Needs systemd, Python ≥ 3.8, `setpriv` (util-linux), `notify-send` (libnotify), `dbus-send` and, for the panel icon, PyQt6 (or PySide6/PyQt5).

kidtime is a personal project, provided without warranty. It runs as root and ends login
sessions, which can lose unsaved work, so try it in dry-run mode first. It works entirely on
the local machine and makes no network connections, apart from installing missing packages
with your package manager during install.

## Safety rules

kidtime will never act on an account that is:

- not listed as a `[user NAME]` section in the config,
- below UID 1000 (`min_uid` can only raise this), or `nobody`/an overflow UID,
- a member of `sudo` or `wheel` (always), or of any other group in `protected_groups` (default also `admin`).

These are checked again right before every termination. The service refuses to start if the config is not root-owned or is writable by group/others, so a child can't edit it.

## Install / uninstall

```sh
git clone https://github.com/petedodd/kidtime.git
cd kidtime
sudo ./install.sh            # --no-deps, --no-start, --no-tray
sudo ./uninstall.sh          # keeps /etc/kidtime and /var/lib/kidtime
sudo ./uninstall.sh --purge  # removes those too
```

Files: `/usr/local/lib/kidtime/`, `/usr/local/bin/kidtime`, `/etc/kidtime/kidtime.conf`,
`/etc/systemd/system/kidtime.service`, `/etc/xdg/autostart/kidtime-tray.desktop`,
state in `/var/lib/kidtime/state.json`.

## Configure

Edit `/etc/kidtime/kidtime.conf` (see `config/kidtime.conf.example`):

```ini
[kidtime]
dry_run = yes

[user alice]
daily_minutes = 120
daily_minutes.weekend = 180
allowed_hours = 07:00-08:00, 15:00-20:00
allowed_hours.weekend = 08:00-21:00
```

Run `sudo kidtime check`, watch `journalctl -u kidtime -f`, then set `dry_run = no`.
Config changes are picked up automatically (or `systemctl reload kidtime`).

Time counts while the user has any real login session (graphical, tty or ssh), including a
locked screen. Set `count_sessions = active` to count only the foreground session.

## Use

```sh
kidtime status                       # anyone can run this
sudo kidtime extend alice 30         # 30 extra minutes today
sudo kidtime extend alice -15        # take 15 away
sudo kidtime extend alice 30 --anytime   # also lets her log in outside allowed hours for 30 min
sudo kidtime reset alice             # clear today's usage and extensions
```

Usage resets at midnight. Time spent suspended is not counted.

## Panel icon

Every user's desktop session starts `kidtime tray` (from `/etc/xdg/autostart`). It exits
straight away for anyone kidtime doesn't limit. For a limited user it shows minutes left
(`45`), or whole hours over an hour (`2h`), with the exact time and logout time on hover.
It is hidden on days with no limit.

It is a standard tray icon: native on KDE Plasma and Cinnamon (Linux Mint). On GNOME it
needs the AppIndicator extension, which Ubuntu enables by default. If Plasma tucks it
into the hidden-icons arrow, right-click the tray > Configure System Tray > Entries and
set kidtime to "Always shown".

## Logging out

When time is up, kidtime first asks the desktop to log out over D-Bus, the same as
choosing "Log out" without a confirmation (KDE Plasma, GNOME, Cinnamon, MATE and Xfce are
supported). Applications can still save or ask about unsaved work. If the session is still
there after `logout_timeout` seconds (default 20), it is ended with `loginctl terminate-user`.

Forcing a desktop session closed can leave the screen black: the display stays on the dead
session's virtual terminal, or the login screen doesn't come back. So after any logout,
kidtime watches that seat (`recover_login_screen = yes`):

- if nothing is in the foreground, it switches to the login screen (`loginctl activate`),
  or to another user's (locked) session on that seat if there is no login screen;
- if after 30 seconds there is still no login screen and nobody else is on that seat, it
  restarts the display manager. This never happens while another session is on that seat.

What happened is logged: `journalctl -u kidtime | grep seat`. If a black screen still
happens, check whether Ctrl+Alt+F1 (or F2) brings the login screen back. Then include
`journalctl -b -u kidtime -u sddm` (or `-u gdm`/`-u lightdm`) in a
[GitHub issue](https://github.com/petedodd/kidtime/issues), after removing any usernames or
other details you don't want to be public.

## Tests

```sh
python3 -m unittest discover -s tests
```

The tests run against `tests/fake_loginctl.py`, a stand-in `loginctl` backed by a JSON file,
with a fake user database and a notifier that only records messages. They need no root and
touch no real sessions.

## Limits

Without PAM, a login can't be blocked before it happens. A user with no time left can log in but is
logged out after `grace_seconds` (30 by default). This is a parental-control tool, not a security
boundary against someone who has root.

## License

Copyright (C) 2026 PJ Dodd

kidtime is free software: you can redistribute it and/or modify it under the terms of the
GNU General Public License as published by the Free Software Foundation, either version 3 of
the License, or (at your option) any later version. It comes with no warranty. See
[LICENSE](LICENSE) for the full text.
