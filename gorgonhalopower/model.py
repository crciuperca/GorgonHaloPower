"""Data model shared by the daemon, the CLI and the GTK application."""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from .constants import (
    CO_MAX,
    CO_MIN,
    PRESETS,
    TCTL_MAX,
    TCTL_MIN,
    WATTS_MAX,
    WATTS_MIN,
)


def _as_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} trebuie să fie un număr întreg")
    return int(value)


def _as_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} trebuie să fie true sau false")
    return value


def _as_str(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} trebuie să fie text")
    return value.strip()


@dataclass
class Settings:
    """Everything Gorgon Halo Power can apply in one shot."""

    watts: int = 55
    platform_profile: str = "balanced"
    cpu_max_mhz: int = 0  # 0 means "the highest frequency the CPU reports"
    cpu_boost: bool = True
    cpu_epp: str = "balance_power"
    cpu_governor: str = "powersave"
    gpu_dpm: str = "auto"
    gpu_cap: bool = False
    gpu_min_mhz: int = 600
    gpu_max_mhz: int = 3000
    npu_enabled: bool = True
    curve_optimizer: int = 0
    tctl_limit_c: int = 95
    autostart: bool = True

    FIELDS = (
        "watts",
        "platform_profile",
        "cpu_max_mhz",
        "cpu_boost",
        "cpu_epp",
        "cpu_governor",
        "gpu_dpm",
        "gpu_cap",
        "gpu_min_mhz",
        "gpu_max_mhz",
        "npu_enabled",
        "curve_optimizer",
        "tctl_limit_c",
        "autostart",
    )

    @classmethod
    def from_mapping(cls, data: Any) -> "Settings":
        if not isinstance(data, dict):
            raise ValueError("setările trebuie să fie un obiect JSON")
        unknown = set(data) - set(cls.FIELDS)
        if unknown:
            raise ValueError(f"câmpuri necunoscute: {', '.join(sorted(unknown))}")
        values: dict[str, Any] = {}
        if "watts" in data:
            values["watts"] = _as_int(data["watts"], "watts")
        if "platform_profile" in data:
            values["platform_profile"] = _as_str(data["platform_profile"], "platform_profile")
        if "cpu_max_mhz" in data:
            values["cpu_max_mhz"] = _as_int(data["cpu_max_mhz"], "cpu_max_mhz")
        if "cpu_boost" in data:
            values["cpu_boost"] = _as_bool(data["cpu_boost"], "cpu_boost")
        if "cpu_epp" in data:
            values["cpu_epp"] = _as_str(data["cpu_epp"], "cpu_epp")
        if "cpu_governor" in data:
            values["cpu_governor"] = _as_str(data["cpu_governor"], "cpu_governor")
        if "gpu_dpm" in data:
            values["gpu_dpm"] = _as_str(data["gpu_dpm"], "gpu_dpm")
        if "gpu_cap" in data:
            values["gpu_cap"] = _as_bool(data["gpu_cap"], "gpu_cap")
        if "gpu_min_mhz" in data:
            values["gpu_min_mhz"] = _as_int(data["gpu_min_mhz"], "gpu_min_mhz")
        if "gpu_max_mhz" in data:
            values["gpu_max_mhz"] = _as_int(data["gpu_max_mhz"], "gpu_max_mhz")
        if "npu_enabled" in data:
            values["npu_enabled"] = _as_bool(data["npu_enabled"], "npu_enabled")
        if "curve_optimizer" in data:
            values["curve_optimizer"] = _as_int(data["curve_optimizer"], "curve_optimizer")
        if "tctl_limit_c" in data:
            values["tctl_limit_c"] = _as_int(data["tctl_limit_c"], "tctl_limit_c")
        if "autostart" in data:
            values["autostart"] = _as_bool(data["autostart"], "autostart")
        return cls(**values)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def copy(self, **changes: Any) -> "Settings":
        return replace(self, **changes)

    def normalize(self, caps: "Capabilities") -> tuple["Settings", list[str]]:
        """Clamp values to the machine's real capabilities.

        Returns the cleaned settings plus human readable warnings.
        """

        warnings: list[str] = []
        watts = max(WATTS_MIN, min(WATTS_MAX, self.watts))
        if watts != self.watts:
            warnings.append(f"Puterea a fost limitată la {watts} W.")

        profile = self.platform_profile
        if profile and caps.platform_profiles and profile not in caps.platform_profiles:
            warnings.append(f"Profilul firmware „{profile}” nu este disponibil; folosesc balanced.")
            profile = "balanced" if "balanced" in caps.platform_profiles else caps.platform_profiles[0]
        if profile and not caps.platform_profiles:
            profile = ""

        cpu_max = self.cpu_max_mhz
        if cpu_max <= 0:
            cpu_max = caps.cpu_max_mhz
        if caps.cpu_max_mhz:
            clamped = max(caps.cpu_min_mhz, min(caps.cpu_max_mhz, cpu_max))
            if clamped != cpu_max:
                warnings.append(
                    f"Frecvența CPU a fost limitată la {clamped} MHz (interval {caps.cpu_min_mhz}–{caps.cpu_max_mhz} MHz)."
                )
            cpu_max = clamped

        epp = self.cpu_epp
        if caps.epp_options and epp not in caps.epp_options:
            fallback = "balance_power" if "balance_power" in caps.epp_options else caps.epp_options[0]
            warnings.append(f"EPP „{epp}” nu este disponibil; folosesc {fallback}.")
            epp = fallback

        governor = self.cpu_governor
        if caps.governors and governor not in caps.governors:
            fallback = "powersave" if "powersave" in caps.governors else caps.governors[0]
            warnings.append(f"Guvernatorul „{governor}” nu este disponibil; folosesc {fallback}.")
            governor = fallback

        gpu_dpm = self.gpu_dpm
        if gpu_dpm not in ("auto", "low", "high"):
            warnings.append(f"Nivel DPM „{gpu_dpm}” invalid; folosesc auto.")
            gpu_dpm = "auto"

        gpu_min = self.gpu_min_mhz
        gpu_max = self.gpu_max_mhz
        if caps.od_available:
            gpu_min = max(caps.od_min_mhz, min(caps.od_max_mhz, gpu_min))
            gpu_max = max(caps.od_min_mhz, min(caps.od_max_mhz, gpu_max))
            if gpu_max < gpu_min:
                gpu_max = gpu_min
            if self.gpu_max_mhz > caps.od_max_mhz:
                warnings.append(
                    f"SCLK maxim a fost limitat la {caps.od_max_mhz} MHz (plafonul overdrive)."
                )
        elif self.gpu_cap:
            warnings.append("Plafonarea SCLK nu este disponibilă pe acest GPU.")
        if self.gpu_cap and caps.od_available and not caps.od_overdrive:
            warnings.append(
                "Overdrive-ul GPU este blocat de `amdgpu.ppfeaturemask`; "
                "plafonul SCLK nu poate fi scris până nu activezi bitul 0x4000."
            )

        co = max(CO_MIN, min(CO_MAX, self.curve_optimizer))
        if co != self.curve_optimizer:
            warnings.append(f"Curve Optimizer limitat la {co}.")
        if co != 0 and not caps.ryzenadj:
            warnings.append("Curve Optimizer necesită RyzenAdj, care nu este disponibil.")
            co = 0

        tctl = max(TCTL_MIN, min(TCTL_MAX, self.tctl_limit_c))
        if tctl != self.tctl_limit_c:
            warnings.append(f"Limita termică a fost limitată la {tctl} °C.")
        if not caps.ryzenadj:
            watts_warning = (
                "RyzenAdj nu este disponibil: limita în wați este aproximată prin profilul "
                "firmware și plafoanele CPU/GPU."
            )
            warnings.append(watts_warning)

        return (
            Settings(
                watts=watts,
                platform_profile=profile,
                cpu_max_mhz=cpu_max,
                cpu_boost=self.cpu_boost,
                cpu_epp=epp,
                cpu_governor=governor,
                gpu_dpm=gpu_dpm,
                gpu_cap=self.gpu_cap and caps.od_available and caps.od_overdrive,
                gpu_min_mhz=gpu_min,
                gpu_max_mhz=gpu_max,
                npu_enabled=self.npu_enabled if caps.npu else True,
                curve_optimizer=co,
                tctl_limit_c=tctl,
                autostart=self.autostart,
            ),
            warnings,
        )


