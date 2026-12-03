#!/usr/bin/env bash
# Remove Gorgon Halo Power.  Keeps RyzenAdj (it may be used by other tools).
set -euo pipefail

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    echo "Run with sudo: sudo ./uninstall.sh [--purge]" >&2
    exit 1
fi

systemctl disable --now gorgonhalopowerd 2>/dev/null || true
rm -f /etc/systemd/system/gorgonhalopowerd.service
systemctl daemon-reload

rm -f /usr/local/bin/gorgonhalopower /usr/local/bin/gorgonhalopowerctl \
      /usr/local/bin/gorgonhalopowerd /usr/local/bin/gorgonhalopower-tray
rm -f /usr/local/bin/gorgon-halo-power /usr/local/bin/gorgon-halo-powerctl \
      /usr/local/bin/gorgon-halo-power-tray
rm -rf /opt/gorgonhalopower
rm -f /usr/share/applications/ro.solitarium.GorgonHaloPower.desktop
rm -f /usr/share/icons/hicolor/scalable/apps/ro.solitarium.GorgonHaloPower.svg
rm -rf /etc/gorgonhalopower

TARGET_USER="${SUDO_USER:-}"
if [[ -z "$TARGET_USER" || "$TARGET_USER" == "root" ]]; then
    if [[ -n "${PKEXEC_UID:-}" ]]; then
        TARGET_USER="$(getent passwd "$PKEXEC_UID" | cut -d: -f1)"
    fi
fi
if [[ -n "$TARGET_USER" && "$TARGET_USER" != "root" ]]; then
    TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"
    if [[ -n "$TARGET_HOME" ]]; then
        rm -f "$TARGET_HOME/.config/autostart/ro.solitarium.GorgonHaloPower.desktop"
    fi
    TARGET_UID="$(id -u "$TARGET_USER")"
    LOCK="/run/user/$TARGET_UID/gorgonhalopower-tray.lock"
    if [[ -f "$LOCK" ]]; then
        pid="$(cat "$LOCK" 2>/dev/null || true)"
        if [[ -n "$pid" ]]; then
            kill "$pid" 2>/dev/null || true
        fi
    fi
fi

if [[ "${1:-}" == "--purge" ]]; then
    rm -rf /var/lib/gorgonhalopower
fi

update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true
echo "Gorgon Halo Power has been uninstalled."
