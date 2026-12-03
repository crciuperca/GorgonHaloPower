"""JSON-over-Unix-socket client for the Gorgon Halo Power daemon."""

from __future__ import annotations

import json
import os
import socket
from typing import Any

from .constants import DEFAULT_SOCKET
from .model import FanSettings, Settings

MAX_RESPONSE = 4 * 1024 * 1024


class ClientError(RuntimeError):
    pass


class Client:
    def __init__(self, socket_path: str | None = None, timeout: float = 8.0) -> None:
        self.socket_path = socket_path or os.environ.get("GORGONHALOPOWER_SOCKET", DEFAULT_SOCKET)
        self.timeout = timeout

    def request(self, cmd: str, **payload: Any) -> dict[str, Any]:
        message = {"cmd": cmd, **payload}
        raw = json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self.socket_path)
            sock.sendall(raw)
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > MAX_RESPONSE:
                    raise ClientError("răspuns prea mare")
                if b"\n" in chunk:
                    break
        except FileNotFoundError as exc:
            raise ClientError(
                f"serviciul Gorgon Halo Power nu rulează (lipsește {self.socket_path})"
            ) from exc
        except ConnectionRefusedError as exc:
            raise ClientError("serviciul Gorgon Halo Power nu răspunde") from exc
        except PermissionError as exc:
            raise ClientError(
                f"nu am permisiunea de a accesa {self.socket_path}; rulează instalarea"
            ) from exc
        except socket.timeout as exc:
            raise ClientError("serviciul Gorgon Halo Power nu a răspuns la timp") from exc
        finally:
            sock.close()
        if not chunks:
            raise ClientError("răspuns gol de la serviciu")
        try:
            response = json.loads(b"".join(chunks).decode("utf-8").splitlines()[0])
        except (ValueError, IndexError) as exc:
            raise ClientError("răspuns invalid de la serviciu") from exc
        if not isinstance(response, dict):
            raise ClientError("răspuns invalid de la serviciu")
        # ``ok: false`` with an ``error`` field is a protocol/authorization
        # failure.  An apply that partially failed still returns the full
        # result payload and must reach the caller.
        if response.get("ok") is False and response.get("error"):
            raise ClientError(str(response.get("error") or "cerere refuzată"))
        return response

    def ping(self) -> dict[str, Any]:
        return self.request("ping")

    def status(self) -> dict[str, Any]:
        return self.request("status")

    def apply(self, settings: Settings) -> dict[str, Any]:
        return self.request("apply", settings=settings.to_dict())

    def apply_fan(self, fan: FanSettings) -> dict[str, Any]:
        return self.request("apply_fan", fan=fan.to_dict())

    def reset(self) -> dict[str, Any]:
        return self.request("reset")

    def set_autostart(self, value: bool) -> dict[str, Any]:
        return self.request("set_autostart", value=value)

    def refresh(self) -> dict[str, Any]:
        return self.request("refresh")

    def doctor(self) -> dict[str, Any]:
        return self.request("doctor")

    def presets(self) -> dict[str, Settings]:
        response = self.request("presets")
        raw = response.get("presets") or {}
        return {name: Settings.from_mapping(data) for name, data in raw.items()}
