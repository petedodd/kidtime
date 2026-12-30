#!/usr/bin/env bash
# Install kidtime: Python package, CLI wrapper, config, and systemd service.
# Supports Arch-family (Arch, CachyOS, EndeavourOS, Manjaro), Debian-family
# (Debian, Ubuntu, Linux Mint, Pop!_OS), Fedora-family and openSUSE.
set -euo pipefail

PREFIX=/usr/local
LIBDIR=$PREFIX/lib/kidtime
BIN=$PREFIX/bin/kidtime
CONFDIR=/etc/kidtime
CONF=$CONFDIR/kidtime.conf
UNIT=/etc/systemd/system/kidtime.service
AUTOSTART=/etc/xdg/autostart/kidtime-tray.desktop
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

INSTALL_DEPS=1
START=1
TRAY=1

usage() {
    cat <<EOF
Usage: sudo $0 [--no-deps] [--no-start] [--no-tray]
  --no-deps   don't install missing packages (python3, libnotify, util-linux, PyQt6)
  --no-start  install and enable the service but don't start it
  --no-tray   don't show the remaining-time icon in limited users' panels
EOF
}

for arg in "$@"; do
    case $arg in
        --no-deps) INSTALL_DEPS=0 ;;
        --no-start) START=0 ;;
        --no-tray) TRAY=0 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown option: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root: sudo $0"
[[ -d /run/systemd/system ]] || die "systemd is not running; kidtime needs systemd-logind"

# --- distro detection -------------------------------------------------------
DISTRO_ID=unknown; DISTRO_NAME=unknown; ID_LIKE=""
if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    DISTRO_ID=${ID:-unknown}; DISTRO_NAME=${PRETTY_NAME:-$DISTRO_ID}
fi
FAMILY=unknown
for id in $DISTRO_ID ${ID_LIKE:-}; do
    case $id in
        arch|cachyos|endeavouros|manjaro|garuda|artix) FAMILY=arch; break ;;
        debian|ubuntu|linuxmint|pop|elementary|zorin|neon) FAMILY=debian; break ;;
        fedora|rhel|centos|rocky|almalinux|nobara) FAMILY=fedora; break ;;
        opensuse*|suse|sles) FAMILY=suse; break ;;
    esac
done
say "Detected $DISTRO_NAME (family: $FAMILY)"

# --- dependencies -------------------------------------------------------------
missing=()
command -v python3 >/dev/null || missing+=(python3)
command -v loginctl >/dev/null || die "loginctl not found; kidtime needs systemd-logind"
command -v setpriv >/dev/null || missing+=(setpriv)
command -v notify-send >/dev/null || missing+=(notify-send)
command -v dbus-send >/dev/null || missing+=(dbus-send)
have_qt() {
    command -v python3 >/dev/null && python3 -c 'import importlib.util as u, sys
sys.exit(not any(u.find_spec(m) for m in ("PyQt6", "PySide6", "PyQt5")))'
}
if ((TRAY)) && ! have_qt; then missing+=(PyQt6); fi

if ((${#missing[@]})); then
    if ((INSTALL_DEPS)); then
        say "Installing missing: ${missing[*]}"
        case $FAMILY in
            arch)   pacman -S --needed --noconfirm python libnotify util-linux dbus
                    if ((TRAY)); then pacman -S --needed --noconfirm python-pyqt6; fi ;;
            debian) apt-get update -qq && apt-get install -y python3 libnotify-bin util-linux dbus
                    # older Debian/Ubuntu ship setpriv as its own package
                    command -v setpriv >/dev/null || apt-get install -y setpriv
                    if ((TRAY)) && ! have_qt; then
                        apt-get install -y python3-pyqt6 || apt-get install -y python3-pyqt5
                    fi ;;
            fedora) dnf install -y python3 libnotify util-linux dbus-tools
                    if ((TRAY)); then dnf install -y python3-pyqt6; fi ;;
            suse)   zypper --non-interactive install python3 libnotify-tools util-linux dbus-1
                    if ((TRAY)); then zypper --non-interactive install python3-PyQt6; fi ;;
            *) die "don't know how to install ${missing[*]} on $DISTRO_NAME; install them and rerun with --no-deps" ;;
        esac
    else
        echo "warning: missing ${missing[*]} (desktop notifications, clean logouts or the" \
             "tray icon may not work)" >&2
    fi
fi
command -v python3 >/dev/null || die "python3 is required"

PYTHON=$(command -v python3)
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 8))' \
    || die "Python 3.8 or newer is required ($("$PYTHON" --version))"

# --- install files ----------------------------------------------------------
say "Installing package to $LIBDIR"
rm -rf "$LIBDIR"
install -d -m 0755 "$LIBDIR/kidtime"
install -m 0644 "$SRC"/kidtime/*.py "$LIBDIR/kidtime/"
install -m 0644 "$SRC/README.md" "$SRC/LICENSE" "$LIBDIR/"

say "Installing $BIN"
install -d -m 0755 "$(dirname "$BIN")"
cat >"$BIN" <<EOF
#!$PYTHON -I
import sys
sys.path.insert(0, "$LIBDIR")
from kidtime.cli import main
sys.exit(main())
EOF
chmod 0755 "$BIN"

install -d -m 0755 -o root -g root "$CONFDIR"
if [[ -e $CONF ]]; then
    say "Keeping existing $CONF"
else
    say "Installing example config to $CONF (dry_run = yes)"
    install -m 0644 -o root -g root "$SRC/config/kidtime.conf.example" "$CONF"
fi
chown root:root "$CONF"; chmod go-w "$CONF"

if ((TRAY)); then
    say "Installing panel icon autostart $AUTOSTART"
    install -D -m 0644 "$SRC/desktop/kidtime-tray.desktop" "$AUTOSTART"
    have_qt || echo "warning: no PyQt6/PySide6/PyQt5 found; the panel icon will not start" >&2
else
    rm -f "$AUTOSTART"
fi

say "Installing systemd unit"
install -m 0644 "$SRC/systemd/kidtime.service" "$UNIT"
systemctl daemon-reload
if ((START)); then
    systemctl enable kidtime.service
    systemctl restart kidtime.service  # restart also picks up new code on reinstall
else
    systemctl enable kidtime.service
fi

# --- summary ---------------------------------------------------------------
admin_groups=()
for g in wheel sudo admin; do getent group "$g" >/dev/null && admin_groups+=("$g"); done
say "Done."
cat <<EOF

Admin group(s) on this system: ${admin_groups[*]:-none found}
Members of sudo/wheel/admin and accounts with UID < 1000 are never limited.
Limited users see their remaining time in the panel from their next login.

Next steps:
  1. Edit $CONF and add a [user NAME] section per child.
  2. Check it:            sudo kidtime check
  3. Watch it (dry run):  journalctl -u kidtime -f
  4. When happy, set dry_run = no in $CONF (reloads automatically).

Everyday use:
  kidtime status
  sudo kidtime extend NAME 30          # 30 more minutes today
  sudo kidtime extend NAME 30 --anytime # ...even outside allowed hours
EOF
