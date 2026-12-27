"""Gate M2 tests: real ZeroMQ IPC loopback + ROS 2 CycloneDDS Transient Local recovery."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from rm27_sdr.l3_protocol import load_protocol_schema
from rm27_sdr.l4_tactical import (
    RadarContext,
    ReceiverRole,
    TacticalStateMachine,
    ZmqContextSubscriber,
    ZmqFactPublisher,
    default_ipc_endpoints,
)
from rm27_sdr.paths import configs_dir, repo_root


def test_real_zmq_ipc_conflate_and_10s_cooldown(tmp_path: Path) -> None:
    zmq = pytest.importorskip("zmq")
    eps = default_ipc_endpoints(str(tmp_path))

    # Bind publisher, open subscriber (CONFLATE=1 strictly before connect())
    ctx_pub = ZmqFactPublisher(eps.radar_context, zmq_module=zmq)
    ctx_sub = ZmqContextSubscriber(eps.radar_context, zmq_module=zmq)
    key_pub = ZmqFactPublisher(eps.cracked_key, zmq_module=zmq)

    ctx_pub.open()
    ctx_sub.open()
    key_pub.open()
    time.sleep(0.15)  # allow IPC handshake

    rm27 = load_protocol_schema(configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml")
    try:
        # Publish 3 rapid contexts; CONFLATE=1 must return the latest (level 3)
        for lvl in (1, 2, 3):
            p8 = rm27.pack_payload(
                0x020E,
                {
                    "radar_info_bits": {"own_encrypt_level": lvl, "key_mutable": 1},
                    "radar_info_2_bits": {"fortify_active": 1, "fortify_chances_remaining": lvl},
                    "fortify_center_x_mm": 100 * lvl,
                    "fortify_center_y_mm": 200 * lvl,
                    "fortify_radius_mm": 500,
                },
            )
            ctx_pub.publish({"self_id": 9, "radar_info_raw_hex": p8.hex()})

        deadline = time.monotonic() + 2.0
        latest = None
        while time.monotonic() < deadline and latest is None:
            time.sleep(0.02)
            latest = ctx_sub.recv_latest()
        assert latest is not None
        parsed = RadarContext.from_020e_payload(
            int(latest["self_id"]),
            bytes.fromhex(latest["radar_info_raw_hex"]),
            schema=rm27,
        )
        assert parsed.jam_level == 3 and parsed.fortify_center_x_mm == 300

        fsm = TacticalStateMachine(role=ReceiverRole.BOTH)
        fsm.update_context(parsed, now=1.0)
        assert fsm.submit_cracked_key(3, "Key3Ok", now=1.5) is not None
        assert fsm.submit_cracked_key(3, "Key3Ok", now=5.0) is None
        assert fsm.cooldown_suppressed_count == 1
        assert fsm.submit_cracked_key(3, "Key3Ok", now=11.6) is not None
    finally:
        ctx_pub.close()
        ctx_sub.close()
        key_pub.close()


def test_real_ros2_cyclonedds_bridge_and_transient_local_recovery(tmp_path: Path) -> None:
    if not Path("/opt/ros/jazzy/setup.bash").is_file():
        pytest.skip("ROS 2 runtime not installed")

    root = repo_root()
    zmq_dir = str(tmp_path / "ipc")
    Path(zmq_dir).mkdir(parents=True, exist_ok=True)

    script = f"""
import json, time
import zmq
import rclpy
from rclpy.parameter import Parameter
from std_msgs.msg import String
from zmq_sdr_bridge.bridge_node import ZmqSdrBridgeNode
from zmq_sdr_bridge.mock_tools import LateJoiningFactSubscriber, MockRadarContextPublisher

