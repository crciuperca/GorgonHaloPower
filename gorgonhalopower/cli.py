"""``gorgonhalopowerctl`` - command line control for Gorgon Halo Power."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from gi.repository import Gio, GLib

from .client import Client, ClientError
from .constants import APP_ID, APP_NAME, APP_VERSION
from .model import FanSettings, Settings


def _fmt_temp(value: float | None) -> str:
    return f"{value:.0f} °C" if value is not None else "—"


def _fmt_w(value: float | None) -> str:
    return f"{value:.1f} W" if value is not None else "—"


def cmd_status(client: Client, args: argparse.Namespace) -> int:
    data = client.status()
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    caps = data["caps"]
    sensors = data["sensors"]
    current = data["current"]
    settings = data["settings"]
    print(f"{APP_NAME} {data.get('version', APP_VERSION)} — {caps.get('machine', '')}")
    print(f"  daemon:      {'simulation' if data.get('dry_run') else 'active'}")
    print(f"  RyzenAdj:    {'yes' if caps.get('ryzenadj') else 'no'} ({caps.get('ryzenadj_error') or 'ok'})")
    print(f"  firmware:    {current.get('platform_profile') or '—'} (available: {', '.join(caps.get('platform_profiles') or []) or '—'})")
    print(f"  package:     {_fmt_w(sensors.get('package_w'))}   CPU {_fmt_temp(sensors.get('cpu_temp_c'))}   GPU {_fmt_temp(sensors.get('gpu_temp_c'))}")
    print(f"  CPU:         {sensors.get('cpu_avg_mhz') or '—'} MHz / max {current.get('cpu_max_mhz') or '—'} MHz   EPP {current.get('cpu_epp') or '—'}")
    od_note = ""
    if caps.get("od_available") and not caps.get("od_overdrive"):
        od_note = "  (SCLK cap locked: ppfeaturemask is missing bit 0x4000)"
    print(
        f"  GPU:         {sensors.get('gpu_sclk_mhz') or '—'} MHz   "
        f"DPM {current.get('gpu_dpm') or '—'}   OD {current.get('gpu_od') or '—'}{od_note}"
    )
    print(f"  NPU:         {sensors.get('npu_state')}   RAM {sensors.get('ram_used_gib')}/{sensors.get('ram_total_gib')} GiB")
    print(f"  target:      {settings.get('watts')} W   Tctl {settings.get('tctl_limit_c')} °C   CO {settings.get('curve_optimizer')}")
    print(f"  autostart:   {'yes' if data['state'].get('autostart') else 'no'}   last applied: {data['state'].get('last_applied') or '—'}")
    return 0


def _base_settings(client: Client) -> Settings:
    return Settings.from_mapping(client.status()["settings"])


def cmd_apply(client: Client, args: argparse.Namespace) -> int:
    data = _base_settings(client).to_dict()
    overrides = {
        "watts": args.watts,
        "cpu_max_mhz": args.cpu_max,
        "cpu_epp": args.epp,
        "cpu_governor": args.governor,
        "platform_profile": args.profile,
        "gpu_dpm": args.gpu_dpm,
        "gpu_min_mhz": args.gpu_min,
        "gpu_max_mhz": args.gpu_max,
        "curve_optimizer": args.co,
        "tctl_limit_c": args.tctl,
    }
    for key, value in overrides.items():
        if value is not None:
            data[key] = value
    if args.boost is not None:
        data["cpu_boost"] = args.boost
    if args.gpu_cap is not None:
        data["gpu_cap"] = args.gpu_cap
    if args.npu is not None:
        data["npu_enabled"] = args.npu
    if args.profile is not None and args.cpu_max is None:
        # Changing the firmware profile can unlock the CPU; let the daemon
        # pick the new ceiling instead of keeping the old one.
        data["cpu_max_mhz"] = 0
    settings = Settings.from_mapping(data)
    response = client.apply(settings)
    _print_result(response)
    return 0 if response.get("ok") else 1


def cmd_preset(client: Client, args: argparse.Namespace) -> int:
    presets = client.presets()
    if args.name not in presets:
        print(f"unknown preset: {args.name}", file=sys.stderr)
        return 2
    settings = presets[args.name]
    response = client.apply(settings)
    _print_result(response)
    return 0 if response.get("ok") else 1


def cmd_reset(client: Client, args: argparse.Namespace) -> int:
    response = client.reset()
    _print_result(response)
    return 0 if response.get("ok") else 1


def cmd_autostart(client: Client, args: argparse.Namespace) -> int:
    client.set_autostart(args.value)
    print(f"Autostart: {'on' if args.value else 'off'}")
    return 0


def cmd_refresh(client: Client, args: argparse.Namespace) -> int:
    client.refresh()
    print("Capabilities refreshed.")
    return 0


def cmd_fan(client: Client, args: argparse.Namespace) -> int:
    data = client.status()
    fan_data = data.get("fan") or {}
    settings = FanSettings.from_mapping(fan_data.get("settings") or {})
    if args.mode is None and args.points is None and args.level is None:
        caps = data.get("caps") or {}
        current = fan_data.get("current") or {}
        if caps.get("fan_kind") != "ec":
            print("Fans: controlled by firmware (EC/BIOS), no Linux interface.")
            return 0
        print(f"Mode: {settings.mode}   thresholds: {','.join(map(str, settings.points))} °C   fixed level: {settings.level}")
        for fan in current.get("fans") or []:
            print(
                f"  {fan.get('name')}: {fan.get('rpm')} RPM   mode {fan.get('mode')}   "
                f"rampup {','.join(map(str, fan.get('rampup') or []))}"
            )
        if current.get("temp_c") is not None:
            print(f"  EC temperature: {current['temp_c']} °C")
        return 0

    if args.points is not None:
        try:
            points = [int(token) for token in args.points.replace(" ", "").split(",")]
        except ValueError:
            print("--points must be 5 comma-separated numbers", file=sys.stderr)
            return 2
        if len(points) != 5:
            print("--points must contain exactly 5 temperatures", file=sys.stderr)
            return 2
        settings.points = points
    if args.mode is not None:
        settings.mode = args.mode
    if args.level is not None:
        settings.level = args.level
    response = client.apply_fan(settings)
    result = response.get("fan_result") or {}
    for warning in result.get("warnings") or []:
        print(f"! {warning}")
    for error in result.get("errors") or []:
        print(f"✗ {error}", file=sys.stderr)
    if result.get("dry_run"):
        print("(simulation: nothing was written)")
    if result.get("ok"):
        settings = FanSettings.from_mapping(result.get("settings") or {})
        print(f"Fans: {settings.mode} · {','.join(map(str, settings.points))} °C · level {settings.level}")
    return 0 if result.get("ok") else 1



def cmd_watts(client: Client, args: argparse.Namespace) -> int:
    data = client.status()
    print(data["settings"]["watts"])
    return 0


def cmd_set_watts(client: Client, args: argparse.Namespace) -> int:
    response = client.set_watts(args.watts)
    result = response.get("watts_result") or {}
    for warning in result.get("warnings") or []:
        print(f"! {warning}")
    for error in result.get("errors") or []:
        print(f"✗ {error}", file=sys.stderr)
    if result.get("ok"):
        print(f"Power limit: {args.watts} W")
    return 0 if result.get("ok") else 1


def cmd_close(client: Client, args: argparse.Namespace) -> int:
    path = "/" + APP_ID.replace(".", "/")
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        connection.call_sync(
            APP_ID,
            path,
            "org.gtk.Actions",
            "Activate",
            GLib.Variant("(sava{sv})", ("quit", [], {})),
            None,
            Gio.DBusCallFlags.NONE,
            1500,
            None,
        )
    except GLib.Error:
        return 0
    print("Window closed.")
    return 0

def cmd_doctor(client: Client, args: argparse.Namespace) -> int:
    checks = client.doctor().get("checks", [])
    symbols = {"ok": "✓", "warn": "!", "error": "✗"}
    for check in checks:
        symbol = symbols.get(check.get("status"), "?")
        print(f"[{symbol}] {check.get('name')}: {check.get('detail')}")
    return 0 if all(c.get("status") != "error" for c in checks) else 1


def _print_result(response: dict[str, Any]) -> None:
    result = response.get("result") or {}
    if result.get("dry_run"):
        print("(simulation: nothing was written)")
    for warning in result.get("warnings") or []:
        print(f"! {warning}")
    for error in result.get("errors") or []:
        print(f"✗ {error}", file=sys.stderr)
    if result.get("ok"):
        settings = result.get("settings") or {}
        gpu_text = (
            f"{settings.get('gpu_max_mhz')} MHz"
            if settings.get("gpu_cap")
            else "auto"
        )
        print(
            f"Applied: {settings.get('watts')} W · CPU {settings.get('cpu_max_mhz')} MHz · "
            f"GPU {gpu_text} · {settings.get('platform_profile')}"
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gorgonhalopowerctl", description="Control Gorgon Halo Power from the terminal")
    parser.add_argument("--socket", default=None, help="alternative socket")
    parser.add_argument("--json", action="store_true", help="JSON output (status)")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="current status")
    status.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    status.set_defaults(func=cmd_status)

    apply = sub.add_parser("apply", help="apply settings")
    apply.add_argument("--watts", type=int)
    apply.add_argument("--cpu-max", type=int, dest="cpu_max", help="MHz")
    apply.add_argument("--boost", action=argparse.BooleanOptionalAction, default=None)
    apply.add_argument("--epp")
    apply.add_argument("--governor")
    apply.add_argument("--profile")
    apply.add_argument("--gpu-dpm", choices=("auto", "low", "high"))
    apply.add_argument("--gpu-cap", action=argparse.BooleanOptionalAction, default=None)
    apply.add_argument("--gpu-min", type=int, dest="gpu_min")
    apply.add_argument("--gpu-max", type=int, dest="gpu_max")
    apply.add_argument("--npu", action=argparse.BooleanOptionalAction, default=None)
    apply.add_argument("--co", type=int, help="Curve Optimizer (-30…0)")
    apply.add_argument("--tctl", type=int)
    apply.set_defaults(func=cmd_apply)

    preset = sub.add_parser("preset", help="apply a preset")
    preset.add_argument("name", choices=("remote", "eco", "balanced", "local", "max"))
    preset.set_defaults(func=cmd_preset)

    reset = sub.add_parser("reset", help="reset to defaults")
    reset.set_defaults(func=cmd_reset)

    autostart = sub.add_parser("autostart", help="enable/disable reapply at boot")
    autostart.add_argument("value", type=_bool_arg)
    autostart.set_defaults(func=cmd_autostart)

    refresh = sub.add_parser("refresh", help="rescan hardware")
    refresh.set_defaults(func=cmd_refresh)

    fan = sub.add_parser("fan", help="fan status and curve")
    fan.add_argument("--mode", choices=("none", "auto", "curve", "fixed"))
    fan.add_argument("--points", help="5 comma-separated temperature thresholds")
    fan.add_argument("--level", type=int, help="fixed level 0–5")
    fan.set_defaults(func=cmd_fan)

    watts = sub.add_parser("watts", help="print the current power limit")
    watts.set_defaults(func=cmd_watts)

    set_watts = sub.add_parser("set-watts", help="change only the power limit")
    set_watts.add_argument("watts", type=int)
    set_watts.set_defaults(func=cmd_set_watts)

    close = sub.add_parser("close", help="close the GTK window")
    close.set_defaults(func=cmd_close)

    doctor = sub.add_parser("doctor", help="environment checks")
    doctor.set_defaults(func=cmd_doctor)
    return parser


def _bool_arg(value: str) -> bool:
    mapping = {"on": True, "off": False, "1": True, "0": False, "true": True, "false": False}
    try:
        return mapping[value.lower()]
    except KeyError as exc:
        raise argparse.ArgumentTypeError("use on/off") from exc


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    client = Client(args.socket)
    try:
        return int(args.func(client, args))
    except ClientError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
