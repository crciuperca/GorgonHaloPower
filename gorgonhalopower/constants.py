"""Shared constants for Gorgon Halo Power."""

from __future__ import annotations

APP_ID = "ro.solitarium.GorgonHaloPower"
APP_NAME = "Gorgon Halo Power"
APP_VERSION = "1.2.0"
APP_SUMMARY = "Controlul puterii pentru AMD Ryzen AI Max (Strix Halo)"

DEFAULT_SOCKET = "/run/gorgonhalopower/control.sock"
DEFAULT_STATE_DIR = "/var/lib/gorgonhalopower"
ALLOWED_UIDS_FILE = "/etc/gorgonhalopower/allowed_uids"
TRAY_LOCK_NAME = "gorgonhalopower-tray.lock"

# Whole-package (CPU + GPU + NPU) sustained power target, in watts.
WATTS_MIN = 15
WATTS_MAX = 130

# RyzenAdj thermal limit.
TCTL_MIN = 60
TCTL_MAX = 110

# AMD Curve Optimizer (undervolt), negative values only.
CO_MIN = -30
CO_MAX = 0

# The five one-click scenarios.  Values are defaults and get clamped to what
# the machine actually supports when they are applied.
PRESETS: dict[str, dict] = {
    "remote": {
        "watts": 25,
        "platform_profile": "low-power",
        "cpu_max_mhz": 1800,
        "cpu_boost": False,
        "cpu_epp": "power",
        "cpu_governor": "powersave",
        "gpu_dpm": "low",
        "gpu_cap": True,
        "gpu_min_mhz": 600,
        "gpu_max_mhz": 1000,
        "npu_enabled": False,
    },
    "eco": {
        "watts": 35,
        "platform_profile": "low-power",
        "cpu_max_mhz": 2200,
        "cpu_boost": False,
        "cpu_epp": "power",
        "cpu_governor": "powersave",
        "gpu_dpm": "auto",
        "gpu_cap": True,
        "gpu_min_mhz": 600,
        "gpu_max_mhz": 1400,
        "npu_enabled": False,
    },
    "balanced": {
        "watts": 55,
        "platform_profile": "balanced",
        "cpu_max_mhz": 0,
        "cpu_boost": True,
        "cpu_epp": "balance_power",
        "cpu_governor": "powersave",
        "gpu_dpm": "auto",
        "gpu_cap": False,
        "gpu_min_mhz": 600,
        "gpu_max_mhz": 3000,
        "npu_enabled": True,
    },
    "local": {
        "watts": 90,
        "platform_profile": "performance",
        "cpu_max_mhz": 0,
        "cpu_boost": True,
        "cpu_epp": "performance",
        "cpu_governor": "powersave",
        "gpu_dpm": "auto",
        "gpu_cap": False,
        "gpu_min_mhz": 600,
        "gpu_max_mhz": 3000,
        "npu_enabled": True,
    },
    "max": {
        "watts": 120,
        "platform_profile": "performance",
        "cpu_max_mhz": 0,
        "cpu_boost": True,
        "cpu_epp": "performance",
        "cpu_governor": "performance",
        "gpu_dpm": "auto",
        "gpu_cap": False,
        "gpu_min_mhz": 600,
        "gpu_max_mhz": 3000,
        "npu_enabled": True,
    },
}

PRESET_ORDER = ("remote", "eco", "balanced", "local", "max")
