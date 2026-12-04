from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gorgonhalopower.backend import PowerBackend  # noqa: E402
from gorgonhalopower.model import FanSettings, Settings  # noqa: E402
from tests.helpers import make_fake_ryzenadj, make_fixture  # noqa: E402


class BackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_fixture(Path(self.tmp.name) / "sysfs")
        self.state = Path(self.tmp.name) / "ryzenadj-state"
        self.ryzenadj = make_fake_ryzenadj(Path(self.tmp.name), self.state)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def backend(self, *, dry_run: bool = False, ryzenadj: str | None = None) -> PowerBackend:
        return PowerBackend(
            self.root,
            ryzenadj=str(ryzenadj or self.ryzenadj),
            dry_run=dry_run,
        )

    def test_detects_hardware(self) -> None:
        backend = self.backend()
        caps = backend.caps
        self.assertTrue(caps.ryzenadj)
        self.assertEqual(caps.smu_watts, 55)
        self.assertEqual(caps.cpu_max_mhz, 5251)
        self.assertEqual(caps.cpu_min_mhz, 601)
        self.assertEqual(caps.cpu_hw_max_mhz, 5251)
        self.assertTrue(caps.od_available)
        self.assertTrue(caps.od_overdrive)
        self.assertEqual((caps.od_min_mhz, caps.od_max_mhz), (600, 3000))
        self.assertTrue(caps.npu)
        self.assertEqual(caps.npu_bdf, "0000:97:00.1")
        self.assertEqual(caps.fan_kind, "ec")
        self.assertEqual(caps.fan_names, ["fan1", "fan2", "fan3"])
        self.assertEqual(caps.platform_profiles, ["low-power", "balanced", "performance"])
        self.assertIn("power", caps.epp_options)

    def test_sensors(self) -> None:
        sensors = self.backend().sensors()
        self.assertAlmostEqual(sensors.package_w or 0, 28.5)
        self.assertAlmostEqual(sensors.cpu_temp_c or 0, 45.5)
        self.assertAlmostEqual(sensors.gpu_temp_c or 0, 42.0)
        self.assertEqual(sensors.cpu_avg_mhz, 2000)
        self.assertEqual(sensors.gpu_sclk_mhz, 1800)
        self.assertEqual(sensors.fan_rpm, 1450)
        self.assertEqual(sensors.npu_state, "active")
        self.assertEqual(sensors.fan_rpms, [1200, 1200, 1200])
        self.assertAlmostEqual(sensors.fan_temp_c or 0, 55.0)
        self.assertAlmostEqual(sensors.ram_total_gib or 0, 186.9, places=1)

    def test_fan_curve_apply(self) -> None:
        backend = self.backend()
        result = backend.apply_fan(
            FanSettings(mode="curve", points=[50, 60, 70, 80, 90], level=4)
        )
        self.assertTrue(result.ok, result.errors)
        for index in range(1, 4):
            base = self.root / f"sys/class/ec_su_axb35/fan{index}"
            self.assertEqual((base / "mode").read_text().strip(), "curve")
            self.assertEqual((base / "rampup_curve").read_text().strip(), "50,60,70,80,90")
            self.assertEqual((base / "rampdown_curve").read_text().strip(), "45,55,65,75,85")

    def test_fan_fixed_and_auto(self) -> None:
        backend = self.backend()
        fixed = backend.apply_fan(FanSettings(mode="fixed", level=2))
        self.assertTrue(fixed.ok)
        base = self.root / "sys/class/ec_su_axb35/fan1"
        self.assertEqual((base / "level").read_text().strip(), "2")
        self.assertEqual((base / "mode").read_text().strip(), "fixed")
        auto = backend.apply_fan(FanSettings(mode="auto"))
        self.assertTrue(auto.ok)
        self.assertEqual((base / "mode").read_text().strip(), "auto")

    def test_fan_unavailable_is_firmware(self) -> None:
        import shutil

        shutil.rmtree(self.root / "sys/class/ec_su_axb35")
        backend = self.backend()
        self.assertEqual(backend.caps.fan_kind, "none")
        result = backend.apply_fan(FanSettings(mode="curve"))
        self.assertTrue(result.ok)
        assert result.settings is not None
        self.assertEqual(result.settings.mode, "none")
        self.assertTrue(any("firmware" in warning for warning in result.warnings))

    def test_apply_writes_everything(self) -> None:
        backend = self.backend()
        settings = Settings(
            watts=25,
            platform_profile="low-power",
            cpu_max_mhz=1800,
            cpu_boost=False,
            cpu_epp="power",
            cpu_governor="powersave",
            gpu_dpm="low",
            gpu_cap=True,
            gpu_min_mhz=600,
            gpu_max_mhz=1000,
            npu_enabled=False,
            curve_optimizer=-10,
            tctl_limit_c=90,
        )
        result = backend.apply(settings)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(
            (self.root / "sys/firmware/acpi/platform_profile").read_text().strip(),
            "low-power",
        )
        for index in range(4):
            policy = self.root / f"sys/devices/system/cpu/cpufreq/policy{index}"
            self.assertEqual((policy / "scaling_max_freq").read_text().strip(), "1800000")
            self.assertEqual((policy / "energy_performance_preference").read_text().strip(), "power")
            self.assertEqual((policy / "scaling_governor").read_text().strip(), "powersave")
        self.assertEqual(
            (self.root / "sys/devices/system/cpu/cpufreq/boost").read_text().strip(), "0"
        )
        self.assertEqual(
            (self.root / "sys/class/drm/card1/device/power_dpm_force_performance_level")
            .read_text()
            .strip(),
            "low",
        )
        od_writes = [
            value
            for rel, value in backend.fs.writes
            if rel.endswith("pp_od_clk_voltage")
        ]
        self.assertEqual(od_writes, ["s 0 600", "s 1 1000", "c"])
        self.assertEqual((self.root / "sys/bus/pci/drivers/amdxdna/unbind").read_text().strip(), "0000:97:00.1")
        log = (Path(str(self.state) + ".log")).read_text()
        self.assertIn("--stapm-limit=25000", log)
        self.assertIn("--set-coall=-10", log)
        self.assertIn("--tctl-temp=90", log)
        self.assertAlmostEqual(backend.caps.smu_watts or 0, 25, places=0)

    def test_apply_clamps_values(self) -> None:
        backend = self.backend()
        settings = Settings(
            watts=999,
            cpu_max_mhz=99999,
            gpu_cap=True,
            gpu_min_mhz=100,
            gpu_max_mhz=99999,
            curve_optimizer=-99,
            tctl_limit_c=200,
        )
        result = backend.apply(settings)
        self.assertTrue(result.ok, result.errors)
        clean = result.settings
        assert clean is not None
        self.assertEqual(clean.watts, 130)
        self.assertEqual(clean.cpu_max_mhz, 5251)
        self.assertEqual(clean.gpu_min_mhz, 600)
        self.assertEqual(clean.gpu_max_mhz, 3000)
        self.assertEqual(clean.curve_optimizer, -30)
        self.assertEqual(clean.tctl_limit_c, 110)
        self.assertTrue(any("Power" in warning for warning in result.warnings))

    def test_curve_optimizer_reset_is_sent(self) -> None:
        backend = self.backend()
        first = backend.apply(Settings(watts=55, curve_optimizer=-15))
        self.assertTrue(first.ok)
        second = backend.apply(Settings(watts=55, curve_optimizer=0), first.settings)
        self.assertTrue(second.ok)
        log = Path(str(self.state) + ".log").read_text()
        self.assertIn("--set-coall=-15", log)
        self.assertIn("--set-coall=0", log)

    def test_profile_change_unlocks_cpu(self) -> None:
        backend = self.backend()
        original_write = backend.fs.write

        def dynamic_write(rel: str, value: object) -> None:
            original_write(rel, value)
            if str(rel).endswith("platform_profile") and str(value) == "performance":
                for index in range(4):
                    policy = (
                        self.root
                        / f"sys/devices/system/cpu/cpufreq/policy{index}"
                        / "cpuinfo_max_freq"
                    )
                    policy.write_text("5251021\n", encoding="utf-8")

        backend.fs.write = dynamic_write  # type: ignore[method-assign]
        result = backend.apply(
            Settings(watts=90, platform_profile="performance", cpu_max_mhz=0)
        )
        self.assertTrue(result.ok, result.errors)
        assert result.settings is not None
        self.assertEqual(result.settings.cpu_max_mhz, 5251)
        self.assertEqual(
            (self.root / "sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq")
            .read_text()
            .strip(),
            "5251000",
        )

    def test_apply_watts_only_touches_smu(self) -> None:
        backend = self.backend()
        backend.apply(
            Settings(
                watts=55,
                platform_profile="low-power",
                cpu_max_mhz=1800,
                gpu_dpm="low",
                npu_enabled=False,
            )
        )
        cpu_before = (
            self.root / "sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq"
        ).read_text().strip()
        profile_before = (
            self.root / "sys/firmware/acpi/platform_profile"
        ).read_text().strip()
        result = backend.apply_watts(
            Settings(watts=25, tctl_limit_c=90, curve_optimizer=0)
        )
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(
            (
                self.root / "sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq"
            ).read_text().strip(),
            cpu_before,
        )
        self.assertEqual(
            (self.root / "sys/firmware/acpi/platform_profile").read_text().strip(),
            profile_before,
        )
        log = Path(str(self.state) + ".log").read_text()
        self.assertIn("--stapm-limit=25000", log)

    def test_without_ryzenadj_warns_and_skips(self) -> None:
        backend = self.backend(ryzenadj=str(Path(self.tmp.name) / "missing"))
        result = backend.apply(Settings(watts=30, cpu_max_mhz=2000))
        self.assertTrue(result.ok)
        self.assertTrue(any("RyzenAdj" in warning for warning in result.warnings))
        self.assertEqual(backend.current_cpu_max_mhz(), 2000)

    def test_dry_run_does_not_write(self) -> None:
        backend = self.backend(dry_run=True)
        before = (self.root / "sys/firmware/acpi/platform_profile").read_text()
        result = backend.apply(Settings(watts=40, platform_profile="performance"))
        self.assertTrue(result.ok)
        self.assertEqual((self.root / "sys/firmware/acpi/platform_profile").read_text(), before)
        self.assertTrue(result.dry_run)
        self.assertTrue(any(rel == "ryzenadj" for rel, _ in backend.fs.writes))

    def test_gpu_cap_blocked_without_overdrive_bit(self) -> None:
        mask_file = self.root / "sys/module/amdgpu/parameters/ppfeaturemask"
        mask_file.write_text("0xfff7bfff\n", encoding="utf-8")
        backend = self.backend()
        self.assertTrue(backend.caps.od_available)
        self.assertFalse(backend.caps.od_overdrive)
        result = backend.apply(Settings(gpu_cap=True, gpu_max_mhz=1000))
        assert result.settings is not None
        self.assertFalse(result.settings.gpu_cap)
        self.assertTrue(any("ppfeaturemask" in warning for warning in result.warnings))

    def test_npu_bind_after_unbind(self) -> None:
        backend = self.backend()
        backend.apply(Settings(npu_enabled=False))
        # The fake tree does not emulate driver unbinding, so just check the
        # request was written and bind is used on the way back up.
        (self.root / "sys/bus/pci/drivers/amdxdna/unbind").write_text("")
        (self.root / "sys/bus/pci/devices/0000:97:00.1/driver").unlink()
        backend2 = PowerBackend(self.root, ryzenadj=str(self.ryzenadj))
        self.assertFalse(backend2.npu_bound())
        result = backend2.apply(Settings(npu_enabled=True))
        self.assertTrue(result.ok)
        self.assertEqual(
            (self.root / "sys/bus/pci/drivers/amdxdna/bind").read_text().strip(),
            "0000:97:00.1",
        )

    def test_settings_validation(self) -> None:
        with self.assertRaises(ValueError):
            Settings.from_mapping({"watts": "25"})
        with self.assertRaises(ValueError):
            Settings.from_mapping({"cpu_boost": 1})
        with self.assertRaises(ValueError):
            Settings.from_mapping({"unknown": 1})


if __name__ == "__main__":
    unittest.main()
