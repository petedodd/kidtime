#!/usr/bin/env bash
# Remove kidtime. Config and usage state are kept unless --purge is given.
set -euo pipefail

PREFIX=/usr/local
LIBDIR=$PREFIX/lib/kidtime
BIN=$PREFIX/bin/kidtime
CONFDIR=/etc/kidtime
STATEDIR=/var/lib/kidtime
UNIT=/etc/systemd/system/kidtime.service
AUTOSTART=/etc/xdg/autostart/kidtime-tray.desktop

PURGE=0
for arg in "$@"; do
    case $arg in
        --purge) PURGE=1 ;;
        -h|--help) echo "Usage: sudo $0 [--purge]   (--purge also removes $CONFDIR and $STATEDIR)"; exit 0 ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done

[[ $EUID -eq 0 ]] || { echo "error: run as root: sudo $0" >&2; exit 1; }

if [[ -e $UNIT ]]; then
    echo "==> Stopping and disabling kidtime.service"
    systemctl disable --now kidtime.service 2>/dev/null || true
    rm -f "$UNIT"
    systemctl daemon-reload
fi

echo "==> Removing $BIN and $LIBDIR"
rm -f "$BIN" "$AUTOSTART"
rm -rf "$LIBDIR"

if ((PURGE)); then
    echo "==> Removing $CONFDIR and $STATEDIR"
    rm -rf "$CONFDIR" "$STATEDIR"
else
    echo "Kept $CONFDIR and $STATEDIR (use --purge to remove)."
fi
echo "kidtime uninstalled."