rclpy.init()
bridge = ZmqSdrBridgeNode(
    node_name="zmq_sdr_bridge_test",
    parameter_overrides=[
        Parameter("zmq_base_dir", Parameter.Type.STRING, "{zmq_dir}"),
        Parameter("poll_period_sec", Parameter.Type.DOUBLE, 0.005),
    ],
)
zctx = zmq.Context.instance()
sub_ctx = zctx.socket(zmq.SUB)
sub_ctx.setsockopt(zmq.CONFLATE, 1)
sub_ctx.setsockopt(zmq.SUBSCRIBE, b"")
sub_ctx.connect("ipc://{zmq_dir}/radar_context.sock")

pub_intel = zctx.socket(zmq.PUB); pub_intel.bind("ipc://{zmq_dir}/decoded_intel.sock")
pub_key = zctx.socket(zmq.PUB); pub_key.bind("ipc://{zmq_dir}/cracked_key.sock")
pub_health = zctx.socket(zmq.PUB); pub_health.bind("ipc://{zmq_dir}/health.sock")

mock_ctx = MockRadarContextPublisher()
time.sleep(0.35)

# 1) ROS2 -> Bridge -> ZMQ radar_context (republish until ZMQ slow-joiner receives)
got_ctx = None
t0 = time.monotonic()
next_pub = 0.0
while time.monotonic() - t0 < 3.0 and got_ctx is None:
    if time.monotonic() >= next_pub:
        mock_ctx.publish_context(self_id=9, jam_level=2, key_mutable=True)
        next_pub = time.monotonic() + 0.1
    rclpy.spin_once(mock_ctx, timeout_sec=0.02)
    rclpy.spin_once(bridge, timeout_sec=0.02)
    try:
        got_ctx = json.loads(sub_ctx.recv(flags=zmq.NOBLOCK).decode("utf-8"))
    except zmq.Again:
        pass
assert got_ctx is not None and got_ctx["jam_level"] == 2, f"Missing radar_context: {{got_ctx}}"

# 2) SDR ZMQ -> Bridge -> ROS2 (publish BEFORE late subscriber exists!)
pub_intel.send(json.dumps({{"cmd_id": 2561, "name": "enemy_positions"}}).encode("utf-8"))
pub_key.send(json.dumps({{"key": "fcYqTC", "level": 2}}).encode("utf-8"))
pub_health.send(json.dumps({{"clip_pct": 0.0, "snr_db": 14.3}}).encode("utf-8"))
for _ in range(30):
    rclpy.spin_once(bridge, timeout_sec=0.02)

# 3) Late-joining ROS2 subscriber MUST recover all 3 cached messages via Transient Local QoS
late_sub = LateJoiningFactSubscriber()
t1 = time.monotonic()
while time.monotonic() - t1 < 3.0 and not (late_sub.intel and late_sub.keys and late_sub.health):
    rclpy.spin_once(bridge, timeout_sec=0.02)
    rclpy.spin_once(late_sub, timeout_sec=0.02)

assert late_sub.intel and late_sub.intel[-1]["cmd_id"] == 2561, late_sub.intel
assert late_sub.keys and late_sub.keys[-1]["key"] == "fcYqTC", late_sub.keys
assert late_sub.health and abs(late_sub.health[-1]["snr_db"] - 14.3) < 1e-6, late_sub.health

for s in (sub_ctx, pub_intel, pub_key, pub_health):
    s.close(0)
bridge.shutdown_bridge()
late_sub.destroy_node()
mock_ctx.destroy_node()
bridge.destroy_node()
rclpy.shutdown()
print("LOOPBACK_TRANSIENT_LOCAL_OK")
"""

    cmd = [
        "bash",
        "-lc",
        f"source /opt/ros/jazzy/setup.bash && python3 - <<'PY'\n{script}\nPY",
    ]
    env = dict(os.environ)
    env["RMW_IMPLEMENTATION"] = "rmw_cyclonedds_cpp"
    env["ROS_LOCALHOST_ONLY"] = "1"
    env["ROS_DOMAIN_ID"] = "47"
    env["PYTHONPATH"] = f"{root}/src:{root}:{root}/ros2_bridge/zmq_sdr_bridge"

    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "LOOPBACK_TRANSIENT_LOCAL_OK" in proc.stdout
