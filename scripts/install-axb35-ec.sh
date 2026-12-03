#!/usr/bin/env bash
# Experimental EC driver for Sixunited AXB35-02 boards (GMKtec EVO-X2,
# Bosgame M5, FEVM FA-EX9, ...).  It is NOT confirmed for the EVO-X5 Pro.
set -euo pipefail

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    echo "run as root: sudo $0" >&2
    exit 1
fi

cat <<'EOF'
WARNING
This driver is written for the Sixunited AXB35-02 board (GMKtec EVO-X2,
Bosgame M5, FEVM FA-EX9, Peladn YO1, NIMO, Corsair AI Workstation 300).
It is NOT confirmed for the EVO-X5 Pro. It may read/write the wrong EC registers.
Use it at your own risk. `rmmod` returns the fans to auto mode.
EOF
if [[ "${1:-}" != "--yes" ]]; then
    read -rp "Continue? [y/N] " answer
    [[ "$answer" =~ ^[Yy]$ ]] || exit 0
fi

if mokutil --sb-state 2>/dev/null | grep -q "SecureBoot enabled"; then
    echo "Secure Boot is enabled; the unsigned module will not load." >&2
    exit 1
fi

apt-get install -y --no-install-recommends git build-essential "linux-headers-$(uname -r)"

SRC="/usr/local/src/ec-su_axb35"
rm -rf "$SRC"
git clone --depth 1 https://github.com/cmetz/ec-su_axb35-linux.git "$SRC"
make -C "$SRC"
make -C "$SRC" install

if lsmod | grep -q '^ec_su_axb35'; then
    echo "The module is already loaded."
else
    insmod "$SRC/ec_su_axb35.ko"
fi
sleep 1

if [[ -r /sys/class/ec_su_axb35/fan1/rpm ]]; then
    echo "The EC interface appeared:"
    echo "  fan1: $(cat /sys/class/ec_su_axb35/fan1/rpm) RPM"
    echo "  temp: $(cat /sys/class/ec_su_axb35/temp1/temp) °C"
    echo
    echo "Open Gorgon Halo Power; the Fans card will become active."
    echo "For persistence after reboot:"
    echo "  echo ec_su_axb35 | sudo tee /etc/modules-load.d/ec-su-axb35.conf"
    echo "To revert:"
    echo "  sudo rmmod ec_su_axb35"
else
    echo "The module loaded, but /sys/class/ec_su_axb35 did not appear." >&2
    echo "Check: dmesg | tail -30" >&2
    echo "Revino la auto: sudo rmmod ec_su_axb35" >&2
    exit 1
fi
