"""Ultra-thin ROS 2 <-> ZeroMQ bridge node (facts only, ZERO referee serial I/O)."""

from __future__ import annotations

from pathlib import Path

import rclpy
import zmq
from rclpy.node import Node
from std_msgs.msg import String

from zmq_sdr_bridge.qos import (
    TOPIC_CRACKED_KEY,
    TOPIC_DECODED_INTEL,
    TOPIC_HEALTH,
    TOPIC_RADAR_CONTEXT,
    build_transient_local_qos,
)


def _ipc_uri(base_dir: str, name: str) -> str:
    return f"ipc://{base_dir.rstrip('/')}/{name}.sock"


class ZmqSdrBridgeNode(Node):
    """Bridges /judge/radar_context -> ZMQ and ZMQ facts -> /sdr/* ROS 2 topics.

    Responsibility red line:
    - Never opens any referee UART/device port.
    - Never constructs or transmits referee command frames.
    """

    def __init__(
        self,
        *,
        node_name: str = "zmq_sdr_bridge",
        parameter_overrides: list | None = None,
    ) -> None:
        super().__init__(node_name, parameter_overrides=parameter_overrides or [])
        self.declare_parameter("zmq_base_dir", "/run/rm27_sdr")
        self.declare_parameter("poll_period_sec", 0.005)
        self.declare_parameter("qos_depth", 10)

        base_dir = str(self.get_parameter("zmq_base_dir").value)
        poll_period = float(self.get_parameter("poll_period_sec").value)
        qos_depth = int(self.get_parameter("qos_depth").value)
        Path(base_dir).mkdir(parents=True, exist_ok=True)

        qos = build_transient_local_qos(depth=qos_depth)

        self._pub_intel = self.create_publisher(String, TOPIC_DECODED_INTEL, qos)
        self._pub_key = self.create_publisher(String, TOPIC_CRACKED_KEY, qos)
        self._pub_health = self.create_publisher(String, TOPIC_HEALTH, qos)
        self._sub_ctx = self.create_subscription(
            String, TOPIC_RADAR_CONTEXT, self._on_radar_context, qos
        )

        self._zctx = zmq.Context.instance()
        self._zpub_ctx = self._zctx.socket(zmq.PUB)
        self._zpub_ctx.bind(_ipc_uri(base_dir, "radar_context"))

        # Queued SUBs for intel & cracked_key so burst frames are never conflated away
        self._zsub_intel = self._zctx.socket(zmq.SUB)
        self._zsub_intel.setsockopt(zmq.SUBSCRIBE, b"")
        self._zsub_intel.connect(_ipc_uri(base_dir, "decoded_intel"))

        self._zsub_key = self._zctx.socket(zmq.SUB)
        self._zsub_key.setsockopt(zmq.SUBSCRIBE, b"")
        self._zsub_key.connect(_ipc_uri(base_dir, "cracked_key"))

        # Latest-only SUB for health: CONFLATE=1 MUST be set strictly BEFORE connect()
        self._zsub_health = self._zctx.socket(zmq.SUB)
        self._zsub_health.setsockopt(zmq.CONFLATE, 1)
        self._zsub_health.setsockopt(zmq.SUBSCRIBE, b"")
        self._zsub_health.connect(_ipc_uri(base_dir, "health"))

        self._timer = self.create_timer(poll_period, self._poll_zmq)
        self._get_logger_info_once(base_dir)

    def _get_logger_info_once(self, base_dir: str) -> None:
        self.get_logger().info(
            f"ZmqSdrBridgeNode active (zmq_base_dir={base_dir}, QoS=RELIABLE+TRANSIENT_LOCAL)"
        )

    def _on_radar_context(self, msg: String) -> None:
        self._zpub_ctx.send(msg.data.encode("utf-8"))

    def _drain_socket(self, sock: zmq.Socket, pub) -> None:
        while True:
            try:
                raw = sock.recv(flags=zmq.NOBLOCK)
            except zmq.Again:
                break
            out = String()
            out.data = raw.decode("utf-8")
            pub.publish(out)

    def _poll_zmq(self) -> None:
        self._drain_socket(self._zsub_intel, self._pub_intel)
        self._drain_socket(self._zsub_key, self._pub_key)
        self._drain_socket(self._zsub_health, self._pub_health)

    def shutdown_bridge(self) -> None:
        for sock in (self._zpub_ctx, self._zsub_intel, self._zsub_key, self._zsub_health):
            sock.close(0)


def main(args: list[str] | None = None) -> None:
    rclpy.init(args=args)
    node = ZmqSdrBridgeNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.shutdown_bridge()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
