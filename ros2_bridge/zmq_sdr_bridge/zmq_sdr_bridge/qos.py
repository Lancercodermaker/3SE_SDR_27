"""Shared ROS 2 topic names and Reliable + Transient Local QoS profiles."""

from __future__ import annotations

from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy

TOPIC_RADAR_CONTEXT = "/judge/radar_context"
TOPIC_DECODED_INTEL = "/sdr/decoded_intel"
TOPIC_CRACKED_KEY = "/sdr/cracked_key"
TOPIC_HEALTH = "/sdr/health"


def build_transient_local_qos(depth: int = 10) -> QoSProfile:
    """Return Reliable + Transient Local QoS so late subscribers recover latest facts."""
    return QoSProfile(
        reliability=ReliabilityPolicy.RELIABLE,
        durability=DurabilityPolicy.TRANSIENT_LOCAL,
        history=HistoryPolicy.KEEP_LAST,
        depth=max(1, int(depth)),
    )
