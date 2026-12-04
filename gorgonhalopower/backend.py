"""Low level access to the Linux power-management interfaces.

The daemon runs this code as root.  Every path is resolved below an optional
``root`` so the whole backend can be exercised against a fake sysfs tree in
the unit tests.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable

from .model import (
    ApplyResult,
    Capabilities,
    FanApplyResult,
    FanSettings,
    Sensors,
    Settings,
)

OD_RE = re.compile(r"^\s*(\d+):\s*(\d+)\s*Mhz", re.IGNORECASE)
OD_RANGE_RE = re.compile(
    r"^\s*SCLK:\s*(\d+)\s*Mhz\s+(\d+)\s*Mhz", re.IGNORECASE
)
INFO_RE = re.compile(r"^\|\s*([A-Za-z0-9 ]+?)\s*\|\s*([0-9.]+|nan)\s*\|")
PCI_RE = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]$")


class BackendError(RuntimeError):
    pass


class Sysfs:
    """Tiny path helper that can be rooted at a fixture directory."""

    def __init__(self, root: str | os.PathLike[str] = "/") -> None:
        self.root = Path(root)
        self.writes: list[tuple[str, str]] = []

    def path(self, rel: str | os.PathLike[str]) -> Path:
        return self.root / str(rel).lstrip("/")

    def exists(self, rel: str) -> bool:
        return self.path(rel).exists()

    def is_dir(self, rel: str) -> bool:
        return self.path(rel).is_dir()

    def read(self, rel: str, default: str | None = None) -> str | None:
        try:
            return self.path(rel).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return default

    def read_int(self, rel: str, default: int | None = None) -> int | None:
        raw = self.read(rel)
        if raw is None or raw == "":
            return default
        try:
            return int(float(raw))
        except ValueError:
            return default

    def write(self, rel: str, value: Any) -> None:
        text = str(value)
        if not text.endswith("\n"):
            text += "\n"
        with open(self.path(rel), "w", encoding="utf-8") as fh:
            fh.write(text)
        self.writes.append((rel, text.strip()))
        if len(self.writes) > 2000:
            del self.writes[:1000]

    def glob(self, pattern: str) -> list[str]:
        base = self.root.glob(pattern)
        return [str(p.relative_to(self.root)) for p in sorted(base)]


class PowerBackend:
    """Detect hardware and apply power settings."""

    def __init__(
        self,
        root: str | os.PathLike[str] = "/",
        *,
        ryzenadj: str = "ryzenadj",
        dry_run: bool = False,
        npu_bdf: str | None = None,
    ) -> None:
        self.fs = Sysfs(root)
        self.ryzenadj_name = ryzenadj
        self.dry_run = dry_run
        self.caps = Capabilities()
        self._ryzenadj_path: str | None = None
        self._npu_bdf_hint = npu_bdf
        self._od_rel: str | None = None
        self._gpu_rel: str | None = None
        self._policies: list[str] = []
        self._amdgpu_hwmon: str | None = None
        self._k10_hwmon: str | None = None
        self._npu_bdf: str | None = npu_bdf
        self._fan_base = "sys/class/ec_su_axb35"
        self._last_info: dict[str, float] = {}
        self.refresh_caps()

    # ------------------------------------------------------------------
    # discovery
    # ------------------------------------------------------------------
    def _find_hwmon(self, name: str) -> str | None:
        for rel in self.fs.glob("sys/class/hwmon/hwmon*"):
            if self.fs.read(f"{rel}/name") == name:
                return rel
        return None

    def _discover_cpu(self) -> None:
        policies = [
            rel
            for rel in self.fs.glob("sys/devices/system/cpu/cpufreq/policy*")
            if self.fs.is_dir(rel)
        ]
        self._policies = policies
        if not policies:
            self.caps.cpu_min_mhz = 0
            self.caps.cpu_max_mhz = 0
            return
        first = policies[0]
        mins = [
            v
            for rel in policies
            if (v := self.fs.read_int(f"{rel}/cpuinfo_min_freq")) is not None
        ]
        maxs = [
            v
            for rel in policies
            if (v := self.fs.read_int(f"{rel}/cpuinfo_max_freq")) is not None
        ]
        self.caps.cpu_min_mhz = round(min(mins) / 1000) if mins else 0
        self.caps.cpu_max_mhz = round(max(maxs) / 1000) if maxs else 0
        hw_max = self.fs.read_int(f"{first}/amd_pstate_max_freq")
        self.caps.cpu_hw_max_mhz = round(hw_max / 1000) if hw_max else self.caps.cpu_max_mhz
        if not self.caps.cpu_max_mhz:
            self.caps.cpu_max_mhz = self.caps.cpu_hw_max_mhz
        self.caps.cpu_boost = self.fs.exists("sys/devices/system/cpu/cpufreq/boost")
        raw = self.fs.read(f"{first}/energy_performance_available_preferences") or ""
        self.caps.epp_options = raw.split()
        raw = self.fs.read(f"{first}/scaling_available_governors") or ""
        self.caps.governors = raw.split()

    def _discover_gpu(self) -> None:
        self._gpu_rel = None
        self._od_rel = None
        self.caps.od_available = False
        self.caps.od_overdrive = False
        candidates: list[str] = []
        for rel in self.fs.glob("sys/class/drm/card*"):
            if not re.fullmatch(r"card\d+", os.path.basename(rel)):
                continue
            dev = f"{rel}/device"
            if self.fs.exists(f"{dev}/pp_od_clk_voltage"):
                candidates.append(dev)
        if not candidates:
            return
        dev = candidates[0]
        self._gpu_rel = dev
        self._od_rel = f"{dev}/pp_od_clk_voltage"
        self.caps.gpu_dpm_options = ["auto", "low", "high"]
        content = self.fs.read(self._od_rel) or ""
        states, od_range = self._parse_od(content)
        mask = self.fs.read("sys/module/amdgpu/parameters/ppfeaturemask") or ""
        try:
            self.caps.od_overdrive = bool(int(mask, 0) & 0x4000)
        except ValueError:
            self.caps.od_overdrive = False
        if od_range:
            self.caps.od_available = True
            self.caps.od_min_mhz = od_range[0]
            self.caps.od_max_mhz = od_range[1]
        elif states:
            self.caps.od_available = True
            self.caps.od_min_mhz = min(states.values())
            self.caps.od_max_mhz = max(states.values())

    def _discover_npu(self) -> None:
        bdf = self._npu_bdf_hint
        if not bdf:
            bdf = self._npu_from_accel() or self._npu_from_driver() or self._npu_from_pci()
        self._npu_bdf = bdf
        self.caps.npu = bool(bdf and self.fs.exists("sys/bus/pci/drivers/amdxdna"))
        self.caps.npu_bdf = bdf

    def _npu_from_accel(self) -> str | None:
        path = self.fs.path("sys/class/accel/accel0/device")
        if not path.exists():
            return None
        uevent = self.fs.read("sys/class/accel/accel0/device/uevent") or ""
        for line in uevent.splitlines():
            if line.startswith("PCI_SLOT_NAME="):
                return line.split("=", 1)[1].strip()
        name = os.path.basename(os.path.realpath(path))
        if PCI_RE.match(name):
            return name
        try:
            for entry in path.iterdir():
                if PCI_RE.match(entry.name):
                    return entry.name
        except OSError:
            pass
        return None

    def _npu_from_driver(self) -> str | None:
        try:
            for entry in self.fs.path("sys/bus/pci/drivers/amdxdna").iterdir():
                if PCI_RE.match(entry.name):
                    return entry.name
        except OSError:
            pass
        return None

    def _npu_from_pci(self) -> str | None:
        for dev in self.fs.glob("sys/bus/pci/devices/*"):
            name = os.path.basename(dev)
            if not PCI_RE.match(name):
                continue
            vendor = (self.fs.read(f"{dev}/vendor") or "").lower()
            device = (self.fs.read(f"{dev}/device") or "").lower()
            if vendor == "0x1022" and device == "0x17f0":
                return name
        return None

    def _discover_platform(self) -> None:
        raw = self.fs.read("sys/firmware/acpi/platform_profile_choices") or ""
        self.caps.platform_profiles = raw.split()

    def _discover_machine(self) -> None:
        self.caps.kernel = platform.release()
        vendor = self.fs.read("sys/class/dmi/id/sys_vendor") or ""
        model = self.fs.read("sys/class/dmi/id/product_name") or ""
        self.caps.machine = " ".join(part for part in (vendor, model) if part) or "AMD Strix Halo"

    def _discover_fans(self) -> None:
        names = [
            name
            for name in ("fan1", "fan2", "fan3")
            if self.fs.exists(f"{self._fan_base}/{name}/rpm")
        ]
        self.caps.fan_kind = "ec" if names else "none"
        self.caps.fan_names = names

    def _detect_ryzenadj(self) -> None:
        path = self.ryzenadj_name
        if os.path.sep not in path:
            path = shutil.which(path) or ""
        if not path or not os.access(path, os.X_OK):
            self._ryzenadj_path = None
            self.caps.ryzenadj = False
            self.caps.ryzenadj_error = "RyzenAdj is not installed."
            return
        self._ryzenadj_path = path
        try:
            rc, out, err = self._run_ryzenadj(["--info"], read_only=True)
        except (OSError, subprocess.SubprocessError) as exc:
            self.caps.ryzenadj = False
            self.caps.ryzenadj_error = f"RyzenAdj could not be executed: {exc}"
            return
        info = self._parse_info(out)
        self._last_info = info
        if rc != 0 or "STAPM LIMIT" not in info:
            detail = (err or out).strip().splitlines()
            detail_text = detail[-1] if detail else "no details"
            self.caps.ryzenadj = False
            self.caps.ryzenadj_error = f"RyzenAdj cannot read the SMU table ({detail_text})."
            return
        self.caps.ryzenadj = True
        self.caps.ryzenadj_error = None
        self.caps.ryzenadj_path = path
        self.caps.smu_watts = int(round(info.get("STAPM LIMIT", 0) / 1000))
        self.caps.smu_tctl = int(round(info.get("THM LIMIT CORE", 0)))

    def refresh_caps(self) -> Capabilities:
        self._amdgpu_hwmon = None
        self._k10_hwmon = None
        self._discover_platform()
        self._discover_cpu()
        self._discover_gpu()
        self._discover_npu()
        self._discover_fans()
        self._discover_machine()
        self._detect_ryzenadj()
        self.caps.ppd_active = self._ppd_active()
        return self.caps

    @staticmethod
    def _ppd_active() -> bool:
        try:
            proc = subprocess.run(
                ["systemctl", "is-active", "--quiet", "power-profiles-daemon"],
                capture_output=True,
                timeout=1.5,
                check=False,
            )
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    # ------------------------------------------------------------------
    # current state
    # ------------------------------------------------------------------
    def current_platform_profile(self) -> str:
        return self.fs.read("sys/firmware/acpi/platform_profile") or ""

    def current_cpu_max_mhz(self) -> int:
        for rel in self._policies:
            value = self.fs.read_int(f"{rel}/scaling_max_freq")
            if value:
                return round(value / 1000)
        return 0

    def current_boost(self) -> bool:
        value = self.fs.read_int("sys/devices/system/cpu/cpufreq/boost")
        if value is None:
            return True
        return bool(value)

    def current_epp(self) -> str:
        for rel in self._policies:
            value = self.fs.read(f"{rel}/energy_performance_preference")
            if value:
                return value
        return ""

    def current_governor(self) -> str:
        for rel in self._policies:
            value = self.fs.read(f"{rel}/scaling_governor")
            if value:
                return value
        return ""

    def current_gpu_dpm(self) -> str:
        if not self._gpu_rel:
            return "auto"
        return self.fs.read(f"{self._gpu_rel}/power_dpm_force_performance_level") or "auto"

    def current_od(self) -> tuple[int, int] | None:
        if not self._od_rel:
            return None
        states, _ = self._parse_od(self.fs.read(self._od_rel) or "")
        if not states:
            return None
        return min(states.values()), max(states.values())

    def current_gpu_cap(self) -> bool:
        current = self.current_od()
        if not current or not self.caps.od_available:
            return False
        low, high = current
        return high < self.caps.od_max_mhz or low > self.caps.od_min_mhz

    def npu_bound(self) -> bool:
        if not self._npu_bdf:
            return False
        return self.fs.exists(f"sys/bus/pci/devices/{self._npu_bdf}/driver")

    def read_settings(self) -> Settings:
        return Settings(
            watts=self.caps.smu_watts or 55,
            platform_profile=self.current_platform_profile(),
            cpu_max_mhz=self.current_cpu_max_mhz() or self.caps.cpu_max_mhz,
            cpu_boost=self.current_boost(),
            cpu_epp=self.current_epp(),
            cpu_governor=self.current_governor(),
            gpu_dpm=self.current_gpu_dpm(),
            gpu_cap=self.current_gpu_cap(),
            gpu_min_mhz=(self.current_od() or (self.caps.od_min_mhz, self.caps.od_max_mhz))[0],
            gpu_max_mhz=(self.current_od() or (self.caps.od_min_mhz, self.caps.od_max_mhz))[1],
            npu_enabled=self.npu_bound(),
            curve_optimizer=0,
            tctl_limit_c=self.caps.smu_tctl or 95,
            autostart=True,
        )

    def state_snapshot(self) -> dict[str, Any]:
        return {
            "platform_profile": self.current_platform_profile(),
            "cpu_max_mhz": self.current_cpu_max_mhz(),
            "cpu_boost": self.current_boost(),
            "cpu_epp": self.current_epp(),
            "cpu_governor": self.current_governor(),
            "gpu_dpm": self.current_gpu_dpm(),
            "gpu_od": self.current_od(),
            "gpu_cap": self.current_gpu_cap(),
            "npu_bound": self.npu_bound(),
            "smu_watts": self.caps.smu_watts,
        }

    # ------------------------------------------------------------------
    # fans (Sixunited AXB35 EC family)
    # ------------------------------------------------------------------
    def fan_snapshot(self) -> dict[str, Any]:
        if self.caps.fan_kind != "ec":
            return {"kind": "none", "fans": [], "temp_c": None}
        fans: list[dict[str, Any]] = []
        for name in self.caps.fan_names:
            base = f"{self._fan_base}/{name}"
            fans.append(
                {
                    "name": name,
                    "rpm": self.fs.read_int(f"{base}/rpm"),
                    "mode": self.fs.read(f"{base}/mode") or "auto",
                    "level": self.fs.read_int(f"{base}/level"),
                    "rampup": self._parse_curve(self.fs.read(f"{base}/rampup_curve")),
                    "rampdown": self._parse_curve(self.fs.read(f"{base}/rampdown_curve")),
                }
            )
        return {
            "kind": "ec",
            "fans": fans,
            "temp_c": self.fs.read_int(f"{self._fan_base}/temp1/temp"),
        }

    def read_fan_settings(self) -> FanSettings:
        if self.caps.fan_kind != "ec" or not self.caps.fan_names:
            return FanSettings()
        base = f"{self._fan_base}/{self.caps.fan_names[0]}"
        mode = self.fs.read(f"{base}/mode") or "auto"
        if mode not in ("auto", "curve", "fixed"):
            mode = "auto"
        return FanSettings(
            mode=mode,
            points=self._parse_curve(self.fs.read(f"{base}/rampup_curve"))
            or [60, 70, 83, 95, 97],
            level=self.fs.read_int(f"{base}/level") or 3,
        )

    def apply_fan(self, fan: FanSettings) -> FanApplyResult:
        clean, warnings = fan.normalize(self.caps)
        result = FanApplyResult(dry_run=self.dry_run)
        result.settings = clean
        result.warnings = warnings
        if self.caps.fan_kind != "ec" or clean.mode == "none":
            return result

        rampup = ",".join(str(value) for value in clean.points)
        rampdown = ",".join(str(max(20, value - 5)) for value in clean.points)
        for name in self.caps.fan_names:
            base = f"{self._fan_base}/{name}"
            try:
                if clean.mode == "auto":
                    self._write(f"{base}/mode", "auto")
                elif clean.mode == "fixed":
                    self._write(f"{base}/level", str(clean.level))
                    self._write(f"{base}/mode", "fixed")
                else:
                    self._write(f"{base}/rampup_curve", rampup)
                    self._write(f"{base}/rampdown_curve", rampdown)
                    self._write(f"{base}/mode", "curve")
                result.applied.append(f"{name}: {clean.mode}")
            except OSError as exc:
                result.errors.append(f"{name}: {exc}")
        result.ok = not result.errors
        return result

    @staticmethod
    def _parse_curve(raw: str | None) -> list[int]:
        if not raw:
            return []
        values: list[int] = []
        for token in raw.replace(" ", "").split(","):
            try:
                values.append(int(token))
            except ValueError:
                continue
        return values

    # ------------------------------------------------------------------
    # sensors
    # ------------------------------------------------------------------
    def sensors(self) -> Sensors:
        sensors = Sensors()
        self._amdgpu_hwmon = self._amdgpu_hwmon or self._find_hwmon("amdgpu")
        self._k10_hwmon = self._k10_hwmon or self._find_hwmon("k10temp")

        amd = self._amdgpu_hwmon
        if amd:
            raw = self.fs.read_int(f"{amd}/power1_average") or self.fs.read_int(
                f"{amd}/power1_input"
            )
            if raw:
                sensors.package_w = round(raw / 1_000_000, 1)
            edge = self.fs.read_int(f"{amd}/temp1_input")
            if edge:
                sensors.gpu_temp_c = round(edge / 1000, 1)
            sclk = self.fs.read_int(f"{amd}/freq1_input")
            if sclk:
                sensors.gpu_sclk_mhz = round(sclk / 1_000_000)
            fan = self.fs.read_int(f"{amd}/fan1_input")
            if fan:
                sensors.fan_rpm = fan

        k10 = self._k10_hwmon
        if k10:
            tctl = self.fs.read_int(f"{k10}/temp1_input")
            if tctl:
                sensors.cpu_temp_c = round(tctl / 1000, 1)

        freqs = [
            value
            for rel in self._policies
            if (value := self.fs.read_int(f"{rel}/scaling_cur_freq"))
        ]
        if freqs:
            sensors.cpu_avg_mhz = round(sum(freqs) / len(freqs) / 1000)

        if self._gpu_rel:
            busy = self.fs.read_int(f"{self._gpu_rel}/gpu_busy_percent")
            if busy is not None:
                sensors.gpu_busy_pct = max(0, min(100, busy))

        total_kb, avail_kb = self._meminfo()
        if total_kb:
            sensors.ram_total_gib = round(total_kb / 1024 / 1024, 1)
            sensors.ram_used_gib = round((total_kb - avail_kb) / 1024 / 1024, 1)

        if self._npu_bdf:
            status = self.fs.read(
                f"sys/bus/pci/devices/{self._npu_bdf}/power/runtime_status"
            )
            if not self.npu_bound():
                sensors.npu_state = "off"
            elif status:
                sensors.npu_state = status
            else:
                sensors.npu_state = "active"

        if self.caps.fan_kind == "ec":
            sensors.fan_rpms = [
                value
                for name in self.caps.fan_names
                if (value := self.fs.read_int(f"{self._fan_base}/{name}/rpm")) is not None
            ]
            temp = self.fs.read_int(f"{self._fan_base}/temp1/temp")
            if temp is not None:
                sensors.fan_temp_c = float(temp)
        return sensors

    def _meminfo(self) -> tuple[int, int]:
        path = self.fs.path("proc/meminfo")
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return 0, 0
        total = avail = 0
        for line in text.splitlines():
            if line.startswith("MemTotal:"):
                total = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                avail = int(line.split()[1])
        return total, avail

    # ------------------------------------------------------------------
    # apply
    # ------------------------------------------------------------------
    def apply(
        self,
        settings: Settings,
        previous: Settings | None = None,
        *,
        verify_smu: bool = True,
    ) -> ApplyResult:
        warnings: list[str] = []
        errors: list[str] = []
        applied: list[str] = []
        result = ApplyResult(dry_run=self.dry_run)

        # The firmware profile can change ACPI power caps (including the CPU
        # maximum frequency), so write it first and re-read the CPU ranges.
        profile = settings.platform_profile
        if profile and self.caps.platform_profiles and profile in self.caps.platform_profiles:
            if profile != self.current_platform_profile():
                if self._try_write(
                    "sys/firmware/acpi/platform_profile",
                    profile,
                    "firmware profile",
                    warnings,
                    errors,
                    applied,
                ):
                    self._discover_cpu()
        elif profile and self.caps.platform_profiles:
            warnings.append(f"Firmware profile “{profile}” is not available.")

        clean, normalize_warnings = settings.normalize(self.caps)
        warnings.extend(normalize_warnings)

        self._apply_cpu(clean, warnings, errors, applied)
        self._apply_gpu(clean, previous, warnings, errors, applied)
        self._apply_npu(clean, warnings, errors, applied)
        self._apply_smu(
            clean,
            previous,
            warnings,
            errors,
            applied,
            verify_smu=verify_smu,
        )

        result.settings = clean
        result.warnings = _dedupe(warnings)
        result.errors = _dedupe(errors)
        result.applied = applied
        result.ok = not errors
        return result

    def apply_watts(self, settings: Settings) -> ApplyResult:
        """Write only the SMU power/thermal limits.

        Used by the tray/panel slider so changing the watt target never
        touches the CPU, GPU, NPU or firmware profile.
        """
        warnings: list[str] = []
        errors: list[str] = []
        applied: list[str] = []
        result = ApplyResult(dry_run=self.dry_run)
        self._apply_smu(
            settings,
            None,
            warnings,
            errors,
            applied,
            verify_smu=True,
        )
        result.settings = settings
        result.warnings = _dedupe(warnings)
        result.errors = _dedupe(errors)
        result.applied = applied
        result.ok = not errors and bool(applied)
        return result

    def _apply_cpu(
        self,
        settings: Settings,
        warnings: list[str],
        errors: list[str],
        applied: list[str],
    ) -> None:
        if not self._policies:
            warnings.append("cpufreq interfaces not found.")
            return

        if settings.cpu_governor:
            ok = True
            for rel in self._policies:
                available = (self.fs.read(f"{rel}/scaling_available_governors") or "").split()
                if available and settings.cpu_governor not in available:
                    ok = False
                    break
                ok &= self._try_write(
                    f"{rel}/scaling_governor",
                    settings.cpu_governor,
                    "",
                    warnings,
                    errors,
                    applied,
                    quiet=True,
                )
            if ok:
                applied.append(f"governor {settings.cpu_governor}")

        if settings.cpu_epp:
            for rel in self._policies:
                active = (
                    self.fs.read(f"{rel}/energy_performance_preference") or ""
                ).strip()
                if active == settings.cpu_epp:
                    continue
                self._try_write(
                    f"{rel}/energy_performance_preference",
                    settings.cpu_epp,
                    "",
                    warnings,
                    errors,
                    applied,
                    quiet=True,
                )
            applied.append(f"EPP {settings.cpu_epp}")

        if self.caps.cpu_boost:
            target = "1" if settings.cpu_boost else "0"
            if self.fs.read("sys/devices/system/cpu/cpufreq/boost") != target:
                self._try_write(
                    "sys/devices/system/cpu/cpufreq/boost",
                    target,
                    "CPU boost",
                    warnings,
                    errors,
                    applied,
                )

        if settings.cpu_max_mhz and self.caps.cpu_max_mhz:
            target_khz = str(int(settings.cpu_max_mhz) * 1000)
            for rel in self._policies:
                if self.fs.read(f"{rel}/scaling_max_freq") == target_khz:
                    continue
                self._try_write(
                    f"{rel}/scaling_max_freq",
                    target_khz,
                    "",
                    warnings,
                    errors,
                    applied,
                    quiet=True,
                )
            actual = self.current_cpu_max_mhz()
            if not self.dry_run and actual and abs(actual - settings.cpu_max_mhz) > 1:
                warnings.append(
                    f"CPU reported {actual} MHz instead of {settings.cpu_max_mhz} MHz."
                )
            applied.append(f"CPU max {settings.cpu_max_mhz} MHz")

    def _apply_gpu(
        self,
        settings: Settings,
        previous: Settings | None,
        warnings: list[str],
        errors: list[str],
        applied: list[str],
    ) -> None:
        if not self._gpu_rel:
            if settings.gpu_cap:
                warnings.append("amdgpu GPU interface not found.")
            return

        dpm_rel = f"{self._gpu_rel}/power_dpm_force_performance_level"
        if self.fs.exists(dpm_rel):
            self._try_write(
                dpm_rel,
                settings.gpu_dpm,
                f"DPM GPU {settings.gpu_dpm}",
                warnings,
                errors,
                applied,
            )

        if not self.caps.od_available:
            if settings.gpu_cap:
                warnings.append(
                    "SCLK capping is unavailable; the GPU uses automatic DPM."
                )
            return

        if settings.gpu_cap:
            self._write_od(settings.gpu_min_mhz, settings.gpu_max_mhz, warnings, errors, applied)
        elif previous and previous.gpu_cap:
            self._reset_od(warnings, errors, applied)

    def _write_od(
        self,
        low: int,
        high: int,
        warnings: list[str],
        errors: list[str],
        applied: list[str],
    ) -> None:
        assert self._od_rel
        states, _ = self._parse_od(self.fs.read(self._od_rel) or "")
        if not states:
            warnings.append("The GPU OD table cannot be read.")
            return
        indexes = sorted(states)
        first, last = indexes[0], indexes[-1]
        try:
            self._write(self._od_rel, f"s {first} {low}")
            if last != first:
                self._write(self._od_rel, f"s {last} {high}")
            self._write(self._od_rel, "c")
            applied.append(f"SCLK {low}-{high} MHz")
        except OSError as exc:
            errors.append(
                f"SCLK {low}-{high} MHz could not be applied ({exc}). "
                "Check `amdgpu.ppfeaturemask` and the BIOS overdrive support."
            )

    def _reset_od(
        self,
        warnings: list[str],
        errors: list[str],
        applied: list[str],
    ) -> None:
        assert self._od_rel
        try:
            self._write(self._od_rel, "r")
            applied.append("OD reset")
        except OSError as exc:
            warnings.append(f"OD reset failed: {exc}")

    def _apply_npu(
        self,
        settings: Settings,
        warnings: list[str],
        errors: list[str],
        applied: list[str],
    ) -> None:
        if not self._npu_bdf:
            return
        bound = self.npu_bound()
        if settings.npu_enabled == bound:
            return
        target = "bind" if settings.npu_enabled else "unbind"
        rel = f"sys/bus/pci/drivers/amdxdna/{target}"
        if not self.fs.exists(rel):
            warnings.append("NPU driver amdxdna is not available.")
            return
        try:
            self._write(rel, self._npu_bdf)
            applied.append("NPU on" if settings.npu_enabled else "NPU off")
        except OSError as exc:
            # The NPU is optional; a busy driver must not block the CPU/GPU/SMU
            # part of the profile from being saved.
            warnings.append(
                f"NPU could not be {'on' if settings.npu_enabled else 'off'}: {exc}"
            )

    def _apply_smu(
        self,
        settings: Settings,
        previous: Settings | None,
        warnings: list[str],
        errors: list[str],
        applied: list[str],
        *,
        verify_smu: bool,
    ) -> None:
        if not self.caps.ryzenadj:
            if self.caps.ryzenadj_error:
                warnings.append(self.caps.ryzenadj_error)
            return
        mw = int(settings.watts) * 1000
        args = [
            f"--stapm-limit={mw}",
            f"--fast-limit={mw}",
            f"--slow-limit={mw}",
            f"--tctl-temp={int(settings.tctl_limit_c)}",
        ]
        if settings.curve_optimizer < 0 or (
            previous is not None and previous.curve_optimizer < 0
        ):
            # Sending zero clears a previous undervolt.
            args.append(f"--set-coall={int(settings.curve_optimizer)}")
        try:
            rc, out, err = self._run_ryzenadj(args)
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append(f"RyzenAdj failed: {exc}")
            return
        if rc != 0:
            detail = (err or out).strip().splitlines()
            errors.append(
                "RyzenAdj rejected the power limit"
                + (f": {detail[-1]}" if detail else f" (cod {rc}).")
            )
            return
        applied.append(f"SMU {settings.watts} W / {settings.tctl_limit_c} °C")
        if verify_smu and not self.dry_run:
            try:
                rc, out, _ = self._run_ryzenadj(["--info"], read_only=True)
                info = self._parse_info(out) if rc == 0 else {}
            except (OSError, subprocess.SubprocessError):
                info = {}
            actual = info.get("STAPM LIMIT")
            if actual:
                actual_w = actual / 1000
                self.caps.smu_watts = int(round(actual_w))
                if abs(actual_w - settings.watts) > 2:
                    warnings.append(
                        f"SMU reported {actual_w:.0f} W after applying "
                        f"(target was {settings.watts} W)."
                    )

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _write(self, rel: str, value: Any) -> None:
        if self.dry_run:
            self.fs.writes.append((rel, str(value)))
            return
        self.fs.write(rel, value)

    def _try_write(
        self,
        rel: str,
        value: Any,
        label: str,
        warnings: list[str],
        errors: list[str],
        applied: list[str],
        *,
        quiet: bool = False,
    ) -> bool:
        try:
            self._write(rel, value)
        except OSError as exc:
            message = f"{label or rel}: {exc.strerror or exc}"
            if quiet:
                warnings.append(message)
            else:
                errors.append(message)
            return False
        if label:
            applied.append(label)
        return True

    @staticmethod
    def _parse_od(content: str) -> tuple[dict[int, int], tuple[int, int] | None]:
        states: dict[int, int] = {}
        od_range: tuple[int, int] | None = None
        for line in content.splitlines():
            match = OD_RANGE_RE.match(line)
            if match:
                od_range = (int(match.group(1)), int(match.group(2)))
                continue
            match = OD_RE.match(line)
            if match:
                states[int(match.group(1))] = int(match.group(2))
        return states, od_range

    @staticmethod
    def _parse_info(text: str) -> dict[str, float]:
        values: dict[str, float] = {}
        for line in text.splitlines():
            match = INFO_RE.match(line)
            if not match:
                continue
            name = match.group(1).strip()
            raw = match.group(2)
            if raw.lower() == "nan":
                continue
            try:
                values[name] = float(raw)
            except ValueError:
                continue
        return values

    def _run_ryzenadj(self, args: list[str], *, read_only: bool = False) -> tuple[int, str, str]:
        if self.dry_run and not read_only:
            self.fs.writes.append(("ryzenadj", " ".join(args)))
            return 0, "dry-run", ""
        path = self._ryzenadj_path or self.ryzenadj_name
        proc = subprocess.run(
            [path, *args],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    # ------------------------------------------------------------------
    # diagnostics
    # ------------------------------------------------------------------
    def doctor(self) -> list[dict[str, str]]:
        checks: list[dict[str, str]] = []

        def add(name: str, status: str, detail: str) -> None:
            checks.append({"name": name, "status": status, "detail": detail})

        add(
            "System",
            "ok",
            f"{self.caps.machine} · kernel {self.caps.kernel}",
        )
        add(
            "Runtime mode",
            "warn" if self.dry_run else "ok",
            "simulation (no writes)" if self.dry_run else "root daemon",
        )

        secure = _secure_boot()
        add(
            "Secure Boot",
            "ok" if secure == "disabled" else "warn",
            {
                "disabled": "disabled",
                "enabled": "enabled — RyzenAdj cannot write to the SMU",
                "unknown": "could not determine state",
            }.get(secure, secure),
        )

        lockdown = self.fs.read("sys/kernel/security/lockdown") or "unknown"
        add("Kernel lockdown", "ok" if lockdown.startswith("[none]") else "warn", lockdown)

        devmem = self.fs.path("dev/mem")
        add(
            "/dev/mem",
            "ok" if devmem.exists() else "warn",
            "present" if devmem.exists() else "absent — RyzenAdj needs MMIO access",
        )

        cmdline = ""
        try:
            cmdline = Path("/proc/cmdline").read_text(encoding="utf-8").strip()
        except OSError:
            pass
        add(
            "Kernel cmdline",
            "ok" if "iomem=relaxed" in cmdline else "warn",
            "iomem=relaxed present" if "iomem=relaxed" in cmdline else "no iomem=relaxed",
        )

        if self.caps.ryzenadj:
            add(
                "RyzenAdj",
                "ok",
                f"{self.caps.ryzenadj_path} · STAPM {self.caps.smu_watts} W · Tctl {self.caps.smu_tctl} °C",
            )
        else:
            add(
                "RyzenAdj",
                "warn",
                self.caps.ryzenadj_error or "indisponibil",
            )

        add(
            "Firmware profile",
            "ok" if self.caps.platform_profiles else "warn",
            ", ".join(self.caps.platform_profiles) or "ACPI platform_profile not available",
        )

        cpu_ok = bool(self.caps.cpu_max_mhz)
        add(
            "CPU / cpufreq",
            "ok" if cpu_ok else "error",
            f"{self.caps.cpu_min_mhz}–{self.caps.cpu_max_mhz} MHz · EPP "
            + ", ".join(self.caps.epp_options),
        )

        if self.caps.od_available and self.caps.od_overdrive:
            gpu_detail = f"SCLK {self.caps.od_min_mhz}–{self.caps.od_max_mhz} MHz · overdrive active"
            gpu_status = "ok"
        elif self.caps.od_available:
            mask = self.fs.read("sys/module/amdgpu/parameters/ppfeaturemask") or "?"
            try:
                hint = f"amdgpu.ppfeaturemask=0x{int(mask, 0) | 0x4000:x}"
            except ValueError:
                hint = "amdgpu.ppfeaturemask=<current mask | 0x4000>"
            gpu_detail = (
                f"SCLK {self.caps.od_min_mhz}–{self.caps.od_max_mhz} MHz, but bit 0x4000 "
                f"is disabled; add `{hint}` and reboot"
            )
            gpu_status = "warn"
        else:
            gpu_detail = "unavailable (ppfeaturemask / BIOS)"
            gpu_status = "warn"
        add("GPU overdrive", gpu_status, gpu_detail)

        add(
            "NPU",
            "ok" if self.caps.npu else "warn",
            f"{self.caps.npu_bdf} · {'on' if self.npu_bound() else 'off'}"
            if self.caps.npu
            else "amdxdna not found",
        )

        if self.caps.fan_kind == "ec":
            add(
                "Fans",
                "ok",
                f"{len(self.caps.fan_names)} EC fans "
                f"({', '.join(self.caps.fan_names)})",
            )
        else:
            add(
                "Fans",
                "warn",
                "controlled by firmware (EC/BIOS), no PWM/EC interface in the kernel",
            )

        add(
            "power-profiles-daemon",
            "warn" if self.caps.ppd_active else "ok",
            "active — may rewrite the firmware profile"
            if self.caps.ppd_active
            else "inactive",
        )
        return checks


def _secure_boot() -> str:
    try:
        for entry in Path("/sys/firmware/efi/efivars").glob("SecureBoot-*"):
            data = entry.read_bytes()
            if len(data) >= 5:
                return "enabled" if data[4] else "disabled"
    except OSError:
        pass
    try:
        proc = subprocess.run(
            ["mokutil", "--sb-state"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        text = (proc.stdout or proc.stderr).lower()
        if "disabled" in text:
            return "disabled"
        if "enabled" in text:
            return "enabled"
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result
