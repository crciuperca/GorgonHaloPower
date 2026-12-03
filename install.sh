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
Utilizare: sudo ./install.sh [opțiuni]
  --with-ryzenadj   compilează și instalează RyzenAdj (recomandat)
  --no-ryzenadj     sari peste instalarea RyzenAdj
EOF
            exit 0
            ;;
        *) echo "opțiune necunoscută: $arg" >&2; exit 2 ;;
    esac
done

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    echo "Rulează installerul cu sudo: sudo ./install.sh" >&2
    exit 1
fi

TARGET_USER="${SUDO_USER:-}"
if [[ -z "$TARGET_USER" || "$TARGET_USER" == "root" ]]; then
    if [[ -n "${PKEXEC_UID:-}" ]]; then
        TARGET_USER="$(getent passwd "$PKEXEC_UID" | cut -d: -f1)"
    fi
fi
if [[ -z "$TARGET_USER" || "$TARGET_USER" == "root" ]]; then
    echo "Nu pot determina utilizatorul desktop. Rulează cu sudo, din contul tău." >&2
    exit 1
fi
TARGET_UID="$(id -u "$TARGET_USER")"

echo "Instalez Gorgon Halo Power pentru utilizatorul $TARGET_USER (uid $TARGET_UID)."

if ! python3 -c "import gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1'); from gi.repository import Gtk, Adw" >/dev/null 2>&1; then
    echo "Lipsește PyGObject/GTK4/libadwaita. Instalez dependențele..." >&2
    apt-get install -y python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 || {
        apt-get update
        apt-get install -y python3-gi gir1.2-gtk-4.0 gir1.2-adw-1
    }
fi
if ! python3 -c "import gi; gi.require_version('Gtk','3.0'); gi.require_version('AyatanaAppIndicator3','0.1'); from gi.repository import Gtk, AyatanaAppIndicator3" >/dev/null 2>&1; then
    echo "Lipsește suportul pentru iconița din bara de sus. Instalez dependențele..." >&2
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
    if ! install -d -m 0755 -o "$TARGET_USER" -g "$TARGET_GROUP" "$TARGET_HOME/.config/autostart" \
        || ! install -m 0644 -o "$TARGET_USER" -g "$TARGET_GROUP" \
            "$SCRIPT_DIR/data/ro.solitarium.GorgonHaloPower.autostart.desktop" \
            "$TARGET_HOME/.config/autostart/ro.solitarium.GorgonHaloPower.desktop"; then
        echo "Nu am putut instala autostart-ul pentru tray; îl poți porni manual cu gorgonhalopower." >&2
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
        echo "RyzenAdj există deja: $(command -v ryzenadj)"
    else
        echo
        echo "RyzenAdj nu este instalat. Îl compilez din sursă (necesită rețea și apt)."
        bash "$SCRIPT_DIR/scripts/build-ryzenadj.sh" || {
            echo "Build-ul RyzenAdj a eșuat. Gorgon Halo Power va funcționa în mod aproximativ." >&2
            echo "Poți reîncerca manual: sudo $SCRIPT_DIR/scripts/build-ryzenadj.sh" >&2
        }
    fi
fi

systemctl daemon-reload
systemctl enable gorgonhalopowerd
if ! systemctl restart gorgonhalopowerd; then
    echo "Serviciul gorgonhalopowerd nu a pornit. Detalii:" >&2
    systemctl status --no-pager gorgonhalopowerd >&2 || true
    journalctl -u gorgonhalopowerd -n 20 --no-pager >&2 || true
fi
sleep 1

echo
echo "Gorgon Halo Power instalat."
echo "  GUI:    gorgonhalopower  (sau din meniul de aplicații)"
echo "  CLI:    gorgonhalopowerctl status"
echo "  Doctor: gorgonhalopowerctl doctor"
echo "  Tray:   gorgonhalopower-tray  (pornește automat la următorul login)"
echo "  Alias:  gorgon-halo-power, gorgon-halo-powerctl"
echo
echo "Pentru iconița din bara de sus acum, rulează o dată: gorgonhalopower"
echo
echo "Notă: controlul exact în wați (RyzenAdj) cere Secure Boot dezactivat."
if ! grep -q 'iomem=relaxed' /proc/cmdline; then
    echo "Dacă doctor raportează erori de acces MMIO, adaugă 'iomem=relaxed' în"
    echo "/etc/default/grub (GRUB_CMDLINE_LINUX_DEFAULT), rulează update-grub și repornește."
fi
