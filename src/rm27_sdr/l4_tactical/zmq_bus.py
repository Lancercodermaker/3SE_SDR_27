"""ZeroMQ IPC/TCP bus for isolating SDR core from ROS 2 Humble bridge.

Mandatory invariant from AGENTS.md:
- Context subscribers MUST call `setsockopt(zmq.CONFLATE, 1)` BEFORE `connect()`.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ZmqEndpoints:
    radar_context: str
    decoded_intel: str
    cracked_key: str
    health: str


def default_ipc_endpoints(
    base_dir: str = "/run/rm27_sdr",
    *,
    platform_name: str | None = None,
) -> ZmqEndpoints:
    """Return IPC endpoints on Linux and loopback TCP endpoints on Windows."""
    plat = (platform_name if platform_name is not None else sys.platform).lower()
    if plat.startswith("win"):
        return ZmqEndpoints(
            radar_context="tcp://127.0.0.1:5560",
            decoded_intel="tcp://127.0.0.1:5561",
            cracked_key="tcp://127.0.0.1:5562",
            health="tcp://127.0.0.1:5563",
        )
    prefix = f"ipc://{base_dir.rstrip('/')}"
    return ZmqEndpoints(
        radar_context=f"{prefix}/radar_context.sock",
        decoded_intel=f"{prefix}/decoded_intel.sock",
        cracked_key=f"{prefix}/cracked_key.sock",
        health=f"{prefix}/health.sock",
    )


def _import_zmq(zmq_module: Any | None) -> Any:
    if zmq_module is not None:
        return zmq_module
    try:
        import zmq  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "pyzmq is not installed. Install python3-zmq or use the ubuntu:22.04 SDR container."
        ) from exc
    return zmq


class ZmqFactPublisher:
    """Publishes decoded SDR facts (intel, key, health) as JSON over ZeroMQ PUB."""

    def __init__(self, endpoint: str, *, zmq_module: Any | None = None) -> None:
        self.endpoint = endpoint
        self._zmq_mod = zmq_module
        self._ctx: Any = None
        self._sock: Any = None

    def open(self) -> None:
        z = _import_zmq(self._zmq_mod)
        self._ctx = z.Context.instance()
        self._sock = self._ctx.socket(z.PUB)
        self._sock.bind(self.endpoint)

    def publish(self, payload: dict[str, Any]) -> None:
        if self._sock is None:
            raise RuntimeError("ZmqFactPublisher must be opened before publish().")
        self._sock.send(json.dumps(payload, separators=(",", ":")).encode("utf-8"))

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close(0)
            self._sock = None


class ZmqContextSubscriber:
    """Subscribes to latest RadarContext with CONFLATE=1 set strictly BEFORE connect()."""

    def __init__(self, endpoint: str, *, zmq_module: Any | None = None) -> None:
        self.endpoint = endpoint
        self._zmq_mod = zmq_module
        self._ctx: Any = None
        self._sock: Any = None

    def open(self) -> None:
        z = _import_zmq(self._zmq_mod)
        self._ctx = z.Context.instance()
        self._sock = self._ctx.socket(z.SUB)
        # Mandatory order: CONFLATE=1 MUST be set before connect()
        self._sock.setsockopt(z.CONFLATE, 1)
        self._sock.setsockopt(z.SUBSCRIBE, b"")
        self._sock.connect(self.endpoint)

    def recv_latest(self) -> dict[str, Any] | None:
        if self._sock is None:
            raise RuntimeError("ZmqContextSubscriber must be opened before recv_latest().")
        z = _import_zmq(self._zmq_mod)
        try:
            raw = self._sock.recv(flags=z.NOBLOCK)
        except z.Again:
            return None
        return json.loads(raw.decode("utf-8"))

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close(0)
            self._sock = None
