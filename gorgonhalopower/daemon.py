"""Privileged Gorgon Halo Power daemon.

The daemon owns every write to sysfs/SMU.  The GTK application and the CLI
talk to it over a small JSON protocol on a Unix socket.
"""

from __future__ import annotations

import argparse
import grp
import json
import logging
import os
import signal
import socket
import socketserver
import struct
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .backend import PowerBackend
from .constants import (
    ALLOWED_UIDS_FILE,
    APP_NAME,
    APP_VERSION,
    CO_MAX,
    CO_MIN,
    DEFAULT_SOCKET,
    DEFAULT_STATE_DIR,
    TCTL_MAX,
    TCTL_MIN,
    WATTS_MAX,
    WATTS_MIN,
)
from .model import (
    ApplyResult,
    Capabilities,
    FanApplyResult,
    FanSettings,
    Settings,
    hardware_defaults,
)

LOG = logging.getLogger("gorgonhalopowerd")
MAX_LINE = 256 * 1024


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"


class StateStore:
    """Atomic JSON state file under /var/lib/gorgonhalopower."""

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.dir = Path(directory)
        self.path = self.dir / "state.json"
        self.data: dict[str, Any] = {}

    def load(self) -> dict[str, Any]:
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(self.data, dict):
                self.data = {}
        except (OSError, ValueError):
            self.data = {}
        return self.data

    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.dir, 0o750)
        except OSError:
            pass
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)


