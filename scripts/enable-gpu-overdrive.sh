#!/usr/bin/env bash
# Enable the amdgpu overdrive bit (0x4000) in the kernel command line so the
# iGPU SCLK cap can be written.  Requires a reboot afterwards.
set -euo pipefail

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    echo "rulează ca root: sudo $0" >&2
    exit 1
fi

current="$(cat /sys/module/amdgpu/parameters/ppfeaturemask)"
current_dec=$((current))
new="$(printf '0x%x' $((current_dec | 0x4000)))"

if grep -q 'amdgpu.ppfeaturemask=' /etc/default/grub; then
    echo "Există deja un amdgpu.ppfeaturemask în /etc/default/grub."
    echo "Editează manual valoarea la $new (sau elimină duplicatele) și rulează update-grub."
    exit 1
fi
if ! grep -q '^GRUB_CMDLINE_LINUX_DEFAULT=' /etc/default/grub; then
    echo "Nu găsesc GRUB_CMDLINE_LINUX_DEFAULT în /etc/default/grub." >&2
    exit 1
fi

backup="/etc/default/grub.gorgonhalopower.$(date +%Y%m%d%H%M%S).bak"
cp -a /etc/default/grub "$backup"
sed -i "s|^\(GRUB_CMDLINE_LINUX_DEFAULT=\"[^\"]*\)\"|\1 amdgpu.ppfeaturemask=$new\"|" /etc/default/grub

if ! grep -q "amdgpu.ppfeaturemask=$new" /etc/default/grub; then
    cp -a "$backup" /etc/default/grub
    echo "Modificarea a eșuat; am restaurat /etc/default/grub din $backup." >&2
    exit 1
fi

update-grub
echo "Adăugat amdgpu.ppfeaturemask=$new (backup: $backup)."
echo "Repornește pentru activarea overdrive-ului GPU."
