"""Build a fake sysfs tree that looks like a Strix Halo mini PC."""

from __future__ import annotations

import os
import stat
from pathlib import Path


def _write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)


def make_fixture(root: Path, *, cpu_max_mhz: int = 5251) -> Path:
    root = Path(root)

    # ---- hwmon ---------------------------------------------------------
    amd = root / "sys/class/hwmon/hwmon0"
    _write(amd / "name", "amdgpu\n")
    _write(amd / "power1_average", "28500000\n")
    _write(amd / "temp1_input", "42000\n")
    _write(amd / "freq1_input", "1800000000\n")
    _write(amd / "fan1_input", "1450\n")

    k10 = root / "sys/class/hwmon/hwmon1"
    _write(k10 / "name", "k10temp\n")
    _write(k10 / "temp1_input", "45500\n")

    # ---- GPU -----------------------------------------------------------
    gpu = root / "sys/class/drm/card1/device"
    _write(
        gpu / "pp_od_clk_voltage",
        "OD_SCLK:\n0:        600Mhz\n1:       3000Mhz\n"
        "OD_RANGE:\nSCLK:     600Mhz       3000Mhz\n",
    )
    _write(gpu / "power_dpm_force_performance_level", "auto\n")
    _write(gpu / "gpu_busy_percent", "12\n")
    _write(root / "sys/module/amdgpu/parameters/ppfeaturemask", "0xffffffff\n")

    # ---- CPU -----------------------------------------------------------
    for index in range(4):
        policy = root / f"sys/devices/system/cpu/cpufreq/policy{index}"
        _write(policy / "cpuinfo_min_freq", "601021\n")
        _write(policy / "cpuinfo_max_freq", f"{cpu_max_mhz * 1000}\n")
        _write(policy / "scaling_min_freq", "601021\n")
        _write(policy / "scaling_max_freq", f"{cpu_max_mhz * 1000}\n")
        _write(policy / "scaling_cur_freq", "2000000\n")
        _write(
            policy / "energy_performance_available_preferences",
            "default performance balance_performance balance_power power custom\n",
        )
        _write(policy / "energy_performance_preference", "balance_power\n")
        _write(policy / "scaling_available_governors", "performance powersave\n")
        _write(policy / "scaling_governor", "powersave\n")
    _write(root / "sys/devices/system/cpu/cpufreq/boost", "1\n")

    # ---- firmware / platform ------------------------------------------
    _write(root / "sys/firmware/acpi/platform_profile", "balanced\n")
    _write(
        root / "sys/firmware/acpi/platform_profile_choices",
        "low-power balanced performance\n",
    )

    # ---- NPU -----------------------------------------------------------
    npu_bdf = "0000:97:00.1"
    _write(
        root / "sys/class/accel/accel0/device/uevent",
        f"DRIVER=amdxdna\nPCI_CLASS=118000\nPCI_SLOT_NAME={npu_bdf}\n",
    )
    driver = root / "sys/bus/pci/drivers/amdxdna"
    driver.mkdir(parents=True, exist_ok=True)
    device = root / f"sys/bus/pci/devices/{npu_bdf}"
    (device / "power").mkdir(parents=True, exist_ok=True)
    _write(device / "vendor", "0x1022\n")
    _write(device / "device", "0x17f0\n")
    _write(device / "power/runtime_status", "active\n")
    (device / "driver").symlink_to(driver)
    (driver / "bind").touch()
    (driver / "unbind").touch()
    (driver / npu_bdf).symlink_to(device)

    # ---- EC fans (AXB35-style) ----------------------------------------
    ec = root / "sys/class/ec_su_axb35"
    for index in range(1, 4):
        fan = ec / f"fan{index}"
        _write(fan / "rpm", "1200\n")
        _write(fan / "mode", "auto\n")
        _write(fan / "level", "3\n")
        _write(fan / "rampup_curve", "60,70,83,95,97\n")
        _write(fan / "rampdown_curve", "40,50,80,94,96\n")
    _write(ec / "temp1/temp", "55\n")
    _write(ec / "apu/power_mode", "balanced\n")

    # ---- machine / memory / misc --------------------------------------
    _write(root / "sys/class/dmi/id/sys_vendor", "GMKtec\n")
    _write(root / "sys/class/dmi/id/product_name", "EVO-X5 Pro\n")
    _write(
        root / "proc/meminfo",
        "MemTotal:       196000000 kB\n"
        "MemFree:         40000000 kB\n"
        "MemAvailable:   120000000 kB\n",
    )
    _write(root / "proc/sys/kernel/random/boot_id", "test-boot-id\n")
    _write(root / "dev/mem", "")
    (root / "sys/kernel/security").mkdir(parents=True, exist_ok=True)
    _write(root / "sys/kernel/security/lockdown", "[none] integrity confidentiality\n")
    return root


def make_fake_ryzenadj(directory: Path, state_file: Path) -> Path:
    script = Path(directory) / "ryzenadj"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        f"""#!/bin/sh
STATE="{state_file}"
if [ "$1" = "--info" ]; then
  W=$(cat "$STATE" 2>/dev/null || echo 55000)
  echo "| STAPM LIMIT         | $W.000 | stapm-limit |"
  echo "| THM LIMIT CORE      | 95.000 | tctl-temp |"
  exit 0
fi
for arg in "$@"; do
  case "$arg" in
    --stapm-limit=*) echo "${{arg#*=}}" > "$STATE" ;;
  esac
done
echo "$@" >> "{state_file}.log"
exit 0
""",
        encoding="utf-8",
    )
    os.chmod(script, script.stat().st_mode | stat.S_IXUSR)
    return script