class PowerDaemon:
    def __init__(
        self,
        backend: PowerBackend,
        *,
        socket_path: str,
        state_dir: str,
        autostart: bool = True,
        settle: float = 8.0,
    ) -> None:
        self.backend = backend
        self.socket_path = socket_path
        self.store = StateStore(state_dir)
        self.settle = settle
        self.lock = threading.RLock()
        self.started_at = time.time()
        self.last_applied: str | None = None
        self.server: socketserver.BaseServer | None = None
        self._timer: threading.Timer | None = None
        self._allowed_uids = _read_allowed_uids()
        self._allowed_gid = _group_id("gorgonhalopower")

        state = self.store.load()
        self.boot_id = _boot_id()
        saved = state.get("settings")
        if isinstance(saved, dict):
            try:
                self.settings = Settings.from_mapping(saved)
            except ValueError:
                LOG.warning("Saved state is invalid; starting from hardware.")
                self.settings = self.backend.read_settings()
        else:
            self.settings = self.backend.read_settings()

        saved_fan = state.get("fan")
        if isinstance(saved_fan, dict):
            try:
                self.fan = FanSettings.from_mapping(saved_fan)
            except ValueError:
                LOG.warning("Saved fan state is invalid; reading hardware.")
                self.fan = self.backend.read_fan_settings()
        else:
            self.fan = self.backend.read_fan_settings()
        if self.backend.caps.fan_kind != "ec":
            self.fan.mode = "none"

        factory = state.get("factory")
        if (
            not isinstance(factory, dict)
            or state.get("boot_id") != self.boot_id
            or factory.get("watts") is None
        ):
            factory = {
                "watts": self.backend.caps.smu_watts,
                "tctl": self.backend.caps.smu_tctl,
            }
            state["boot_id"] = self.boot_id
            state["factory"] = factory
            self.store.data = state
            try:
                self.store.save()
            except OSError:
                LOG.warning("Cannot save initial state; continuing without persistence.")
        self.factory = factory

        saved_autostart = state.get("autostart")
        self.autostart = bool(saved_autostart) if saved_autostart is not None else True
        self.settings.autostart = self.autostart
        self.last_applied = state.get("last_applied")
        self.npu_bdf = state.get("npu_bdf") or self.backend.caps.npu_bdf
        if self.npu_bdf and not self.backend.caps.npu_bdf:
            self.backend._npu_bdf_hint = self.npu_bdf  # type: ignore[attr-defined]
            self.backend.refresh_caps()

        # Never touch the hardware on the very first start (no saved profile):
        # the factory limits should stay in place until the user asks for a
        # change.
        if autostart and self.autostart and isinstance(saved, dict):
            self._timer = threading.Timer(self.settle, self._startup_apply)
            self._timer.daemon = True
            self._timer.start()
            LOG.info("Reapplying the saved profile in %.0f s.", self.settle)

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def serve_forever(self) -> None:
        self.socket_path = self.socket_path
        directory = os.path.dirname(self.socket_path) or "."
        os.makedirs(directory, exist_ok=True)
        try:
            os.unlink(self.socket_path)
        except FileNotFoundError:
            pass
        server = _UnixServer(self.socket_path, _Handler)
        server.daemon_ref = self  # type: ignore[attr-defined]
        self.server = server
        try:
            # Authentication is done with SO_PEERCRED + allowed_uids/group, so
            # the socket itself can be reachable without requiring the user to
            # log out and back in for the new "gorgonhalopower" group to take effect.
            os.chmod(self.socket_path, 0o666)
        except OSError:
            pass
        if self._allowed_gid is not None and os.geteuid() == 0:
            try:
                os.chown(self.socket_path, 0, self._allowed_gid)
            except OSError:
                pass
        LOG.info("%s %s listening on %s", APP_NAME, APP_VERSION, self.socket_path)
        try:
            server.serve_forever(poll_interval=0.25)
        finally:
            server.server_close()
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass

    def stop(self) -> None:
        if self._timer:
            self._timer.cancel()
        if self.server:
            self.server.shutdown()

    def _startup_apply(self) -> None:
        try:
            LOG.info("Reapplying the saved profile at startup.")
            with self.lock:
                result = self.apply(self.settings, source="boot")
                if self.fan.mode != "none":
                    self.apply_fan(self.fan, source="boot")
            if not result.ok:
                LOG.warning("Startup apply reported errors: %s", result.errors)
        except Exception:  # pragma: no cover - defensive
            LOG.exception("Startup profile apply failed.")

    # ------------------------------------------------------------------
    # authorization
    # ------------------------------------------------------------------
    def authorized(self, pid: int, uid: int, gid: int) -> bool:
        if uid == 0 or uid == os.geteuid():
            return True
        if uid in self._allowed_uids:
            return True
        if self._allowed_gid is not None and gid == self._allowed_gid:
            return True
        if self._allowed_gid is not None:
            groups = _process_groups(pid)
            if self._allowed_gid in groups:
                return True
        return False

    # ------------------------------------------------------------------
    # request handling
    # ------------------------------------------------------------------
    def handle(self, request: Any) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise ValueError("invalid request")
        cmd = request.get("cmd")
        if not isinstance(cmd, str):
            raise ValueError("missing command")
        if cmd == "ping":
            return {"ok": True, "version": APP_VERSION, "dry_run": self.backend.dry_run}
        if cmd == "status":
            with self.lock:
                return self.status()
        if cmd == "apply":
            if "settings" not in request:
                raise ValueError("missing settings object")
            settings = Settings.from_mapping(request["settings"])
            with self.lock:
                result = self.apply(settings, source="manual")
            status = self.status()
            status["ok"] = result.ok
            status["result"] = result.to_dict()
            return status
        if cmd == "set_watts":
            watts = request.get("watts")
            if isinstance(watts, bool) or not isinstance(watts, int):
                raise ValueError("watts must be an integer")
            if not WATTS_MIN <= watts <= WATTS_MAX:
                raise ValueError(f"watts must be between {WATTS_MIN} and {WATTS_MAX}")
            with self.lock:
                result = self.apply_watts(watts)
            status = self.status()
            status["ok"] = result.ok
            status["watts_result"] = result.to_dict()
            return status
        if cmd == "apply_fan":
            if "fan" not in request:
                raise ValueError("missing fan object")
            fan = FanSettings.from_mapping(request["fan"])
            with self.lock:
                result = self.apply_fan(fan, source="manual")
            status = self.status()
            status["ok"] = result.ok
            status["fan_result"] = result.to_dict()
            return status
        if cmd == "set_autostart":
            value = request.get("value")
            if not isinstance(value, bool):
                raise ValueError("value must be true or false")
            with self.lock:
                self.autostart = value
                self.settings.autostart = value
                self._persist()
            return {"ok": True, **self.status()}
        if cmd == "reset":
            with self.lock:
                result = self.reset(source="reset")
            status = self.status()
            status["ok"] = result.ok
            status["result"] = result.to_dict()
            return status
        if cmd == "refresh":
            with self.lock:
                self.backend.refresh_caps()
                self.backend.caps.npu_bdf = self.backend.caps.npu_bdf or self.npu_bdf
            return {"ok": True, **self.status()}
        if cmd == "doctor":
            with self.lock:
                checks = self.backend.doctor()
            return {"ok": True, "checks": checks}
        if cmd == "presets":
            from .model import preset

            return {
                "ok": True,
                "presets": {
                    name: preset(name, self.backend.caps).to_dict()
                    for name in ("remote", "eco", "balanced", "local", "max")
                },
            }
        raise ValueError(f"unknown command: {cmd}")

    def status(self) -> dict[str, Any]:
        # power-profiles-daemon (or the BIOS) may change the ACPI profile
        # behind our back.  Refresh the CPU ceiling before reporting it.
        current_profile = self.backend.current_platform_profile()
        if current_profile and current_profile != self.settings.platform_profile:
            self.backend._discover_cpu()  # type: ignore[attr-defined]
        caps = self.backend.caps
        return {
            "ok": True,
            "version": APP_VERSION,
            "dry_run": self.backend.dry_run,
            "settings": self.settings.to_dict(),
            "fan": {
                "settings": self.fan.to_dict(),
                "current": self.backend.fan_snapshot(),
            },
            "current": self.backend.state_snapshot(),
            "sensors": self.backend.sensors().to_dict(),
            "caps": caps.to_dict(),
            "limits": {
                "watts_min": WATTS_MIN,
                "watts_max": WATTS_MAX,
                "tctl_min": TCTL_MIN,
                "tctl_max": TCTL_MAX,
                "co_min": CO_MIN,
                "co_max": CO_MAX,
                "cpu_min_mhz": caps.cpu_min_mhz,
                "cpu_max_mhz": caps.cpu_max_mhz,
                "gpu_min_mhz": caps.od_min_mhz,
                "gpu_max_mhz": caps.od_max_mhz,
            },
            "state": {
                "autostart": self.autostart,
                "last_applied": self.last_applied,
                "factory_watts": self.factory.get("watts"),
                "factory_tctl": self.factory.get("tctl"),
                "started_at": self.started_at,
            },
        }

    # ------------------------------------------------------------------
    # state changes
    # ------------------------------------------------------------------
    def apply(self, settings: Settings, *, source: str) -> ApplyResult:
        previous = self.settings
        result = self.backend.apply(settings, previous)
        if result.settings:
            result.settings.autostart = self.autostart
            if result.ok or result.applied:
                self.settings = result.settings
                self.last_applied = _now()
                self._persist()
            else:
                # Nothing at all was written; expose the requested values in
                # the response but keep the last known-good state on disk.
                self.settings = result.settings
        LOG.info(
            "Apply (%s): ok=%s applied=%s warnings=%s errors=%s",
            source,
            result.ok,
            result.applied,
            result.warnings,
            result.errors,
        )
        self._remember_npu()
        return result

    def apply_watts(self, watts: int) -> ApplyResult:
        candidate = self.settings.copy(watts=watts)
        result = self.backend.apply_watts(candidate)
        if result.ok and result.applied:
            self.settings = candidate
            self.last_applied = _now()
            self._persist()
        LOG.info(
            "Set watts (%s W): ok=%s applied=%s warnings=%s errors=%s",
            watts,
            result.ok,
            result.applied,
            result.warnings,
            result.errors,
        )
        return result

    def reset(self, *, source: str) -> ApplyResult:
        caps = self.backend.caps
        settings = hardware_defaults(caps)
        factory_watts = self.factory.get("watts")
        if isinstance(factory_watts, int) and factory_watts > 0:
            settings.watts = factory_watts
        settings.autostart = self.autostart
        result = self.apply(settings, source=source)
        self.fan = FanSettings(
            mode="auto" if self.backend.caps.fan_kind == "ec" else "none",
        )
        self.apply_fan(self.fan, source=source)
        return result

    def apply_fan(self, fan: FanSettings, *, source: str) -> FanApplyResult:
        result = self.backend.apply_fan(fan)
        if result.settings:
            if result.ok or result.applied:
                self.fan = result.settings
                self.last_applied = _now()
                self._persist()
            else:
                self.fan = result.settings
        LOG.info(
            "Fans (%s): ok=%s applied=%s warnings=%s errors=%s",
            source,
            result.ok,
            result.applied,
            result.warnings,
            result.errors,
        )
        return result

    def _remember_npu(self) -> None:
        bdf = self.backend.caps.npu_bdf or self.npu_bdf
        if bdf and bdf != self.store.data.get("npu_bdf"):
            self.store.data["npu_bdf"] = bdf
            try:
                self.store.save()
            except OSError:
                LOG.warning("Cannot save the NPU BDF.")

    def _persist(self) -> None:
        self.store.data.update(
            {
                "settings": self.settings.to_dict(),
                "fan": self.fan.to_dict(),
                "autostart": self.autostart,
                "boot_id": self.boot_id,
                "factory": self.factory,
                "last_applied": self.last_applied,
            }
        )
        try:
            self.store.save()
        except OSError:
            LOG.exception("Could not save state.")


