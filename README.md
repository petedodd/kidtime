# kidtime

Per-user login time limits for Linux, enforced through systemd-logind (`loginctl`).
No PAM changes: kidtime watches sessions and ends them when time runs out.

- Allowed hours and a daily minute budget per user, with weekday/weekend/per-day overrides
- Warnings at 5 and 1 minutes (desktop popup via `notify-send`, and a message on text terminals)
- `loginctl terminate-user` when time runs out; logging in again with no time left gets a short grace notice and is logged out again
- `kidtime status`, `kidtime extend`, `kidtime reset`, `kidtime check`
- Dry-run mode, on by default after install

Tested on CachyOS/Arch. The installer also handles Debian, Ubuntu and Linux Mint (plus Fedora and openSUSE). Needs systemd, Python ≥ 3.8, `setpriv` (util-linux) and `notify-send` (libnotify).

## Safety rules

kidtime will never act on an account that is:

- not listed as a `[user NAME]` section in the config,
- below UID 1000 (`min_uid` can only raise this), or `nobody`/an overflow UID,
- a member of `sudo` or `wheel` (always), or of any other group in `protected_groups` (default also `admin`).

These are checked again right before every termination. The service refuses to start if the config is not root-owned or is writable by group/others, so a child can't edit it.

## Install / uninstall

```sh
sudo ./install.sh            # --no-deps, --no-start
sudo ./uninstall.sh          # keeps /etc/kidtime and /var/lib/kidtime
sudo ./uninstall.sh --purge  # removes those too
```

Files: `/usr/local/lib/kidtime/`, `/usr/local/bin/kidtime`, `/etc/kidtime/kidtime.conf`,
`/etc/systemd/system/kidtime.service`, state in `/var/lib/kidtime/state.json`.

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
