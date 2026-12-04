"""Session helpers that do not import GTK.

The GUI (GTK4) and the tray (GTK3) must live in separate processes, so this
module only uses GLib/Gio and subprocesses.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from gi.repository import GLib

from .constants import TRAY_LOCK_NAME


def runtime_dir() -> Path:
    try:
        return Path(GLib.get_user_runtime_dir())
    except (GLib.Error, AttributeError):
        return Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))


def acquire_lock() -> Any | None:
    path = runtime_dir() / TRAY_LOCK_NAME
    try:
        handle = open(path, "w", encoding="utf-8")
    except OSError:
        return None
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def tray_is_running() -> bool:
    path = runtime_dir() / TRAY_LOCK_NAME
    try:
        handle = open(path, "r+", encoding="utf-8")
    except OSError:
        return False
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.flock(handle, fcntl.LOCK_UN)
        return False
    finally:
        handle.close()


def tray_command() -> list[str]:
    installed = shutil.which("gorgonhalopower-tray")
    if installed:
        return [installed]
    return [sys.executable, "-m", "gorgonhalopower.tray"]


def ensure_tray() -> None:
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if "gnome" in desktop or "ubuntu" in desktop:
        # GNOME uses the Shell extension (with the power slider), not the
        # GTK3 AppIndicator fallback.
        return
    if tray_is_running():
        return
    subprocess.Popen(
        tray_command(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        start_new_session=True,
    )


def open_gui_command() -> list[str]:
    installed = shutil.which("gorgonhalopower")
    if installed:
        return [installed]
    return [sys.executable, "-m", "gorgonhalopower"]
