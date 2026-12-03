"""Session status-bar icon for Gorgon Halo Power.

This process is deliberately separate from the GTK4 window: Ubuntu's
AppIndicator host speaks the GTK3 Ayatana API, and GTK3 and GTK4 cannot share
a process.  It stays alive in the background, shows an icon in the top bar and
offers exactly two actions: Open (show the window) and Stop (close the window
and the indicator).
"""

from __future__ import annotations

import signal
import subprocess
import sys
from typing import Any

import gi

try:
    gi.require_version("Gtk", "3.0")
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import Gio, GLib, Gtk  # noqa: E402
    from gi.repository import AyatanaAppIndicator3 as AppIndicator  # noqa: E402
except (ValueError, ImportError) as exc:  # pragma: no cover - depends on host
    print(
        "Iconița are nevoie de: sudo apt install gir1.2-ayatanaappindicator3-0.1",
        file=sys.stderr,
    )
    raise SystemExit(1) from exc

from .constants import APP_ID, APP_NAME, APP_VERSION
from .session import acquire_lock, open_gui_command


def _quit_gui() -> None:
    """Ask a running GTK application to activate its ``quit`` action."""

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
        # The window simply was not open.
        pass


class Tray:
    def __init__(self, icon_name: str | None = None) -> None:
        self._lock = acquire_lock()
        if self._lock is None:
            raise SystemExit(0)

        icon = icon_name or APP_ID
        try:
            if not Gtk.IconTheme.get_default().has_icon(icon):
                icon = "utilities-system-monitor-symbolic"
        except Exception:
            pass
        self.indicator = AppIndicator.Indicator.new(
            "gorgonhalopower",
            icon,
            AppIndicator.IndicatorCategory.SYSTEM_SERVICES,
        )
        self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        self.indicator.set_title(APP_NAME)

        self.menu = Gtk.Menu()
        header = Gtk.MenuItem(label=APP_NAME)
        header.set_sensitive(False)
        self.menu.append(header)
        self.menu.append(Gtk.SeparatorMenuItem())

        self.open_item = Gtk.MenuItem(label="Open")
        self.open_item.connect("activate", self._on_open)
        self.menu.append(self.open_item)

        self.stop_item = Gtk.MenuItem(label="Stop")
        self.stop_item.connect("activate", self._on_stop)
        self.menu.append(self.stop_item)
        self.menu.show_all()
        self.indicator.set_menu(self.menu)

    def _on_open(self, *_args: Any) -> None:
        subprocess.Popen(
            open_gui_command(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )

    def _on_stop(self, *_args: Any) -> None:
        _quit_gui()
        Gtk.main_quit()

    def run(self) -> int:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_args: Gtk.main_quit())
        Gtk.main()
        return 0


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="gorgonhalopower-tray", description="Iconița Gorgon Halo Power din bara de sus")
    parser.add_argument("--icon", default=None, help="nume de iconiță alternativ (debug)")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    args, _ = parser.parse_known_args(argv)
    try:
        tray = Tray(args.icon)
    except SystemExit:
        return 0
    return tray.run()


if __name__ == "__main__":
    sys.exit(main())