@dataclass
class FanSettings:
    """Fan curve for EC-capable boards (currently the AXB35 family)."""

    mode: str = "none"  # none | auto | curve | fixed
    points: list[int] = field(default_factory=lambda: [60, 70, 83, 95, 97])
    level: int = 3

    FIELDS = ("mode", "points", "level")

    @classmethod
    def from_mapping(cls, data: Any) -> "FanSettings":
        if not isinstance(data, dict):
            raise ValueError("setările ventilatorului trebuie să fie un obiect JSON")
        unknown = set(data) - set(cls.FIELDS)
        if unknown:
            raise ValueError(f"câmpuri necunoscute: {', '.join(sorted(unknown))}")
        values: dict[str, Any] = {}
        if "mode" in data:
            values["mode"] = _as_str(data["mode"], "mode")
        if "points" in data:
            raw = data["points"]
            if not isinstance(raw, (list, tuple)) or len(raw) != 5:
                raise ValueError("points trebuie să fie o listă de 5 temperaturi")
            values["points"] = [_as_int(item, "points") for item in raw]
        if "level" in data:
            values["level"] = _as_int(data["level"], "level")
        return cls(**values)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def normalize(self, caps: "Capabilities") -> tuple["FanSettings", list[str]]:
        warnings: list[str] = []
        mode = self.mode
        if mode not in ("none", "auto", "curve", "fixed"):
            warnings.append(f"Mod ventilator „{mode}” invalid; folosesc none.")
            mode = "none"
        if caps.fan_kind != "ec" and mode != "none":
            warnings.append(
                "Controlul ventilatoarelor nu este expus de kernel; "
                "rămâne modul firmware (BIOS/EC)."
            )
            mode = "none"
        points = [max(20, min(100, value)) for value in self.points]
        if points != self.points:
            warnings.append("Pragurile de temperatură au fost limitate la 20–100 °C.")
        if points != sorted(points):
            warnings.append("Pragurile de temperatură au fost sortate crescător.")
            points = sorted(points)
        level = max(0, min(5, self.level))
        if level != self.level:
            warnings.append("Nivelul fix a fost limitat la 0–5.")
        return FanSettings(mode=mode, points=points, level=level), warnings