class _UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def get_request(self):  # type: ignore[override]
        request, _ = super().get_request()
        return request, None


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        daemon: PowerDaemon = self.server.daemon_ref  # type: ignore[attr-defined]
        peer = _peer_credentials(self.request)
        if peer is None or not daemon.authorized(*peer):
            self._reply({"ok": False, "error": "access denied"})
            return
        self.request.settimeout(15)
        try:
            raw = self.rfile.readline(MAX_LINE)
        except OSError:
            return
        if not raw:
            return
        try:
            request = json.loads(raw.decode("utf-8"))
            response = daemon.handle(request)
        except ValueError as exc:
            response = {"ok": False, "error": str(exc)}
        except Exception as exc:  # pragma: no cover - defensive
            LOG.exception("Request failed")
            response = {"ok": False, "error": f"internal error: {exc}"}
        self._reply(response)

    def _reply(self, payload: dict[str, Any]) -> None:
        try:
            self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
            self.wfile.flush()
        except OSError:
            pass


def _peer_credentials(sock: socket.socket) -> tuple[int, int, int] | None:
    try:
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, uid, gid = struct.unpack("3i", raw)
        return pid, uid, gid
    except OSError:
        return None


def _process_groups(pid: int) -> set[int]:
    try:
        text = Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    for line in text.splitlines():
        if line.startswith("Groups:"):
            try:
                return {int(value) for value in line.split(":", 1)[1].split()}
            except ValueError:
                return set()
    return set()


