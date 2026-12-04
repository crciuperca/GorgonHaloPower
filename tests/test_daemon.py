from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gorgonhalopower.backend import PowerBackend  # noqa: E402
from gorgonhalopower.client import Client, ClientError  # noqa: E402
from gorgonhalopower.daemon import PowerDaemon  # noqa: E402
from gorgonhalopower.model import FanSettings, Settings  # noqa: E402
from tests.helpers import make_fake_ryzenadj, make_fixture  # noqa: E402


class DaemonTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = make_fixture(base / "sysfs")
        self.state_file = base / "ryzenadj-state"
        self.ryzenadj = make_fake_ryzenadj(base, self.state_file)
        self.state_dir = base / "state"
        self.socket = base / "control.sock"
        self.daemon = self._make_daemon()
        self.thread = threading.Thread(target=self.daemon.serve_forever, daemon=True)
        self.thread.start()
        self._wait_for_socket()
        self.client = Client(str(self.socket), timeout=4)

    def _make_daemon(self) -> PowerDaemon:
        backend = PowerBackend(self.root, ryzenadj=str(self.ryzenadj))
        return PowerDaemon(
            backend,
            socket_path=str(self.socket),
            state_dir=str(self.state_dir),
            autostart=False,
        )

    def _wait_for_socket(self) -> None:
        for _ in range(100):
            if self.socket.exists():
                return
            time.sleep(0.02)
        raise AssertionError("socket did not appear")

    def tearDown(self) -> None:
        self.daemon.stop()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def test_status(self) -> None:
        data = self.client.status()
        self.assertTrue(data["caps"]["ryzenadj"])
        self.assertEqual(data["settings"]["watts"], 55)
        self.assertEqual(data["sensors"]["cpu_temp_c"], 45.5)
        self.assertEqual(data["state"]["factory_watts"], 55)

    def test_apply_roundtrip(self) -> None:
        settings = Settings(
            watts=25,
            platform_profile="low-power",
            cpu_max_mhz=1800,
            cpu_boost=False,
            cpu_epp="power",
            gpu_cap=True,
            gpu_min_mhz=600,
            gpu_max_mhz=1000,
            npu_enabled=False,
            tctl_limit_c=90,
        )
        response = self.client.apply(settings)
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["result"]["settings"]["watts"], 25)
        self.assertEqual(response["settings"]["watts"], 25)
        self.assertEqual(
            (self.root / "sys/firmware/acpi/platform_profile").read_text().strip(),
            "low-power",
        )
        self.assertTrue((self.state_dir / "state.json").exists())
        status = self.client.status()
        self.assertEqual(status["settings"]["cpu_max_mhz"], 1800)
        self.assertFalse(status["settings"]["npu_enabled"])

    def test_presets(self) -> None:
        presets = self.client.presets()
        self.assertEqual(set(presets), {"remote", "eco", "balanced", "local", "max"})
        self.assertEqual(presets["remote"].watts, 25)
        self.assertEqual(presets["local"].watts, 90)
        self.assertEqual(presets["local"].cpu_max_mhz, 0)
        self.assertEqual(presets["max"].cpu_max_mhz, 0)
        self.assertFalse(presets["remote"].npu_enabled)

    def test_set_autostart(self) -> None:
        response = self.client.set_autostart(False)
        self.assertTrue(response["ok"])
        self.assertFalse(response["state"]["autostart"])
        self.assertFalse(self.client.status()["state"]["autostart"])

    def test_reset_returns_to_factory_watts(self) -> None:
        self.client.apply(Settings(watts=25, cpu_max_mhz=1200))
        response = self.client.reset()
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["settings"]["watts"], 55)
        self.assertEqual(response["settings"]["platform_profile"], "balanced")

    def test_unknown_command(self) -> None:
        with self.assertRaises(ClientError):
            self.client.request("does-not-exist")

    def test_state_survives_restart(self) -> None:
        self.client.apply(Settings(watts=30, cpu_max_mhz=2000))
        self.daemon.stop()
        self.thread.join(timeout=5)

        self.daemon = self._make_daemon()
        self.thread = threading.Thread(target=self.daemon.serve_forever, daemon=True)
        self.thread.start()
        self._wait_for_socket()
        self.client = Client(str(self.socket), timeout=4)
        status = self.client.status()
        self.assertEqual(status["settings"]["watts"], 30)
        self.assertEqual(status["settings"]["cpu_max_mhz"], 2000)

    def test_saved_profile_is_reapplied_on_boot(self) -> None:
        self.client.apply(
            Settings(
                watts=25,
                platform_profile="low-power",
                cpu_max_mhz=1800,
                cpu_boost=False,
            )
        )
        self.daemon.stop()
        self.thread.join(timeout=5)

        # Simulate the next daemon start with autostart enabled.
        self.daemon = self._make_daemon()
        self.daemon.settle = 0.05
        self.daemon._timer = threading.Timer(0.05, self.daemon._startup_apply)
        self.daemon._timer.daemon = True
        self.daemon._timer.start()
        time.sleep(0.8)
        self.daemon.stop()
        self.assertEqual(
            (self.root / "sys/firmware/acpi/platform_profile").read_text().strip(),
            "low-power",
        )
        self.assertEqual(
            (self.root / "sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq")
            .read_text()
            .strip(),
            "1800000",
        )

    def test_doctor_payload(self) -> None:
        checks = self.client.doctor()["checks"]
        names = {check["name"] for check in checks}
        self.assertIn("RyzenAdj", names)
        self.assertIn("CPU / cpufreq", names)
        self.assertTrue(all("status" in check for check in checks))

    def test_set_watts_only_changes_power(self) -> None:
        self.client.apply(
            Settings(watts=55, platform_profile="low-power", cpu_max_mhz=1800)
        )
        before = self.client.status()["settings"]
        response = self.client.set_watts(25)
        self.assertTrue(response["ok"], response)
        after = self.client.status()["settings"]
        self.assertEqual(after["watts"], 25)
        self.assertEqual(after["cpu_max_mhz"], before["cpu_max_mhz"])
        self.assertEqual(after["platform_profile"], before["platform_profile"])
        self.assertEqual(
            (
                self.root / "sys/devices/system/cpu/cpufreq/policy0/scaling_max_freq"
            ).read_text().strip(),
            "1800000",
        )

    def test_fan_apply_and_status(self) -> None:
        data = self.client.status()
        self.assertEqual(data["caps"]["fan_kind"], "ec")
        self.assertEqual(len(data["fan"]["current"]["fans"]), 3)
        response = self.client.apply_fan(
            FanSettings(mode="curve", points=[45, 55, 65, 75, 85], level=2)
        )
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["fan"]["settings"]["mode"], "curve")
        base = self.root / "sys/class/ec_su_axb35/fan1"
        self.assertEqual((base / "rampup_curve").read_text().strip(), "45,55,65,75,85")
        status = self.client.status()
        self.assertEqual(status["fan"]["current"]["fans"][0]["rpm"], 1200)

    def test_fan_settings_survive_restart(self) -> None:
        self.client.apply_fan(
            FanSettings(mode="curve", points=[41, 51, 61, 71, 81], level=2)
        )
        self.daemon.stop()
        self.thread.join(timeout=5)
        self.daemon = self._make_daemon()
        self.daemon._startup_apply()
        self.assertEqual(
            (
                self.root
                / "sys/class/ec_su_axb35/fan1/rampup_curve"
            ).read_text().strip(),
            "41,51,61,71,81",
        )

    def test_partial_apply_returns_details(self) -> None:
        od = self.root / "sys/class/drm/card1/device/pp_od_clk_voltage"
        od.chmod(0o444)
        response = self.client.apply(Settings(watts=40, gpu_cap=True, gpu_max_mhz=1000))
        self.assertFalse(response["ok"])
        self.assertTrue(response["result"]["errors"])
        self.assertIn("SCLK", response["result"]["errors"][0])


if __name__ == "__main__":
    unittest.main()
