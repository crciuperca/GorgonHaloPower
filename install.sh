#!/usr/bin/env bash
# Gorgon Halo Power installer.  Run from the repository root:
#   sudo ./install.sh [--no-ryzenadj|--with-ryzenadj]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="/opt/gorgonhalopower"
UNIT="/etc/systemd/system/gorgonhalopowerd.service"
DESKTOP="/usr/share/applications/ro.solitarium.GorgonHaloPower.desktop"
ICON="/usr/share/icons/hicolor/scalable/apps/ro.solitarium.GorgonHaloPower.svg"

WITH_RYZENADJ=""
for arg in "$@"; do
    case "$arg" in
        --with-ryzenadj) WITH_RYZENADJ=1 ;;
        --no-ryzenadj) WITH_RYZENADJ=0 ;;
        -h|--help)
            cat <<'EOF'
Usage: sudo ./install.sh [options]
  --with-ryzenadj   build and install RyzenAdj (recommended)
  --no-ryzenadj     skip RyzenAdj installation
EOF
            exit 0
            ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    echo "Run the installer with sudo: sudo ./install.sh" >&2
    exit 1
fi

TARGET_USER="${SUDO_USER:-}"
if [[ -z "$TARGET_USER" || "$TARGET_USER" == "root" ]]; then
    if [[ -n "${PKEXEC_UID:-}" ]]; then
        TARGET_USER="$(getent passwd "$PKEXEC_UID" | cut -d: -f1)"
    fi
fi
if [[ -z "$TARGET_USER" || "$TARGET_USER" == "root" ]]; then
    echo "Could not determine the desktop user. Run with sudo from your own account." >&2
    exit 1
fi
TARGET_UID="$(id -u "$TARGET_USER")"

echo "Installing Gorgon Halo Power for user $TARGET_USER (uid $TARGET_UID)."

if ! python3 -c "import gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1'); from gi.repository import Gtk, Adw" >/dev/null 2>&1; then
    echo "PyGObject/GTK4/libadwaita is missing. Installing dependencies..." >&2
    apt-get install -y python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 || {
        apt-get update
        apt-get install -y python3-gi gir1.2-gtk-4.0 gir1.2-adw-1
    }
fi
if ! python3 -c "import gi; gi.require_version('Gtk','3.0'); gi.require_version('AyatanaAppIndicator3','0.1'); from gi.repository import Gtk, AyatanaAppIndicator3" >/dev/null 2>&1; then
    echo "Status-bar icon support is missing. Installing dependencies..." >&2
    apt-get install -y python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 || {
        apt-get update
        apt-get install -y python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1
    }
fi

install -d -m 0755 "$APP_DIR"
chown root:root "$APP_DIR"
chmod 0755 "$APP_DIR"
rm -rf "$APP_DIR/gorgonhalopower"
cp -a "$SCRIPT_DIR/gorgonhalopower" "$APP_DIR/gorgonhalopower"
find "$APP_DIR/gorgonhalopower" -name '__pycache__' -type d -prune -exec rm -rf {} +
chown -R root:root "$APP_DIR/gorgonhalopower"
find "$APP_DIR/gorgonhalopower" -type d -exec chmod 0755 {} +
find "$APP_DIR/gorgonhalopower" -type f -exec chmod 0644 {} +

cat > /usr/local/bin/gorgonhalopower <<'EOF'
#!/bin/sh
exec env PYTHONPATH=/opt/gorgonhalopower /usr/bin/python3 -m gorgonhalopower "$@"
EOF
cat > /usr/local/bin/gorgonhalopowerctl <<'EOF'
#!/bin/sh
exec env PYTHONPATH=/opt/gorgonhalopower /usr/bin/python3 -m gorgonhalopower.cli "$@"
EOF
cat > /usr/local/bin/gorgonhalopowerd <<'EOF'
#!/bin/sh
exec env PYTHONPATH=/opt/gorgonhalopower /usr/bin/python3 -m gorgonhalopower.daemon "$@"
EOF
cat > /usr/local/bin/gorgonhalopower-tray <<'EOF'
#!/bin/sh
exec env PYTHONPATH=/opt/gorgonhalopower /usr/bin/python3 -m gorgonhalopower.tray "$@"
EOF
chmod 0755 /usr/local/bin/gorgonhalopower /usr/local/bin/gorgonhalopowerctl \
    /usr/local/bin/gorgonhalopowerd /usr/local/bin/gorgonhalopower-tray
ln -sf gorgonhalopower /usr/local/bin/gorgon-halo-power
ln -sf gorgonhalopowerctl /usr/local/bin/gorgon-halo-powerctl
ln -sf gorgonhalopower-tray /usr/local/bin/gorgon-halo-power-tray

if ! getent group gorgonhalopower >/dev/null; then
    groupadd --system gorgonhalopower
fi
usermod -aG gorgonhalopower "$TARGET_USER"

install -d -m 0755 /etc/gorgonhalopower
touch /etc/gorgonhalopower/allowed_uids
chmod 0644 /etc/gorgonhalopower/allowed_uids
chown root:root /etc/gorgonhalopower/allowed_uids
if ! grep -qx "$TARGET_UID" /etc/gorgonhalopower/allowed_uids; then
    echo "$TARGET_UID" >> /etc/gorgonhalopower/allowed_uids
fi