@dataclass
class Capabilities:
    ryzenadj: bool = False
    ryzenadj_path: str | None = None
    ryzenadj_error: str | None = None
    ryzenadj_version: str | None = None
    smu_watts: int | None = None
    smu_tctl: int | None = None
    platform_profiles: list[str] = field(default_factory=list)
    cpu_min_mhz: int = 0
    cpu_max_mhz: int = 0
    cpu_hw_max_mhz: int = 0
    cpu_boost: bool = False
    epp_options: list[str] = field(default_factory=list)
    governors: list[str] = field(default_factory=list)
    gpu_dpm_options: list[str] = field(default_factory=list)
    od_available: bool = False
    od_overdrive: bool = False
    od_min_mhz: int = 600
    od_max_mhz: int = 3000
    npu: bool = False
    npu_bdf: str | None = None
    fan_kind: str = "none"  # none | ec
    fan_names: list[str] = field(default_factory=list)
    ppd_active: bool = False
    kernel: str = ""
    machine: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Sensors:
    package_w: float | None = None
    cpu_temp_c: float | None = None
    gpu_temp_c: float | None = None
    cpu_avg_mhz: int | None = None
    gpu_sclk_mhz: int | None = None
    gpu_busy_pct: int | None = None
    ram_used_gib: float | None = None
    ram_total_gib: float | None = None
    npu_state: str = "absent"
    fan_rpm: int | None = None
    fan_rpms: list[int] = field(default_factory=list)
    fan_temp_c: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ApplyResult:
    ok: bool = True
    settings: Settings | None = None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    dry_run: bool = False
    applied: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "settings": self.settings.to_dict() if self.settings else None,
            "warnings": self.warnings,
            "errors": self.errors,
            "dry_run": self.dry_run,
            "applied": self.applied,
        }


@dataclass
class FanApplyResult:
    ok: bool = True
    settings: FanSettings | None = None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    applied: list[str] = field(default_factory=list)
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "settings": self.settings.to_dict() if self.settings else None,
            "warnings": self.warnings,
            "errors": self.errors,
            "applied": self.applied,
            "dry_run": self.dry_run,
        }


def preset(name: str, caps: Capabilities | None = None) -> Settings:
    """Return one of the five built-in scenarios, normalised when possible."""

    if name not in PRESETS:
        raise ValueError(f"preset necunoscut: {name}")
    raw = copy.deepcopy(PRESETS[name])
    auto_cpu = int(raw.get("cpu_max_mhz") or 0) <= 0
    settings = Settings.from_mapping(raw)
    if caps is not None:
        settings, _ = settings.normalize(caps)
        if auto_cpu:
            # Let the daemon re-evaluate the ceiling after it has applied the
            # firmware profile, which can unlock boost clocks.
            settings.cpu_max_mhz = 0
    return settings


def hardware_defaults(caps: Capabilities) -> Settings:
    """Sane starting point that does not fight the firmware."""

    return Settings(
        watts=55,
        platform_profile="balanced" if "balanced" in caps.platform_profiles else "",
        cpu_max_mhz=0,
        cpu_boost=True,
        cpu_epp="balance_power" if "balance_power" in caps.epp_options else "",
        cpu_governor="powersave" if "powersave" in caps.governors else "",
        gpu_dpm="auto",
        gpu_cap=False,
        gpu_min_mhz=caps.od_min_mhz,
        gpu_max_mhz=caps.od_max_mhz,
        npu_enabled=True,
        curve_optimizer=0,
        tctl_limit_c=95,
        autostart=True,
    )
