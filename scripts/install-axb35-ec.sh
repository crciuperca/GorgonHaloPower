#!/usr/bin/env bash
# Experimental EC driver for Sixunited AXB35-02 boards (GMKtec EVO-X2,
# Bosgame M5, FEVM FA-EX9, ...).  It is NOT confirmed for the EVO-X5 Pro.
set -euo pipefail

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    echo "rulează ca root: sudo $0" >&2
    exit 1
fi

cat <<'EOF'
ATENȚIE
Acest driver este scris pentru placa Sixunited AXB35-02 (GMKtec EVO-X2,
Bosgame M5, FEVM FA-EX9, Peladn YO1, NIMO, Corsair AI Workstation 300).
Nu este confirmat pentru EVO-X5 Pro. Poate citi/scrie registre EC greșite.
Îl încarci pe răspunderea ta. `rmmod` readuce ventilatoarele în modul auto.
EOF
if [[ "${1:-}" != "--yes" ]]; then
    read -rp "Continuă? [y/N] " answer
    [[ "$answer" =~ ^[Yy]$ ]] || exit 0
fi

if mokutil --sb-state 2>/dev/null | grep -q "SecureBoot enabled"; then
    echo "Secure Boot este activ; modulul nu semnat nu se va încărca." >&2
    exit 1
fi

apt-get install -y --no-install-recommends git build-essential "linux-headers-$(uname -r)"

SRC="/usr/local/src/ec-su_axb35"
rm -rf "$SRC"
git clone --depth 1 https://github.com/cmetz/ec-su_axb35-linux.git "$SRC"
make -C "$SRC"
make -C "$SRC" install

if lsmod | grep -q '^ec_su_axb35'; then
    echo "Modulul este deja încărcat."
else
    insmod "$SRC/ec_su_axb35.ko"
fi
sleep 1

if [[ -r /sys/class/ec_su_axb35/fan1/rpm ]]; then
    echo "Interfața EC a apărut:"
    echo "  fan1: $(cat /sys/class/ec_su_axb35/fan1/rpm) RPM"
    echo "  temp: $(cat /sys/class/ec_su_axb35/temp1/temp) °C"
    echo
    echo "Deschide Gorgon Halo Power; cardul Ventilatoare va fi activ."
    echo "Pentru persistență după reboot:"
    echo "  echo ec_su_axb35 | sudo tee /etc/modules-load.d/ec-su-axb35.conf"
    echo "Pentru revenire:"
    echo "  sudo rmmod ec_su_axb35"
else
    echo "Modulul s-a încărcat, dar nu a apărut /sys/class/ec_su_axb35." >&2
    echo "Verifică: dmesg | tail -30" >&2
    echo "Revino la auto: sudo rmmod ec_su_axb35" >&2
    exit 1
fi