def _read_allowed_uids() -> set[int]:
    try:
        text = Path(ALLOWED_UIDS_FILE).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    uids: set[int] = set()
    for token in text.replace(",", " ").split():
        try:
            uids.add(int(token))
        except ValueError:
            continue
    return uids


def _group_id(name: str) -> int | None:
    try:
        return grp.getgrnam(name).gr_gid
    except KeyError:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gorgonhalopowerd", description="Gorgon Halo Power root daemon")
    parser.add_argument("--socket", default=os.environ.get("GORGONHALOPOWER_SOCKET", DEFAULT_SOCKET))
    parser.add_argument("--state-dir", default=os.environ.get("GORGONHALOPOWER_STATE_DIR", DEFAULT_STATE_DIR))
    parser.add_argument("--sysfs-root", default="/", help=argparse.SUPPRESS)
    parser.add_argument("--ryzenadj", default=os.environ.get("GORGONHALOPOWER_RYZENADJ", "ryzenadj"))
    parser.add_argument("--dry-run", action="store_true", help="do not write to sysfs or the SMU")
    parser.add_argument(
        "--no-startup-apply",
        action="store_true",
        help="do not reapply the saved profile at startup",
    )
    parser.add_argument("--settle", type=float, default=8.0, help=argparse.SUPPRESS)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    backend = PowerBackend(
        args.sysfs_root,
        ryzenadj=args.ryzenadj,
        dry_run=args.dry_run,
    )
    daemon = PowerDaemon(
        backend,
        socket_path=args.socket,
        state_dir=args.state_dir,
        autostart=not args.no_startup_apply,
        settle=args.settle,
    )

    def _signal(signum: int, frame: Any) -> None:
        LOG.info("Semnal %s, opresc.", signum)
        threading.Thread(target=daemon.stop, daemon=True).start()

    signal.signal(signal.SIGTERM, _signal)
    signal.signal(signal.SIGINT, _signal)
    try:
        daemon.serve_forever()
    except OSError as exc:
        LOG.error("Cannot start the server: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