TARGET_GROUP="$(id -gn "$TARGET_USER")"
TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"
if [[ -n "$TARGET_HOME" && -d "$TARGET_HOME" ]]; then
    # The GNOME Shell extension replaces the GTK3 AppIndicator tray on GNOME.
    rm -f "$TARGET_HOME/.config/autostart/ro.solitarium.GorgonHaloPower.desktop"
    EXT_UUID="gorgon-halo-power@local"
    EXT_ROOT="$TARGET_HOME/.local/share/gnome-shell/extensions"
    EXT_DIR="$EXT_ROOT/$EXT_UUID"
    install -d -m 0755 -o "$TARGET_USER" -g "$TARGET_GROUP" "$EXT_ROOT"
    if install -d -m 0755 -o "$TARGET_USER" -g "$TARGET_GROUP" "$EXT_DIR" \
        && install -m 0644 -o "$TARGET_USER" -g "$TARGET_GROUP" \
            "$SCRIPT_DIR/data/gnome-extension/$EXT_UUID/"* "$EXT_DIR/"; then
        chown -R "$TARGET_USER:$TARGET_GROUP" "$EXT_DIR"
        TARGET_RUNTIME="/run/user/$TARGET_UID"
        if [[ -S "$TARGET_RUNTIME/bus" ]]; then
            CURRENT="$(runuser -u "$TARGET_USER" -- env \
                XDG_RUNTIME_DIR="$TARGET_RUNTIME" \
                DBUS_SESSION_BUS_ADDRESS="unix:path=$TARGET_RUNTIME/bus" \
                gsettings get org.gnome.shell enabled-extensions 2>/dev/null || true)"
            if [[ -n "$CURRENT" ]]; then
                NEW="$(python3 - "$CURRENT" <<'PY'
import ast
import sys

raw = sys.argv[1].strip()
if raw.startswith("@as "):
    raw = raw[4:]
try:
    values = ast.literal_eval(raw)
except Exception:
    values = []
if not isinstance(values, list):
    values = []
values = [item for item in values if item != "gorgon-halo-power@local"]
values.append("gorgon-halo-power@local")
print("[" + ",".join(repr(item) for item in values) + "]")
PY
)"
                runuser -u "$TARGET_USER" -- env \
                    XDG_RUNTIME_DIR="$TARGET_RUNTIME" \
                    DBUS_SESSION_BUS_ADDRESS="unix:path=$TARGET_RUNTIME/bus" \
                    gsettings set org.gnome.shell enabled-extensions "$NEW" >/dev/null 2>&1 || true
            fi
        fi
    else
        echo "Could not install the GNOME Shell extension." >&2
    fi
fi

install -m 0644 "$SCRIPT_DIR/data/gorgonhalopowerd.service" "$UNIT"
install -m 0644 "$SCRIPT_DIR/data/ro.solitarium.GorgonHaloPower.desktop" "$DESKTOP"
install -d -m 0755 "$(dirname "$ICON")"
install -m 0644 "$SCRIPT_DIR/data/ro.solitarium.GorgonHaloPower.svg" "$ICON"
update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true

if [[ -z "$WITH_RYZENADJ" ]]; then
    if command -v ryzenadj >/dev/null 2>&1; then
        WITH_RYZENADJ=0
    else
        WITH_RYZENADJ=1
    fi
fi
if [[ "$WITH_RYZENADJ" == "1" ]]; then
    if command -v ryzenadj >/dev/null 2>&1; then
        echo "RyzenAdj already exists: $(command -v ryzenadj)"
    else
        echo
        echo "RyzenAdj is not installed. Building it from source (requires network and apt)."
        bash "$SCRIPT_DIR/scripts/build-ryzenadj.sh" || {
            echo "RyzenAdj build failed. Gorgon Halo Power will run in approximate mode." >&2
            echo "You can retry manually: sudo $SCRIPT_DIR/scripts/build-ryzenadj.sh" >&2
        }
    fi
fi

systemctl daemon-reload
systemctl disable gorgonhalopowerd >/dev/null 2>&1 || true
systemctl enable gorgonhalopowerd
if ! systemctl restart gorgonhalopowerd; then
    echo "The gorgonhalopowerd service did not start. Details:" >&2
    systemctl status --no-pager gorgonhalopowerd >&2 || true
    journalctl -u gorgonhalopowerd -n 20 --no-pager >&2 || true
fi
sleep 1

echo
echo "Gorgon Halo Power installed."
echo "  GUI:    gorgonhalopower  (or from the applications menu)"
echo "  CLI:    gorgonhalopowerctl status"
echo "  Doctor: gorgonhalopowerctl doctor"
echo "  Panel:  GNOME Shell extension gorgon-halo-power@local"
echo "  Alias:  gorgon-halo-power, gorgon-halo-powerctl"
echo
echo "Log out and back in to load the new status-bar icon and slider."
echo "If it does not appear: gnome-extensions enable gorgon-halo-power@local"
echo
echo "Note: exact watt control (RyzenAdj) requires Secure Boot to be disabled."
if ! grep -q 'iomem=relaxed' /proc/cmdline; then
    echo "If doctor reports MMIO access errors, add 'iomem=relaxed' to"
    echo "/etc/default/grub (GRUB_CMDLINE_LINUX_DEFAULT), run update-grub and reboot."
fi
