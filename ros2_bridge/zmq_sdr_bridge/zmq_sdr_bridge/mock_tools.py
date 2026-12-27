"""Mock ROS 2 nodes for RadarContext publishing and Transient Local verification."""

from __future__ import annotations

import json

import rclpy
from rclpy.node import Node
from std_msgs.msg import String

from zmq_sdr_bridge.qos import (
    TOPIC_CRACKED_KEY,
    TOPIC_DECODED_INTEL,
    TOPIC_HEALTH,
    TOPIC_RADAR_CONTEXT,
    build_transient_local_qos,
)


class MockRadarContextPublisher(Node):
    """Publishes mock RM26/RM27 /judge/radar_context snapshots with Transient Local QoS."""

    def __init__(self, node_name: str = "mock_radar_context_pub") -> None:
        super().__init__(node_name)
        self._pub = self.create_publisher(
            String, TOPIC_RADAR_CONTEXT, build_transient_local_qos(depth=10)
        )

    def publish_context(
        self,
        *,
        self_id: int = 9,
        jam_level: int = 1,
        key_mutable: bool = True,
        radar_info_raw_hex: str | None = None,
    ) -> None:
        if radar_info_raw_hex is None:
            b0 = ((jam_level & 0x03) << 3) | ((1 if key_mutable else 0) << 5)
            # Default 8-byte RM27 0x020E payload
            radar_info_raw_hex = bytes([b0, 0x02, 0xB0, 0x04, 0x48, 0x0D, 0xF4, 0x01]).hex()
        msg = String()
        msg.data = json.dumps(
            {
                "self_id": int(self_id),
                "jam_level": int(jam_level),
                "key_mutable": bool(key_mutable),
                "radar_info_raw_hex": radar_info_raw_hex,
            },
            separators=(",", ":"),
        )
        self._pub.publish(msg)


class LateJoiningFactSubscriber(Node):
    """Subscribes to all /sdr/* fact topics using Reliable + Transient Local QoS."""

    def __init__(self, node_name: str = "late_joining_fact_sub") -> None:
        super().__init__(node_name)
        qos = build_transient_local_qos(depth=10)
        self.intel: list[dict] = []
        self.keys: list[dict] = []
        self.health: list[dict] = []
        self.create_subscription(String, TOPIC_DECODED_INTEL, lambda m: self.intel.append(json.loads(m.data)), qos)
        self.create_subscription(String, TOPIC_CRACKED_KEY, lambda m: self.keys.append(json.loads(m.data)), qos)
        self.create_subscription(String, TOPIC_HEALTH, lambda m: self.health.append(json.loads(m.data)), qos)


def main_mock_context_pub(args: list[str] | None = None) -> None:
    rclpy.init(args=args)
    node = MockRadarContextPublisher()
    try:
        node.publish_context(self_id=9, jam_level=1, key_mutable=True)
        rclpy.spin_once(node, timeout_sec=0.5)
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
