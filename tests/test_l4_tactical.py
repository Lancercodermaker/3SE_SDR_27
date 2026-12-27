"""Tests for L4 tactical state machine, 10 s cooldown, roles, and ZMQ CONFLATE order."""

from __future__ import annotations

import json
from typing import Any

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
from rm27_sdr.paths import configs_dir


def test_radar_context_accepts_both_rm26_1b_and_rm27_8b() -> None:
    rm26 = load_protocol_schema(configs_dir() / "protocol_schemas" / "rm26_v1_3_1.yaml")
    rm27 = load_protocol_schema(configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml")

    p1 = bytes([(2 << 3) | (1 << 5)])  # level=2, key_mutable=1
    ctx1 = RadarContext.from_020e_payload(self_id=9, payload=p1, schema=rm26)
    assert ctx1.own_team == "RED" and ctx1.rx_team == "BLUE"
    assert ctx1.jam_level == 2 and ctx1.key_mutable is True

    p8 = rm27.pack_payload(
        0x020E,
        {
            "radar_info_bits": {"own_encrypt_level": 3, "key_mutable": 0},
            "radar_info_2_bits": {"fortify_active": 1, "fortify_chances_remaining": 1},
            "fortify_center_x_mm": 100,
            "fortify_center_y_mm": 200,
            "fortify_radius_mm": 300,
        },
    )
    ctx8 = RadarContext.from_020e_payload(self_id=109, payload=p8, schema=rm27)
    assert ctx8.own_team == "BLUE" and ctx8.rx_team == "RED"
    assert ctx8.jam_level == 3 and ctx8.fortify_active is True and ctx8.fortify_radius_mm == 300


def test_10s_cooldown_and_role_switching() -> None:
    # Single-board wideband parallel + dynamic L3 narrowing
    fsm = TacticalStateMachine(role=ReceiverRole.BOTH, mode="wideband_parallel", max_jam_break_level=3)
    ctx_l1 = RadarContext.from_020e_payload(9, bytes([1 << 3]))
    plan1 = fsm.update_context(ctx_l1, now=0.0)
    assert plan1.target == "concurrent_info_and_jam" and not plan1.narrow_bandwidth_active

    ev1 = fsm.submit_cracked_key(1, "Ab12Cd", now=1.0)
    assert ev1 is not None and ev1.team == "BLUE" and ev1.level == 1
    # Suppressed during 10s cooldown
    assert fsm.submit_cracked_key(1, "Ab12Cd", now=5.0) is None
    assert fsm.submit_cracked_key(1, "Ab12Cd", now=10.9) is None
    assert fsm.cooldown_suppressed_count == 2
    # Allowed once 10s elapsed
    ev2 = fsm.submit_cracked_key(1, "Ab12Cd", now=11.0)
    assert ev2 is not None

    # Level advance resets cooldown and L3 narrows after L3 key cracked
    ctx_l3 = RadarContext.from_020e_payload(9, bytes([3 << 3]))
    plan3_before = fsm.update_context(ctx_l3, now=12.0)
    assert plan3_before.narrow_bandwidth_active is False
    ev3 = fsm.submit_cracked_key(3, "Xy98Zz", now=12.5)
    assert ev3 is not None
    assert fsm.last_plan.target == "info" and fsm.last_plan.narrow_bandwidth_active is True
    assert fsm.last_plan.recommended_fir_stopband_db >= 80.0

    # Dual-board roles
    fsm_info = TacticalStateMachine(role=ReceiverRole.INFO_ONLY)
    assert fsm_info.update_context(ctx_l1, now=0.0).target == "info"

    fsm_jam = TacticalStateMachine(role=ReceiverRole.JAM_FSM, failover_to_info_after_l2=True)
    assert fsm_jam.update_context(ctx_l1, now=0.0).target == "jam_l1"
    failover_plan = fsm_jam.update_context(ctx_l3, now=1.0)
    assert failover_plan.target == "info" and failover_plan.failover_active is True


def test_zmq_endpoints_and_conflate_before_connect() -> None:
    linux_ep = default_ipc_endpoints(platform_name="linux")
    assert linux_ep.radar_context.startswith("ipc:///run/rm27_sdr/")
    win_ep = default_ipc_endpoints(platform_name="win32")
    assert win_ep.radar_context.startswith("tcp://127.0.0.1:")

    call_log: list[tuple[str, Any]] = []

    class _FakeSocket:
        def bind(self, ep: str) -> None:
            call_log.append(("bind", ep))

        def setsockopt(self, opt: int, val: Any) -> None:
            call_log.append(("setsockopt", (opt, val)))

        def connect(self, ep: str) -> None:
            call_log.append(("connect", ep))

        def send(self, data: bytes) -> None:
            call_log.append(("send", data))

        def recv(self, flags: int = 0) -> bytes:
            return json.dumps({"jam_level": 2}).encode("utf-8")

        def close(self, linger: int = 0) -> None:
            call_log.append(("close", linger))

    class _FakeCtx:
        def socket(self, sock_type: int) -> _FakeSocket:
            call_log.append(("socket", sock_type))
            return _FakeSocket()

    class _FakeZmq:
        PUB = 1
        SUB = 2
        CONFLATE = 54
        SUBSCRIBE = 6
        NOBLOCK = 1

        class Again(Exception):
            pass

        class Context:
            @staticmethod
            def instance() -> _FakeCtx:
                return _FakeCtx()

    sub = ZmqContextSubscriber(linux_ep.radar_context, zmq_module=_FakeZmq)
    sub.open()
    conflate_idx = call_log.index(("setsockopt", (_FakeZmq.CONFLATE, 1)))
    connect_idx = call_log.index(("connect", linux_ep.radar_context))
    assert conflate_idx < connect_idx, "zmq.CONFLATE=1 MUST be set before connect()"
    assert sub.recv_latest() == {"jam_level": 2}
    sub.close()

    call_log.clear()
    pub = ZmqFactPublisher(linux_ep.cracked_key, zmq_module=_FakeZmq)
    pub.open()
    pub.publish({"key": "fcYqTC"})
    assert ("bind", linux_ep.cracked_key) in call_log
    pub.close()

    # Invalid key rejected
    fsm = TacticalStateMachine()
    with pytest.raises(ValueError, match="6-char"):
        fsm.submit_cracked_key(1, "bad!", now=0.0)
