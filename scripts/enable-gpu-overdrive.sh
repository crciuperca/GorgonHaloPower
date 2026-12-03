#!/usr/bin/env bash
# Enable the amdgpu overdrive bit (0x4000) in the kernel command line so the
# iGPU SCLK cap can be written.  Requires a reboot afterwards.
set -euo pipefail

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    echo "run as root: sudo $0" >&2
    exit 1
fi

current="$(cat /sys/module/amdgpu/parameters/ppfeaturemask)"
current_dec=$((current))
new="$(printf '0x%x' $((current_dec | 0x4000)))"

if grep -q 'amdgpu.ppfeaturemask=' /etc/default/grub; then
    echo "An amdgpu.ppfeaturemask entry already exists in /etc/default/grub."
    echo "Edit the value to $new manually (or remove duplicates) and run update-grub."
    exit 1
fi
if ! grep -q '^GRUB_CMDLINE_LINUX_DEFAULT=' /etc/default/grub; then
    echo "Cannot find GRUB_CMDLINE_LINUX_DEFAULT in /etc/default/grub." >&2
    exit 1
fi

backup="/etc/default/grub.gorgonhalopower.$(date +%Y%m%d%H%M%S).bak"
cp -a /etc/default/grub "$backup"
sed -i "s|^\(GRUB_CMDLINE_LINUX_DEFAULT=\"[^\"]*\)\"|\1 amdgpu.ppfeaturemask=$new\"|" /etc/default/grub

if ! grep -q "amdgpu.ppfeaturemask=$new" /etc/default/grub; then
    cp -a "$backup" /etc/default/grub
    echo "The change failed; restored /etc/default/grub from $backup." >&2
    exit 1
fi

update-grub
echo "Added amdgpu.ppfeaturemask=$new (backup: $backup)."
echo "Reboot to enable GPU overdrive."
