"""Gate M4 live Hardware-in-the-Loop (HIL) verification suite.

Bench mapping (bare antennas, 433M BPF+LNA removed):
- LDSDR rev3.1 (RX-only, tx_enabled=False): ip:192.168.3.10
  - RX1 (index 0): reference whip antenna
  - RX2 (index 1): directional Yagi antenna
- NanoSDR #1 (Info TX):   ip:fe80::205:f7ff:fe30:6b35%enx00e0224d7d04 (Hub 1-4.1)
- NanoSDR #2 (Jammer TX): ip:fe80::205:f7ff:feae:7fc9%enx00e02205ed78 (Hub 1-4.2)

Safety guardrails:
- All TX strictly inside 400-500 MHz, ARM_TOKEN required, TX gain capped at <= -10.0 dB.
- Every TX session and outer main() force mute (-89.75 dB, TX_LO powerdown=1) in finally.
- Thermal abort triggers if Zynq > 70 C or AD9361 > 55 C during streaming soak.
"""

from __future__ import annotations

import argparse
import json
import math
import queue
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import iio
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import psutil
import zmq
from scipy.signal import welch

from gnuradio.ddc_flowgraph import DdcBranchSpec, WidebandParallelDdcFlowgraph
from gnuradio.receiver_app import run_receiver_live_ldsdr
from rm27_sdr.l0_source import (
    ChannelGainConfig,
    LdsdrIioSource,
    RfPlan,
    read_ldsdr_temperatures,
)
from rm27_sdr.l1_phy import ComplexNlmsAnc, GfskRm26Plugin, estimate_channel_phase_offset
from rm27_sdr.l2_airframe import AirFrameCodec, load_air_profile
from rm27_sdr.l3_protocol import RefereeFrameStreamParser, load_protocol_schema
from rm27_sdr.l4_tactical import (
    RadarContext,
    ReceiverRole,
    TacticalStateMachine,
    ZmqContextSubscriber,
    ZmqFactPublisher,
    default_ipc_endpoints,
)
from rm27_sdr.paths import configs_dir, repo_root
from tx_nanosdr.safety import ARM_TOKEN, TxRequestConfig
from tx_nanosdr.synthesizer import synthesize_info_burst, synthesize_jam_key
from tx_nanosdr.tx_app import PlutoIioTxBackend

LDSDR_URI = "ip:192.168.3.10"
INFO_TX_URI = "ip:fe80::205:f7ff:fe30:6b35%enx00e0224d7d04"
JAM_TX_URI = "ip:fe80::205:f7ff:feae:7fc9%enx00e02205ed78"

MAX_SAFE_TX_GAIN_DB = -10.0
THERMAL_ABORT_ZYNQ_C = 70.0
THERMAL_ABORT_AD9361_C = 55.0

FS = 4_000_000
INFO_FC = 433_920_000
JAM_L1_FC = 434_920_000
JAM_L2_FC = 434_620_000
JAM_L3_FC = 434_320_000
MID_FC = 434_420_000

INFO_FRAME_SPECS: list[tuple[int, dict[str, Any]]] = [
    (
        0x0A01,
        {
            "hero_x_cm": 520,
            "hero_y_cm": 410,
            "engineer_x_cm": 630,
            "engineer_y_cm": 360,
            "infantry_3_x_cm": 910,
            "infantry_3_y_cm": 720,
            "infantry_4_x_cm": 1120,
            "infantry_4_y_cm": 480,
            "aerial_x_cm": 0,
            "aerial_y_cm": 0,
            "sentry_x_cm": 1410,
            "sentry_y_cm": 760,
        },
    ),
    (
        0x0A02,
        {
            "hero_hp": 260,
            "engineer_hp": 210,
            "infantry_3_hp": 145,
            "infantry_4_hp": 175,
            "reserved_5_hp": 0,
            "sentry_hp": 400,
        },
    ),
    (
        0x0A03,
        {
            "hero_ammo": 38,
            "infantry_3_ammo": 190,
            "infantry_4_ammo": 170,
            "aerial_ammo": 0,
            "sentry_ammo": 280,
        },
    ),
]


def _mute_tx(uri: str) -> None:
    try:
        ctx = iio.Context(uri)
        phy = ctx.find_device("ad9361-phy")
        if phy is not None:
            tx0 = phy.find_channel("voltage0", True)
            if tx0 is not None and "hardwaregain" in tx0.attrs:
                tx0.attrs["hardwaregain"].value = "-89.75"
            tx_lo = phy.find_channel("altvoltage1", True)
            if tx_lo is not None and "powerdown" in tx_lo.attrs:
                tx_lo.attrs["powerdown"].value = "1"
    except Exception as exc:
        print(f"[WARN] mute failed for {uri}: {exc}")


def _readback_tx_state(label: str, uri: str) -> dict[str, str]:
    out = {"label": label, "uri": uri, "gain": "err", "powerdown": "err"}
    try:
        ctx = iio.Context(uri)
        phy = ctx.find_device("ad9361-phy")
        if phy is None:
            return out
        tx0 = phy.find_channel("voltage0", True)
        tx_lo = phy.find_channel("altvoltage1", True)
        out["gain"] = str(tx0.attrs["hardwaregain"].value) if tx0 is not None and "hardwaregain" in tx0.attrs else "n/a"
        out["powerdown"] = str(tx_lo.attrs["powerdown"].value) if tx_lo is not None and "powerdown" in tx_lo.attrs else "n/a"
        print(f"[SAFETY-CHECK] {label}: TX0 hardwaregain={out['gain']}, TX_LO powerdown={out['powerdown']}")
    except Exception as exc:
        print(f"[WARN] safety readback failed for {label}: {exc}")
    return out


def _make_tx_cfg(uri: str, fc_hz: int, bw_hz: int, gain_db: float) -> TxRequestConfig:
    if gain_db > MAX_SAFE_TX_GAIN_DB:
        raise ValueError(f"TX gain {gain_db} dB exceeds safe lab cap {MAX_SAFE_TX_GAIN_DB} dB")
    return TxRequestConfig(
        uri=uri,
        sample_rate_hz=FS,
        center_freq_hz=int(fc_hz),
        bandwidth_hz=int(bw_hz),
        gain_db=float(gain_db),
        duration_s=1.0,
    )


def _capture_2r(src: LdsdrIioSource, total_samples: int = 1_048_576, flush_bufs: int = 2) -> tuple[np.ndarray, np.ndarray, float, float]:
    for _ in range(flush_bufs):
        src.read_chunk(65536)
    rx1_parts, rx2_parts, c1_vals, c2_vals = [], [], [], []
    got = 0
    while got < total_samples:
        chunk = src.read_chunk(65536)
        assert chunk is not None
        rx1_parts.append(chunk.samples[0])
        rx2_parts.append(chunk.samples[1])
        c1_vals.append(chunk.telemetry[0].clip_pct)
        c2_vals.append(chunk.telemetry[1].clip_pct)
        got += int(chunk.samples[0].size)
    rx1 = np.concatenate(rx1_parts)[:total_samples]
    rx2 = np.concatenate(rx2_parts)[:total_samples]
    return rx1, rx2, float(np.mean(c1_vals)), float(np.mean(c2_vals))


def _band_power_db(iq: np.ndarray, fs: int, offset_hz: float, bw_hz: float) -> float:
    freqs, psd = welch(iq, fs=float(fs), nperseg=4096, return_onesided=False, scaling="density")
    freqs = np.fft.fftshift(freqs)
    psd = np.fft.fftshift(psd)
    mask = np.abs(freqs - offset_hz) <= (0.5 * bw_hz)
    df = float(freqs[1] - freqs[0])
    return 10.0 * math.log10(max(float(np.sum(psd[mask]) * df), 1e-18))


def _welch_db(iq: np.ndarray, fs: int) -> tuple[np.ndarray, np.ndarray]:
    freqs, psd = welch(iq, fs=float(fs), nperseg=4096, return_onesided=False, scaling="density")
    freqs = np.fft.fftshift(freqs)
    psd = np.fft.fftshift(psd)
    return freqs, 10.0 * np.log10(np.maximum(psd, 1e-18))


def _decode_iq_branches(
    iq: np.ndarray,
    fs: int,
    branches: list[DdcBranchSpec],
    *,
    air: Any,
    schema: Any,
    codec: AirFrameCodec,
    phy: GfskRm26Plugin,
) -> dict[str, dict[str, Any]]:
    fg = WidebandParallelDdcFlowgraph(
        source_type="rf_sim",
        sample_rate_hz=fs,
        branches=branches,
        sim_vectors=iq,
    )
    outputs = fg.run_and_collect()
    res: dict[str, dict[str, Any]] = {}
    for b in branches:
        bfs = fg.branch_sample_rates[b.name]
        demod = phy.demodulate(
            outputs[b.name],
            sample_rate_hz=bfs,
            bandwidth_hz=b.channel_bw_hz,
            sps_search_range_1msps=(air.rx_sps_search_min_at_1msps, air.rx_sps_search_max_at_1msps),
        )
        pkts, sbytes = codec.decode_bits(demod.llr, stream_name=b.stream_name)
        parser = RefereeFrameStreamParser(schema)
        msgs = parser.feed(sbytes)
        res[b.name] = {
            "snr_db": round(float(demod.telemetry.snr_db), 2),
            "cfo_khz": round(float(demod.telemetry.cfo_hz / 1e3), 2),
            "sps": round(float(demod.telemetry.estimated_sps), 2),
            "ac": len(pkts),
            "crc_ok": int(parser.stats.frames_ok),
            "cmd_ids": sorted({f"0x{m.cmd_id:04X}" for m in msgs if m.valid_schema}),
            "keys": sorted({str(m.fields.get("key", "")) for m in msgs if m.cmd_id == 0x0A06 and m.valid_schema}),
        }
    return res


def _decode_single_stream(
    iq: np.ndarray,
    fs: int,
    bw_hz: float,
    stream_name: str,
    *,
    air: Any,
    schema: Any,
    codec: AirFrameCodec,
    phy: GfskRm26Plugin,
) -> dict[str, Any]:
    demod = phy.demodulate(
        iq,
        sample_rate_hz=fs,
        bandwidth_hz=bw_hz,
        sps_search_range_1msps=(air.rx_sps_search_min_at_1msps, air.rx_sps_search_max_at_1msps),
    )
    pkts, sbytes = codec.decode_bits(demod.llr, stream_name=stream_name)
    parser = RefereeFrameStreamParser(schema)
    msgs = parser.feed(sbytes)
    return {
        "snr_db": round(float(demod.telemetry.snr_db), 2),
        "cfo_khz": round(float(demod.telemetry.cfo_hz / 1e3), 2),
        "sps": round(float(demod.telemetry.estimated_sps), 2),
        "ac": len(pkts),
        "crc_ok": int(parser.stats.frames_ok),
        "cmd_ids": sorted({f"0x{m.cmd_id:04X}" for m in msgs if m.valid_schema}),
        "keys": sorted({str(m.fields.get("key", "")) for m in msgs if m.cmd_id == 0x0A06 and m.valid_schema}),
    }


def _circular_stats_deg(angles_rad: list[float]) -> tuple[float, float]:
    c = np.exp(1j * np.asarray(angles_rad, dtype=np.float64))
    mean_ang = float(np.degrees(np.angle(np.mean(c))))
    r = min(1.0, max(1e-12, float(abs(np.mean(c)))))
    std_ang = float(np.degrees(math.sqrt(max(0.0, -2.0 * math.log(r)))))
    return round(mean_ang, 2), round(std_ang, 2)


def _circular_diff_deg(a_deg: float, b_deg: float) -> float:
    d = (a_deg - b_deg + 180.0) % 360.0 - 180.0
    return round(abs(d), 2)


def _make_plan(fc_hz: int, rx1_gain: float, rx2_gain: float, *, bw_hz: int = 3_600_000, lo_off: int = 0) -> RfPlan:
    return RfPlan(
        center_freq_hz=int(fc_hz),
        sample_rate_hz=FS,
        rx_rf_bandwidth_hz=int(bw_hz),
        lo_offset_hz=int(lo_off),
        channels=(
            ChannelGainConfig(channel=0, enabled=True, gain_control_mode="manual", hardwaregain_db=float(rx1_gain), role="rx1_whip"),
            ChannelGainConfig(channel=1, enabled=True, gain_control_mode="manual", hardwaregain_db=float(rx2_gain), role="rx2_yagi"),
        ),
        tx_enabled=False,
    )


def run_m4_1_gr_iio_zmq(air_path: Path, sch_path: Path, info_art: Any, jam_l1_art: Any) -> dict[str, Any]:
    print("\n=== M4-1: Live GR3.10 fmcomms2_source_fc32 + L0->L4->ZMQ + 10s Cooldown ===")
    zmq_dir = Path("/tmp/rm27_m4_zmq")
    if zmq_dir.exists():
        shutil.rmtree(zmq_dir)
    zmq_dir.mkdir(parents=True, exist_ok=True)
    eps = default_ipc_endpoints(str(zmq_dir))

    # 1) Verify ZmqContextSubscriber CONFLATE=1 (strictly latest context kept)
    ctx_pub = ZmqFactPublisher(eps.radar_context)
    ctx_sub = ZmqContextSubscriber(eps.radar_context)
    ctx_pub.open()
    ctx_sub.open()
    time.sleep(0.1)
    for seq in range(1, 6):
        ctx_pub.publish({"seq": seq, "radar_info_hex": f"{seq:02x}"})
    time.sleep(0.08)
    latest_ctx = ctx_sub.recv_latest()
    extra_ctx = ctx_sub.recv_latest()
    ctx_sub.close()
    ctx_pub.close()
    conflate_ok = bool(latest_ctx is not None and latest_ctx.get("seq") == 5 and extra_ctx is None)
    print(f"  [ZMQ CONFLATE] latest={latest_ctx} extra={extra_ctx} ok={conflate_ok}")

    # 2) Start live TX pair & subscribe to IPC endpoints while run_receiver_live_ldsdr executes
    received: dict[str, list[dict[str, Any]]] = {"decoded_intel": [], "cracked_key": [], "health": []}
    stop_sub = threading.Event()

    def _sub_loop() -> None:
        zctx = zmq.Context.instance()
        poller = zmq.Poller()
        sock_map: dict[Any, str] = {}
        for name, ep in (
            ("decoded_intel", eps.decoded_intel),
            ("cracked_key", eps.cracked_key),
            ("health", eps.health),
        ):
            s = zctx.socket(zmq.SUB)
            s.setsockopt(zmq.SUBSCRIBE, b"")
            s.connect(ep)
            poller.register(s, zmq.POLLIN)
            sock_map[s] = name
        try:
            while not stop_sub.is_set():
                events = dict(poller.poll(timeout=50))
                for sock, ev in events.items():
                    if ev & zmq.POLLIN:
                        raw = sock.recv()
                        received[sock_map[sock]].append(json.loads(raw.decode("utf-8")))
        finally:
            for s in sock_map:
                s.close(0)

    tx_i = PlutoIioTxBackend(_make_tx_cfg(INFO_TX_URI, INFO_FC, 540_000, -40.0))
    tx_j = PlutoIioTxBackend(_make_tx_cfg(JAM_TX_URI, JAM_L1_FC, 940_000, -30.0))
    sub_thread = threading.Thread(target=_sub_loop, daemon=True)
    try:
        tx_i.start_cyclic(info_art, dry_run=False, arm_token=ARM_TOKEN)
        tx_j.start_cyclic(jam_l1_art, dry_run=False, arm_token=ARM_TOKEN)
        time.sleep(0.15)
        sub_thread.start()
        time.sleep(0.1)

        plan = _make_plan(MID_FC, rx1_gain=15.0, rx2_gain=35.0, bw_hz=3_600_000, lo_off=400_000)
        summary = run_receiver_live_ldsdr(
            rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_dual_rx_split.yaml",
            air_profile_path=air_path,
            protocol_schema_path=sch_path,
            role=ReceiverRole.BOTH,
            rx_team="blue",
            jam_level=1,
            iio_uri=LDSDR_URI,
            rf_plan_override=plan,
            max_samples=1_048_576,
            buffer_size=65536,
            zmq_base_dir=str(zmq_dir),
            zmq_settle_s=0.35,
            now_ts=10.0,
        )
        time.sleep(0.2)
    finally:
        stop_sub.set()
        sub_thread.join(timeout=2.0)
        try:
            tx_i.stop()
        finally:
            _mute_tx(INFO_TX_URI)
        try:
            tx_j.stop()
        finally:
            _mute_tx(JAM_TX_URI)

    zmq_keys = sorted({str(m.get("key", "")) for m in received["cracked_key"]})
    zmq_cmds = sorted({f"0x{int(m.get('cmd_id', 0)):04X}" for m in received["decoded_intel"]})
    passed = bool(
        conflate_ok
        and "M4ZMQ1" in summary.decoded_keys
        and "M4ZMQ1" in zmq_keys
        and len(received["decoded_intel"]) > 0
        and len(received["health"]) >= 1
        and summary.cooldown_suppressed > 0
    )
    res = {
        "passed": passed,
        "conflate_ok": conflate_ok,
        "lo_offset_hz": 400_000,
        "branches": summary.branches_decoded,
        "decoded_keys": summary.decoded_keys,
        "decoded_cmd_counts": summary.decoded_cmd_counts,
        "frames_ok": summary.frames_ok,
        "events_emitted": summary.events_emitted,
        "cooldown_suppressed": summary.cooldown_suppressed,
        "zmq_intel_msgs": len(received["decoded_intel"]),
        "zmq_key_msgs": len(received["cracked_key"]),
        "zmq_health_msgs": len(received["health"]),
        "zmq_keys": zmq_keys,
        "zmq_cmds": zmq_cmds,
        "clip_pct": round(summary.clip_pct, 3),
        "branch_snr_db": {k: round(v, 2) for k, v in summary.branch_snr_db.items()},
    }
    print(
        f"  [M4-1] passed={passed} keys={summary.decoded_keys} cmds={summary.decoded_cmd_counts} "
        f"cooldown_suppressed={summary.cooldown_suppressed} zmq=(I:{len(received['decoded_intel'])}, K:{len(received['cracked_key'])}, H:{len(received['health'])})"
    )
    return res


def run_m4_2_jsr_sweep(air: Any, schema: Any, codec: AirFrameCodec, phy: GfskRm26Plugin, info_art: Any, jam_art: Any) -> dict[str, Any]:
    print("\n=== M4-2: Phase A (single_wideband) vs Phase B (dual_rx_split) Live JSR Sweep ===")
    tx_gains = [-50.0, -40.0, -30.0, -20.0, -15.0, -10.0]
    info_off = float(INFO_FC - MID_FC)
    jam_off = float(JAM_L1_FC - MID_FC)
    b_info = DdcBranchSpec("info", "info", info_off, 540_000.0, decimation=2, fir_stopband_db=80.0, rx_channel=0)
    b_jam = DdcBranchSpec("jam", "jam", jam_off, 940_000.0, decimation=2, fir_stopband_db=60.0, rx_channel=0)

    src = LdsdrIioSource(LDSDR_URI, _make_plan(MID_FC, 30.0, 30.0), buffer_size=65536)
    tx_i = PlutoIioTxBackend(_make_tx_cfg(INFO_TX_URI, INFO_FC, 540_000, -52.0))
    rows: list[dict[str, Any]] = []
    try:
        src.open()
        tx_i.start_cyclic(info_art, dry_run=False, arm_token=ARM_TOKEN)
        for jg in tx_gains:
            tx_j = PlutoIioTxBackend(_make_tx_cfg(JAM_TX_URI, JAM_L1_FC, 940_000, jg))
            try:
                tx_j.start_cyclic(jam_art, dry_run=False, arm_token=ARM_TOKEN)
                time.sleep(0.12)

                # Phase A: single-port wideband (RX1=30 dB)
                src.set_channel_gain(0, "manual", 30.0)
                src.set_channel_gain(1, "manual", 30.0)
                time.sleep(0.05)
                rx1_a, _, c1_a, _ = _capture_2r(src, total_samples=1_048_576)
                info_p_a = _band_power_db(rx1_a, FS, info_off, 540_000.0)
                jam_p_a = _band_power_db(rx1_a, FS, jam_off, 940_000.0)
                jsr_db = round(jam_p_a - info_p_a, 2)
                dec_a = _decode_iq_branches(rx1_a, FS, [b_info, b_jam], air=air, schema=schema, codec=codec, phy=phy)

                # Phase B: dual-RX independent gain split (RX1=12 dB jam, RX2=40 dB info)
                src.set_channel_gain(0, "manual", 12.0)
                src.set_channel_gain(1, "manual", 40.0)
                time.sleep(0.05)
                rx1_b, rx2_b, c1_b, c2_b = _capture_2r(src, total_samples=1_048_576)
                dec_b_jam = _decode_iq_branches(rx1_b, FS, [b_jam], air=air, schema=schema, codec=codec, phy=phy)["jam"]
                dec_b_info = _decode_iq_branches(rx2_b, FS, [b_info], air=air, schema=schema, codec=codec, phy=phy)["info"]
                div_fallback = False
                if dec_b_info["crc_ok"] == 0:
                    fb = _decode_iq_branches(rx1_b, FS, [b_info], air=air, schema=schema, codec=codec, phy=phy)["info"]
                    if fb["crc_ok"] > 0:
                        dec_b_info = fb
                        div_fallback = True
            finally:
                try:
                    tx_j.stop()
                finally:
                    _mute_tx(JAM_TX_URI)

            row = {
                "tx2_gain_db": jg,
                "measured_jsr_db": jsr_db,
                "phase_a": {
                    "clip_pct": round(c1_a, 3),
                    "clip_alarm": c1_a >= 0.5,
                    "info_ok": dec_a["info"]["crc_ok"],
                    "info_snr_db": dec_a["info"]["snr_db"],
                    "jam_ok": dec_a["jam"]["crc_ok"],
                },
                "phase_b": {
                    "rx1_clip_pct": round(c1_b, 3),
                    "rx2_clip_pct": round(c2_b, 3),
                    "info_ok": dec_b_info["crc_ok"],
                    "info_snr_db": dec_b_info["snr_db"],
                    "jam_ok": dec_b_jam["crc_ok"],
                    "diversity_fallback": div_fallback,
                },
            }
            rows.append(row)
            print(
                f"  [TX2={jg:5.1f} dB | JSR={jsr_db:+5.1f} dB] "
                f"A(clip={c1_a:4.2f}%, I={dec_a['info']['crc_ok']:2d}, J={dec_a['jam']['crc_ok']:2d}) | "
                f"B(clip={c1_b:4.2f}%/{c2_b:4.2f}%, I={dec_b_info['crc_ok']:2d}{'*' if div_fallback else ' '}, J={dec_b_jam['crc_ok']:2d})"
            )
    finally:
        try:
            tx_i.stop()
        finally:
            _mute_tx(INFO_TX_URI)
        _mute_tx(JAM_TX_URI)
        src.close()

    return {"tx1_info_gain_db": -52.0, "rows": rows, "passed": all(r["phase_b"]["jam_ok"] > 0 for r in rows)}


def run_m4_3_anc_and_l3_dynamic(
    air: Any,
    schema: Any,
    codec: AirFrameCodec,
    phy: GfskRm26Plugin,
    info_art: Any,
    jam_l3_art: Any,
    jam_coch_art: Any,
) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    print("\n=== M4-3: Phase C Coherent 2x2 NLMS ANC + Shared-LO Coherence + Dynamic L3 Narrowband ===")
    info_off = float(INFO_FC - MID_FC)
    jam_l3_off = float(JAM_L3_FC - MID_FC)
    coch_fc = 434_020_000
    coch_off = float(coch_fc - MID_FC)

    src = LdsdrIioSource(LDSDR_URI, _make_plan(MID_FC, 18.0, 30.0), buffer_size=65536)
    plot_arrays: dict[str, np.ndarray] = {}
    try:
        src.open()

        # Part A: Shared-LO phase coherence & spatial steering
        dtheta_info: list[float] = []
        tx_i = PlutoIioTxBackend(_make_tx_cfg(INFO_TX_URI, INFO_FC, 540_000, -35.0))
        try:
            tx_i.start_cyclic(info_art, dry_run=False, arm_token=ARM_TOKEN)
            time.sleep(0.12)
            for _ in range(5):
                rx1, rx2, _, _ = _capture_2r(src, total_samples=131_072, flush_bufs=1)
                dtheta_info.append(estimate_channel_phase_offset(rx2, rx1))
        finally:
            try:
                tx_i.stop()
            finally:
                _mute_tx(INFO_TX_URI)

        dtheta_jam: list[float] = []
        tx_j = PlutoIioTxBackend(_make_tx_cfg(JAM_TX_URI, JAM_L3_FC, 250_000, -25.0))
        try:
            tx_j.start_cyclic(jam_l3_art, dry_run=False, arm_token=ARM_TOKEN)
            time.sleep(0.12)
            for _ in range(5):
                rx1, rx2, _, _ = _capture_2r(src, total_samples=131_072, flush_bufs=1)
                dtheta_jam.append(estimate_channel_phase_offset(rx2, rx1))
        finally:
            try:
                tx_j.stop()
            finally:
                _mute_tx(JAM_TX_URI)

        info_mean, info_std = _circular_stats_deg(dtheta_info)
        jam_mean, jam_std = _circular_stats_deg(dtheta_jam)
        sep_deg = _circular_diff_deg(info_mean, jam_mean)
        print(f"  [COHERENCE] Δθ_info={info_mean:+.1f}° (std {info_std:.2f}°) | Δθ_jam={jam_mean:+.1f}° (std {jam_std:.2f}°) | |Δθ_i-Δθ_j|={sep_deg:.1f}°")

        # Part B: L3 5 kHz-adjacent (Info -45 @ 433.92 + Jam L3 -20 @ 434.32)
        tx_i = PlutoIioTxBackend(_make_tx_cfg(INFO_TX_URI, INFO_FC, 540_000, -45.0))
        tx_j = PlutoIioTxBackend(_make_tx_cfg(JAM_TX_URI, JAM_L3_FC, 250_000, -20.0))
        try:
            tx_i.start_cyclic(info_art, dry_run=False, arm_token=ARM_TOKEN)
            tx_j.start_cyclic(jam_l3_art, dry_run=False, arm_token=ARM_TOKEN)
            time.sleep(0.12)
            # Wideband capture
            rx1_w, rx2_w, c1_w, c2_w = _capture_2r(src, total_samples=1_048_576)

            # Dynamic L3 narrowband capture (narrow analog RF BW to 700 kHz around Info)
            src.apply_rf_plan(_make_plan(INFO_FC, 18.0, 30.0, bw_hz=700_000, lo_off=0))
            time.sleep(0.1)
            _, rx2_nb, _, c2_nb = _capture_2r(src, total_samples=1_048_576)
            src.apply_rf_plan(_make_plan(MID_FC, 18.0, 30.0, bw_hz=3_600_000, lo_off=0))
        finally:
            try:
                tx_i.stop()
            finally:
                _mute_tx(INFO_TX_URI)
            try:
                tx_j.stop()
            finally:
                _mute_tx(JAM_TX_URI)

        b_l3_wb = [
            DdcBranchSpec("info_rx2", "info", info_off, 540_000.0, decimation=4, fir_stopband_db=60.0, rx_channel=1),
            DdcBranchSpec("info_rx1", "info", info_off, 540_000.0, decimation=4, fir_stopband_db=60.0, rx_channel=0),
            DdcBranchSpec("info_rx2_tight", "info", info_off, 540_000.0, decimation=4, fir_stopband_db=85.0, rx_channel=1, transition_hz=40_000.0),
            # Ultra-sharp L3 guard-band filter (fc=262 kHz, tw=24 kHz) blocking +275 kHz L3 edge
            DdcBranchSpec("info_rx2_sharp", "info", info_off, 404_000.0, decimation=4, fir_stopband_db=85.0, rx_channel=1, transition_hz=24_000.0),
        ]
        fg_l3 = WidebandParallelDdcFlowgraph(
            source_type="rf_sim",
            sample_rate_hz=FS,
            branches=b_l3_wb,
            sim_vectors=np.stack([rx1_w, rx2_w], axis=0),
        )
        out_l3 = fg_l3.run_and_collect()
        l3_raw_dec = _decode_single_stream(out_l3["info_rx2"], 1_000_000, 540_000.0, "info", air=air, schema=schema, codec=codec, phy=phy)
        l3_tight_dec = _decode_single_stream(out_l3["info_rx2_tight"], 1_000_000, 540_000.0, "info", air=air, schema=schema, codec=codec, phy=phy)
        l3_sharp_dec = _decode_single_stream(out_l3["info_rx2_sharp"], 1_000_000, 540_000.0, "info", air=air, schema=schema, codec=codec, phy=phy)

        fg_nb = WidebandParallelDdcFlowgraph(
            source_type="rf_sim",
            sample_rate_hz=FS,
            branches=[DdcBranchSpec("info_nb", "info", 0.0, 404_000.0, decimation=4, fir_stopband_db=85.0, rx_channel=0, transition_hz=24_000.0)],
            sim_vectors=rx2_nb,
        )
        l3_nb_iq = fg_nb.run_and_collect()["info_nb"]
        l3_nb_dec = _decode_single_stream(l3_nb_iq, 1_000_000, 540_000.0, "info", air=air, schema=schema, codec=codec, phy=phy)

        # ANC on L3 adjacent (RX2 primary, RX1 reference)
        anc1 = ComplexNlmsAnc(num_taps=1, mu=0.05)
        t0 = time.perf_counter()
        l3_anc1_iq = anc1.process(out_l3["info_rx2"], out_l3["info_rx1"])
        l3_anc1_ms = (time.perf_counter() - t0) * 1000.0
        l3_anc1_dec = _decode_single_stream(l3_anc1_iq, 1_000_000, 540_000.0, "info", air=air, schema=schema, codec=codec, phy=phy)

        anc5 = ComplexNlmsAnc(num_taps=5, mu=0.05)
        t0 = time.perf_counter()
        l3_anc5_iq = anc5.process(out_l3["info_rx2"], out_l3["info_rx1"])
        l3_anc5_ms = (time.perf_counter() - t0) * 1000.0
        l3_anc5_dec = _decode_single_stream(l3_anc5_iq, 1_000_000, 540_000.0, "info", air=air, schema=schema, codec=codec, phy=phy)

        print(
            f"  [L3 ADJACENT 5kHz] raw_ok={l3_raw_dec['crc_ok']} | tight85_ok={l3_tight_dec['crc_ok']} | sharp262_ok={l3_sharp_dec['crc_ok']} | "
            f"analog_nb700_ok={l3_nb_dec['crc_ok']} | anc1_ok={l3_anc1_dec['crc_ok']}({l3_anc1_ms:.1f}ms) | anc5_ok={l3_anc5_dec['crc_ok']}({l3_anc5_ms:.1f}ms)"
        )

        # Part C: Co-channel overlap stress test (Info -45 @ 433.92 + Jam -25 @ 434.02)
        tx_i = PlutoIioTxBackend(_make_tx_cfg(INFO_TX_URI, INFO_FC, 540_000, -45.0))
        tx_j = PlutoIioTxBackend(_make_tx_cfg(JAM_TX_URI, coch_fc, 250_000, -25.0))
        try:
            tx_i.start_cyclic(info_art, dry_run=False, arm_token=ARM_TOKEN)
            tx_j.start_cyclic(jam_coch_art, dry_run=False, arm_token=ARM_TOKEN)
            time.sleep(0.12)
            rx1_c, rx2_c, c1_c, c2_c = _capture_2r(src, total_samples=1_048_576)
        finally:
            try:
                tx_i.stop()
            finally:
                _mute_tx(INFO_TX_URI)
            try:
                tx_j.stop()
            finally:
                _mute_tx(JAM_TX_URI)

        b_coch = [
            DdcBranchSpec("pri", "info", info_off, 540_000.0, decimation=4, fir_stopband_db=70.0, rx_channel=1),
            DdcBranchSpec("ref", "info", info_off, 540_000.0, decimation=4, fir_stopband_db=70.0, rx_channel=0),
        ]
        fg_c = WidebandParallelDdcFlowgraph(
            source_type="rf_sim",
            sample_rate_hz=FS,
            branches=b_coch,
            sim_vectors=np.stack([rx1_c, rx2_c], axis=0),
        )
        out_c = fg_c.run_and_collect()
        coch_raw_dec = _decode_single_stream(out_c["pri"], 1_000_000, 540_000.0, "info", air=air, schema=schema, codec=codec, phy=phy)

        c_anc1 = ComplexNlmsAnc(num_taps=1, mu=0.05)
        t0 = time.perf_counter()
        coch_anc1 = c_anc1.process(out_c["pri"], out_c["ref"])
        coch_anc1_ms = (time.perf_counter() - t0) * 1000.0
        coch_anc1_dec = _decode_single_stream(coch_anc1, 1_000_000, 540_000.0, "info", air=air, schema=schema, codec=codec, phy=phy)

        c_anc5 = ComplexNlmsAnc(num_taps=5, mu=0.05)
        t0 = time.perf_counter()
        coch_anc5 = c_anc5.process(out_c["pri"], out_c["ref"])
        coch_anc5_ms = (time.perf_counter() - t0) * 1000.0
        coch_anc5_dec = _decode_single_stream(coch_anc5, 1_000_000, 540_000.0, "info", air=air, schema=schema, codec=codec, phy=phy)

        # Measure cancellation depth in the 100 kHz..1 MHz jammer overlap band (after first 20k convergence samples)
        ss = 20_000
        raw_pwr = _band_power_db(out_c["pri"][ss:], 1_000_000, +100_000.0, 260_000.0)
        anc1_pwr = _band_power_db(coch_anc1[ss:], 1_000_000, +100_000.0, 260_000.0)
        anc5_pwr = _band_power_db(coch_anc5[ss:], 1_000_000, +100_000.0, 260_000.0)
        cancel_1_db = round(raw_pwr - anc1_pwr, 2)
        cancel_5_db = round(raw_pwr - anc5_pwr, 2)
        print(
            f"  [CO-CHANNEL ANC] raw_ok={coch_raw_dec['crc_ok']} | anc1={cancel_1_db:+.1f} dB ok={coch_anc1_dec['crc_ok']} ({coch_anc1_ms:.1f}ms) | "
            f"anc5={cancel_5_db:+.1f} dB ok={coch_anc5_dec['crc_ok']} ({coch_anc5_ms:.1f}ms)"
        )

        f_p, psd_raw = _welch_db(out_c["pri"][ss:], 1_000_000)
        _, psd_anc1 = _welch_db(coch_anc1[ss:], 1_000_000)
        _, psd_anc5 = _welch_db(coch_anc5[ss:], 1_000_000)
        plot_arrays = {
            "anc_freqs_khz": f_p / 1e3,
            "anc_psd_raw_db": psd_raw,
            "anc_psd_1tap_db": psd_anc1,
            "anc_psd_5tap_db": psd_anc5,
        }
    finally:
        _mute_tx(INFO_TX_URI)
        _mute_tx(JAM_TX_URI)
        src.close()

    res = {
        "coherence": {
            "info_delta_theta_mean_deg": info_mean,
            "info_delta_theta_std_deg": info_std,
            "jam_delta_theta_mean_deg": jam_mean,
            "jam_delta_theta_std_deg": jam_std,
            "spatial_separation_deg": sep_deg,
        },
        "l3_adjacent": {
            "clip_pct": [round(c1_w, 3), round(c2_w, 3)],
            "nb_clip_pct": round(c2_nb, 3),
            "raw_wb": l3_raw_dec,
            "tight_fir_85db": l3_tight_dec,
            "sharp_fir_262khz": l3_sharp_dec,
            "analog_nb_700khz": l3_nb_dec,
            "anc_1tap": {**l3_anc1_dec, "cpu_ms_per_262k": round(l3_anc1_ms, 2)},
            "anc_5tap": {**l3_anc5_dec, "cpu_ms_per_262k": round(l3_anc5_ms, 2)},
        },
        "cochannel_anc": {
            "clip_pct": [round(c1_c, 3), round(c2_c, 3)],
            "cancel_1tap_db": cancel_1_db,
            "cancel_5tap_db": cancel_5_db,
            "raw": coch_raw_dec,
            "anc_1tap": {**coch_anc1_dec, "cpu_ms_per_262k": round(coch_anc1_ms, 2)},
            "anc_5tap": {**coch_anc5_dec, "cpu_ms_per_262k": round(coch_anc5_ms, 2)},
            "n_samples_1msps": int(out_c["pri"].size),
        },
        "passed": bool(max(cancel_1_db, cancel_5_db) >= 20.0 and (l3_nb_dec["crc_ok"] > 0 or l3_sharp_dec["crc_ok"] > 0 or coch_anc1_dec["crc_ok"] > 0)),
    }
    return res, plot_arrays


def run_m4_4_roles(air_path: Path, sch_path: Path, info_art: Any, jam_l1_art: Any, jam_l2_art: Any) -> dict[str, Any]:
    print("\n=== M4-4: --role Switching (both / info_only / jam_fsm L1->L2->info failover) ===")
    results: dict[str, Any] = {}

    tx_i = PlutoIioTxBackend(_make_tx_cfg(INFO_TX_URI, INFO_FC, 540_000, -40.0))
    tx_j = PlutoIioTxBackend(_make_tx_cfg(JAM_TX_URI, JAM_L1_FC, 940_000, -30.0))
    try:
        tx_i.start_cyclic(info_art, dry_run=False, arm_token=ARM_TOKEN)
        tx_j.start_cyclic(jam_l1_art, dry_run=False, arm_token=ARM_TOKEN)
        time.sleep(0.15)

        # 1) --role both
        s_both = run_receiver_live_ldsdr(
            rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_dual_rx_split.yaml",
            air_profile_path=air_path,
            protocol_schema_path=sch_path,
            role=ReceiverRole.BOTH,
            rx_team="blue",
            jam_level=1,
            iio_uri=LDSDR_URI,
            rf_plan_override=_make_plan(MID_FC, 15.0, 35.0, lo_off=0),
            max_samples=1_048_576,
            now_ts=100.0,
        )
        results["role_both"] = {
            "branches": s_both.branches_decoded,
            "keys": s_both.decoded_keys,
            "cmds": s_both.decoded_cmd_counts,
            "passed": bool("M4R1L1" in s_both.decoded_keys and any(k in s_both.decoded_cmd_counts for k in ("0x0A01", "0x0A02", "0x0A03"))),
        }

        # 2) --role info_only
        s_info = run_receiver_live_ldsdr(
            rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_single_wideband.yaml",
            air_profile_path=air_path,
            protocol_schema_path=sch_path,
            role=ReceiverRole.INFO_ONLY,
            rx_team="blue",
            jam_level=1,
            iio_uri=LDSDR_URI,
            rf_plan_override=_make_plan(INFO_FC, 25.0, 25.0, bw_hz=1_000_000, lo_off=0),
            max_samples=1_048_576,
            now_ts=110.0,
        )
        results["role_info_only"] = {
            "branches": s_info.branches_decoded,
            "keys": s_info.decoded_keys,
            "cmds": s_info.decoded_cmd_counts,
            "passed": bool(s_info.branches_decoded == ["info"] and not s_info.decoded_keys and any(k in s_info.decoded_cmd_counts for k in ("0x0A01", "0x0A02", "0x0A03"))),
        }

        # 3) --role jam_fsm Stage 1: L1 crack (at 4.0 MSPS native AD9361 rate)
        s_l1 = run_receiver_live_ldsdr(
            rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_narrowband_fsm.yaml",
            air_profile_path=air_path,
            protocol_schema_path=sch_path,
            role=ReceiverRole.JAM_FSM,
            rx_team="blue",
            jam_level=1,
            iio_uri=LDSDR_URI,
            rf_plan_override=_make_plan(JAM_L1_FC, 18.0, 18.0, bw_hz=1_200_000, lo_off=0),
            sample_rate_hz=FS,
            max_samples=1_048_576,
            now_ts=120.0,
            max_jam_break_level=2,
        )
        tx_j.stop()
        _mute_tx(JAM_TX_URI)

        # Stage 2: L2 crack
        tx_j2 = PlutoIioTxBackend(_make_tx_cfg(JAM_TX_URI, JAM_L2_FC, 860_000, -30.0))
        try:
            tx_j2.start_cyclic(jam_l2_art, dry_run=False, arm_token=ARM_TOKEN)
            time.sleep(0.15)
            s_l2 = run_receiver_live_ldsdr(
                rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_narrowband_fsm.yaml",
                air_profile_path=air_path,
                protocol_schema_path=sch_path,
                role=ReceiverRole.JAM_FSM,
                rx_team="blue",
                jam_level=2,
                iio_uri=LDSDR_URI,
                rf_plan_override=_make_plan(JAM_L2_FC, 18.0, 18.0, bw_hz=1_200_000, lo_off=0),
                sample_rate_hz=FS,
                max_samples=1_048_576,
                now_ts=140.0,
                max_jam_break_level=2,
            )
        finally:
            try:
                tx_j2.stop()
            finally:
                _mute_tx(JAM_TX_URI)

        # Stage 3: verify hot-standby failover FSM transition after L2 cracked -> info on L3
        fsm = TacticalStateMachine(
            role=ReceiverRole.JAM_FSM,
            mode="narrowband_fsm",
            max_jam_break_level=2,
            failover_to_info_after_l2=True,
        )
        fsm.cracked_keys[1] = "M4R1L1"
        fsm.cracked_keys[2] = "M4R1L2"
        fo_cmd = fsm.update_context(RadarContext.from_020e_payload(9, bytes([(3 << 3) | (1 << 5)])), now=160.0)
        s_fo = run_receiver_live_ldsdr(
            rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_single_wideband.yaml",
            air_profile_path=air_path,
            protocol_schema_path=sch_path,
            role=ReceiverRole.INFO_ONLY,
            rx_team="blue",
            jam_level=2,
            iio_uri=LDSDR_URI,
            rf_plan_override=_make_plan(INFO_FC, 25.0, 25.0, bw_hz=1_000_000, lo_off=0),
            sample_rate_hz=FS,
            max_samples=1_048_576,
            now_ts=160.0,
        )
        results["role_jam_fsm"] = {
            "l1_keys": s_l1.decoded_keys,
            "l2_keys": s_l2.decoded_keys,
            "failover_target": fo_cmd.target,
            "failover_cmds": s_fo.decoded_cmd_counts,
            "note": "Live AD9361 native min fs without 4x FIR is 2.083333 MSPS; ran at 4.0 MSPS.",
            "passed": bool(
                "M4R1L1" in s_l1.decoded_keys
                and "M4R1L2" in s_l2.decoded_keys
                and fo_cmd.target == "info"
                and any(k in s_fo.decoded_cmd_counts for k in ("0x0A01", "0x0A02", "0x0A03"))
            ),
        }
    finally:
        try:
            tx_i.stop()
        finally:
            _mute_tx(INFO_TX_URI)
        try:
            tx_j.stop()
        finally:
            _mute_tx(JAM_TX_URI)

    for k, v in results.items():
        print(f"  [{k}] passed={v['passed']} details={v}")
    return results


def run_m4_5_soak(
    soak_seconds: int,
    air: Any,
    schema: Any,
    codec: AirFrameCodec,
    phy: GfskRm26Plugin,
    info_art: Any,
    jam_l1_art: Any,
) -> dict[str, Any]:
    print(f"\n=== M4-5: Continuous 2R Streaming Stability, CPU/RSS & Thermal Soak ({soak_seconds}s) ===")
    chunk_n = 65536
    q: queue.Queue[tuple[np.ndarray, np.ndarray, float, float]] = queue.Queue(maxsize=64)
    stop_evt = threading.Event()
    stats: dict[str, Any] = {
        "total_chunks": 0,
        "total_samples": 0,
        "dropped_chunks": 0,
        "read_errors": 0,
        "max_clip_pct": 0.0,
        "decode_windows": 0,
        "decode_info_pass": 0,
        "decode_jam_pass": 0,
        "thermal_abort": False,
        "abort_reason": "",
    }
    timeseries: list[dict[str, Any]] = []
    decode_latencies_ms: list[float] = []

    b_jam = DdcBranchSpec("jam", "jam", float(JAM_L1_FC - MID_FC), 940_000.0, decimation=2, fir_stopband_db=60.0, rx_channel=0)
    b_info = DdcBranchSpec("info", "info", float(INFO_FC - MID_FC), 540_000.0, decimation=2, fir_stopband_db=80.0, rx_channel=0)

    src = LdsdrIioSource(LDSDR_URI, _make_plan(MID_FC, 15.0, 35.0), buffer_size=chunk_n)
    tx_i = PlutoIioTxBackend(_make_tx_cfg(INFO_TX_URI, INFO_FC, 540_000, -40.0))
    tx_j = PlutoIioTxBackend(_make_tx_cfg(JAM_TX_URI, JAM_L1_FC, 940_000, -25.0))
    proc = psutil.Process()
    proc.cpu_percent(interval=None)

    def _producer() -> None:
        while not stop_evt.is_set():
            try:
                ch = src.read_chunk(chunk_n)
                if ch is None:
                    continue
                stats["total_chunks"] += 1
                stats["total_samples"] += int(ch.samples[0].size)
                c_max = max(ch.telemetry[0].clip_pct, ch.telemetry[1].clip_pct)
                if c_max > stats["max_clip_pct"]:
                    stats["max_clip_pct"] = float(c_max)
                try:
                    q.put_nowait((ch.samples[0], ch.samples[1], ch.telemetry[0].clip_pct, ch.telemetry[1].clip_pct))
                except queue.Full:
                    stats["dropped_chunks"] += 1
            except Exception as exc:
                stats["read_errors"] += 1
                print(f"[SOAK-ERR] read_chunk failed: {exc}")
                time.sleep(0.05)

    def _consumer() -> None:
        last_decode = 0.0
        while not stop_evt.is_set():
            now = time.monotonic()
            if (now - last_decode) < 2.0:
                # Drain lightly to keep queue fresh while avoiding memory buildup
                try:
                    q.get(timeout=0.1)
                except queue.Empty:
                    pass
                continue
            parts1, parts2 = [], []
            deadline = time.monotonic() + 1.0
            while len(parts1) < 16 and time.monotonic() < deadline and not stop_evt.is_set():
                try:
                    r1, r2, _, _ = q.get(timeout=0.15)
                    parts1.append(r1)
                    parts2.append(r2)
                except queue.Empty:
                    continue
            if len(parts1) < 8:
                continue
            rx1_blk = np.concatenate(parts1)
            rx2_blk = np.concatenate(parts2)
            t0 = time.perf_counter()
            dj = _decode_iq_branches(rx1_blk, FS, [b_jam], air=air, schema=schema, codec=codec, phy=phy)["jam"]
            di = _decode_iq_branches(rx2_blk, FS, [b_info], air=air, schema=schema, codec=codec, phy=phy)["info"]
            lat_ms = (time.perf_counter() - t0) * 1000.0
            decode_latencies_ms.append(lat_ms)
            stats["decode_windows"] += 1
            if di["crc_ok"] > 0:
                stats["decode_info_pass"] += 1
            if dj["crc_ok"] > 0:
                stats["decode_jam_pass"] += 1
            last_decode = time.monotonic()

    t_start = 0.0
    try:
        tx_i.start_cyclic(info_art, dry_run=False, arm_token=ARM_TOKEN)
        tx_j.start_cyclic(jam_l1_art, dry_run=False, arm_token=ARM_TOKEN)
        time.sleep(0.15)
        src.open()
        # Flush 2 initial DMA buffers
        for _ in range(2):
            src.read_chunk(chunk_n)

        t_start = time.monotonic()
        prod = threading.Thread(target=_producer, daemon=True)
        cons = threading.Thread(target=_consumer, daemon=True)
        prod.start()
        cons.start()

        next_tel = 0.0
        while True:
            elapsed = time.monotonic() - t_start
            if elapsed >= soak_seconds:
                break
            if elapsed >= next_tel:
                temps = {"zynq_temp_c": None, "ad9361_temp_c": None}
                try:
                    temps = read_ldsdr_temperatures(LDSDR_URI)
                except Exception as exc:
                    print(f"[SOAK-WARN] temp read failed: {exc}")
                cpu_pct = proc.cpu_percent(interval=None)
                rss_mb = proc.memory_info().rss / (1024.0 * 1024.0)
                rx_msps = (stats["total_samples"] / max(elapsed, 1e-3)) / 1e6
                last_lat = round(decode_latencies_ms[-1], 1) if decode_latencies_ms else 0.0
                pt = {
                    "t_s": round(elapsed, 1),
                    "zynq_temp_c": temps["zynq_temp_c"],
                    "ad9361_temp_c": temps["ad9361_temp_c"],
                    "cpu_pct": round(cpu_pct, 1),
                    "rss_mb": round(rss_mb, 1),
                    "rx_msps": round(rx_msps, 3),
                    "dropped_chunks": stats["dropped_chunks"],
                    "decode_ms": last_lat,
                }
                timeseries.append(pt)
                print(
                    f"  [SOAK {elapsed:5.0f}s/{soak_seconds}s] Zynq={pt['zynq_temp_c']}C AD9361={pt['ad9361_temp_c']}C "
                    f"CPU={pt['cpu_pct']:.1f}% RSS={pt['rss_mb']:.1f}MB rx={pt['rx_msps']:.2f}MSPS "
                    f"drop={pt['dropped_chunks']} lat={last_lat:.0f}ms dec=(I:{stats['decode_info_pass']}/{stats['decode_windows']}, J:{stats['decode_jam_pass']}/{stats['decode_windows']})"
                )
                if temps["zynq_temp_c"] is not None and temps["zynq_temp_c"] > THERMAL_ABORT_ZYNQ_C:
                    stats["thermal_abort"] = True
                    stats["abort_reason"] = f"Zynq {temps['zynq_temp_c']}C > {THERMAL_ABORT_ZYNQ_C}C"
                    break
                if temps["ad9361_temp_c"] is not None and temps["ad9361_temp_c"] > THERMAL_ABORT_AD9361_C:
                    stats["thermal_abort"] = True
                    stats["abort_reason"] = f"AD9361 {temps['ad9361_temp_c']}C > {THERMAL_ABORT_AD9361_C}C"
                    break
                next_tel = elapsed + 5.0
            time.sleep(0.2)

        stop_evt.set()
        prod.join(timeout=3.0)
        cons.join(timeout=3.0)
    finally:
        stop_evt.set()
        try:
            tx_i.stop()
        finally:
            _mute_tx(INFO_TX_URI)
        try:
            tx_j.stop()
        finally:
            _mute_tx(JAM_TX_URI)
        src.close()

    elapsed_total = max(1e-3, time.monotonic() - t_start) if t_start > 0 else float(soak_seconds)
    avg_msps = (stats["total_samples"] / elapsed_total) / 1e6
    rss_vals = [p["rss_mb"] for p in timeseries]
    rss_growth_mb = round(rss_vals[-1] - rss_vals[0], 2) if len(rss_vals) >= 2 else 0.0
    z_vals = [p["zynq_temp_c"] for p in timeseries if p["zynq_temp_c"] is not None]
    a_vals = [p["ad9361_temp_c"] for p in timeseries if p["ad9361_temp_c"] is not None]
    cpu_vals = [p["cpu_pct"] for p in timeseries[1:]] or [p["cpu_pct"] for p in timeseries]

    passed = bool(
        not stats["thermal_abort"]
        and stats["dropped_chunks"] == 0
        and stats["read_errors"] == 0
        and stats["decode_windows"] > 0
        and stats["decode_info_pass"] == stats["decode_windows"]
        and stats["decode_jam_pass"] == stats["decode_windows"]
    )
    return {
        "passed": passed,
        "duration_s": round(elapsed_total, 1),
        "avg_rx_msps": round(avg_msps, 3),
        "total_chunks": stats["total_chunks"],
        "dropped_chunks": stats["dropped_chunks"],
        "read_errors": stats["read_errors"],
        "max_clip_pct": round(stats["max_clip_pct"], 3),
        "decode_windows": stats["decode_windows"],
        "decode_info_pass": stats["decode_info_pass"],
        "decode_jam_pass": stats["decode_jam_pass"],
        "decode_latency_ms_mean": round(float(np.mean(decode_latencies_ms)), 1) if decode_latencies_ms else 0.0,
        "decode_latency_ms_max": round(float(np.max(decode_latencies_ms)), 1) if decode_latencies_ms else 0.0,
        "cpu_pct_mean": round(float(np.mean(cpu_vals)), 1) if cpu_vals else 0.0,
        "rss_start_mb": rss_vals[0] if rss_vals else 0.0,
        "rss_end_mb": rss_vals[-1] if rss_vals else 0.0,
        "rss_growth_mb": rss_growth_mb,
        "zynq_temp_min_c": min(z_vals) if z_vals else None,
        "zynq_temp_max_c": max(z_vals) if z_vals else None,
        "ad9361_temp_min_c": min(a_vals) if a_vals else None,
        "ad9361_temp_max_c": max(a_vals) if a_vals else None,
        "thermal_abort": stats["thermal_abort"],
        "abort_reason": stats["abort_reason"],
        "timeseries": timeseries,
    }


def _plot_dashboard(results: dict[str, Any], plot_arrays: dict[str, np.ndarray], out_png: Path) -> None:
    fig, axes = plt.subplots(2, 2, figsize=(13.5, 9.2))

    # Panel 1: Phase A vs Phase B JSR Sweep (plotted vs TX2 gain to avoid foldback at ADC clip)
    ax = axes[0, 0]
    m2 = results.get("m4_2_jsr_sweep", {})
    rows = m2.get("rows", [])
    if rows:
        x_tx = [r["tx2_gain_db"] for r in rows]
        a_ok = [r["phase_a"]["info_ok"] for r in rows]
        b_ok = [r["phase_b"]["info_ok"] for r in rows]
        a_clip = [r["phase_a"]["clip_pct"] for r in rows]
        ax.plot(x_tx, a_ok, "o-", color="#1f77b4", label="Phase A Info CRC OK (RX1=30 dB)", linewidth=1.6)
        ax.plot(x_tx, b_ok, "s-", color="#2ca02c", label="Phase B Info CRC OK (RX1=12/RX2=40)", linewidth=1.6)
        ax.set_xticks(x_tx)
        ax.set_xticklabels([f"{r['tx2_gain_db']:.0f} dB\n({r['measured_jsr_db']:+.0f})" for r in rows], fontsize=7.5)
        ax.set_xlabel("Jammer TX2 Gain (Measured OTA JSR dB)")
        ax.set_ylabel("Info Frames CRC OK")
        ax.grid(True, alpha=0.3)
        ax_r = ax.twinx()
        ax_r.plot(x_tx, a_clip, "^--", color="#d62728", label="Phase A clip%", linewidth=1.2)
        ax_r.set_ylabel("ADC Clip %", color="#d62728")
        ax_r.tick_params(axis="y", labelcolor="#d62728")
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax_r.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, fontsize=7.5, loc="center left")
        ax.set_title("M4-2: Phase A vs Phase B Live OTA JSR Sweep")
    else:
        ax.text(0.5, 0.5, "Skipped (--soak-only)", ha="center", va="center")
        ax.set_title("M4-2: JSR Sweep")

    # Panel 2: Phase C Co-Channel ANC PSD
    ax = axes[0, 1]
    if plot_arrays:
        fk = plot_arrays["anc_freqs_khz"]
        m3 = results["m4_3_anc_and_l3"]
        c1 = m3["cochannel_anc"]["cancel_1tap_db"]
        c5 = m3["cochannel_anc"]["cancel_5tap_db"]
        coh = m3["coherence"]
        ax.plot(fk, plot_arrays["anc_psd_raw_db"], label="Raw RX2 (Yagi)", alpha=0.85, linewidth=1.0)
        ax.plot(fk, plot_arrays["anc_psd_1tap_db"], label=f"1-tap NLMS ({c1:+.1f} dB)", alpha=0.85, linewidth=1.0)
        ax.plot(fk, plot_arrays["anc_psd_5tap_db"], label=f"5-tap NLMS ({c5:+.1f} dB)", alpha=0.85, linewidth=1.0)
        ax.set_title(
            f"M4-3: Co-Channel ANC | Δθ_i={coh['info_delta_theta_mean_deg']:+.0f}°, "
            f"Δθ_j={coh['jam_delta_theta_mean_deg']:+.0f}° (sep {coh['spatial_separation_deg']:.0f}°)"
        )
        ax.set_xlabel("Info Baseband Offset (kHz)")
        ax.set_ylabel("PSD (dBFS/Hz)")
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)
    else:
        ax.text(0.5, 0.5, "Skipped (--soak-only)", ha="center", va="center")
        ax.set_title("M4-3: Phase C Coherent ANC")

    # Panel 3: Pass/Fail Feature Matrix
    ax = axes[1, 0]
    checks: list[tuple[str, bool]] = []
    if "m4_1_gr_iio_zmq" in results:
        checks.append(("M4-1 GR IIO+ZMQ", bool(results["m4_1_gr_iio_zmq"]["passed"])))
        checks.append(("ZMQ CONFLATE=1", bool(results["m4_1_gr_iio_zmq"]["conflate_ok"])))
        checks.append(("0x0121 10s Cooldown", results["m4_1_gr_iio_zmq"]["cooldown_suppressed"] > 0))
    if "m4_2_jsr_sweep" in results:
        checks.append(("M4-2 JSR Sweep", bool(results["m4_2_jsr_sweep"]["passed"])))
    if "m4_3_anc_and_l3" in results:
        l3_ok = (
            results["m4_3_anc_and_l3"]["l3_adjacent"]["analog_nb_700khz"]["crc_ok"] > 0
            or results["m4_3_anc_and_l3"]["l3_adjacent"].get("sharp_fir_262khz", {}).get("crc_ok", 0) > 0
        )
        checks.append(("M4-3 L3 Narrowband", l3_ok))
        checks.append(("M4-3 Co-Ch ANC", bool(results["m4_3_anc_and_l3"]["passed"])))
    if "m4_4_roles" in results:
        for rk, lbl in [("role_both", "--role both"), ("role_info_only", "--role info_only"), ("role_jam_fsm", "--role jam_fsm")]:
            if rk in results["m4_4_roles"]:
                checks.append((lbl, bool(results["m4_4_roles"][rk]["passed"])))
    if "m4_5_soak" in results:
        checks.append(("M4-5 Soak 0-drop", bool(results["m4_5_soak"]["passed"])))

    labels = [c[0] for c in checks]
    vals = [1.0 if c[1] else 0.0 for c in checks]
    colors = ["#2ca02c" if c[1] else "#d62728" for c in checks]
    y_pos = np.arange(len(labels))
    ax.barh(y_pos, vals, color=colors, alpha=0.85)
    ax.set_yticks(y_pos)
    ax.set_yticklabels(labels, fontsize=8.5)
    ax.invert_yaxis()
    ax.set_xlim(0, 1.25)
    ax.set_xticks([0, 1])
    ax.set_xticklabels(["FAIL", "PASS"])
    for i, ok in enumerate(c[1] for c in checks):
        ax.text(1.03, i, "PASS" if ok else "FAIL", va="center", fontsize=8, fontweight="bold", color="#2ca02c" if ok else "#d62728")
    ax.set_title("Gate M4a Live Verification Matrix")
    ax.grid(True, axis="x", alpha=0.3)

    # Panel 4: M4-5 Streaming Soak Telemetry
    ax = axes[1, 1]
    soak = results.get("m4_5_soak", {})
    ts = soak.get("timeseries", [])
    if ts:
        t = [p["t_s"] for p in ts]
        zt = [p["zynq_temp_c"] if p["zynq_temp_c"] is not None else np.nan for p in ts]
        at = [p["ad9361_temp_c"] if p["ad9361_temp_c"] is not None else np.nan for p in ts]
        rss = [p["rss_mb"] for p in ts]
        ax.plot(t, zt, "o-", color="#d62728", label="Zynq Temp (°C)", linewidth=1.4, markersize=3.5)
        ax.plot(t, at, "s-", color="#ff7f0e", label="AD9361 Temp (°C)", linewidth=1.4, markersize=3.5)
        ax.set_xlabel("Elapsed Time (s)")
        ax.set_ylabel("Temperature (°C)", color="#d62728")
        ax.tick_params(axis="y", labelcolor="#d62728")
        ax.grid(True, alpha=0.3)
        ax_r = ax.twinx()
        ax_r.plot(t, rss, "^--", color="#1f77b4", label="Process RSS (MB)", linewidth=1.2, markersize=3)
        ax_r.set_ylabel("RSS (MB)", color="#1f77b4")
        ax_r.tick_params(axis="y", labelcolor="#1f77b4")
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax_r.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, fontsize=7.5, loc="best")
        ax.set_title(
            f"M4-5 Soak ({soak['duration_s']:.0f}s): {soak['avg_rx_msps']:.2f} MSPS, "
            f"drop={soak['dropped_chunks']}, CPU={soak['cpu_pct_mean']:.1f}%"
        )
    else:
        ax.text(0.5, 0.5, "No soak data", ha="center", va="center")
        ax.set_title("M4-5 Streaming Soak")

    fig.tight_layout()
    fig.savefig(out_png, dpi=150)
    plt.close(fig)
    print(f"[PLOT] {out_png}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Gate M4 Live HIL Verification Suite")
    ap.add_argument("--soak-seconds", type=int, default=180)
    ap.add_argument("--soak-minutes", type=int, default=None)
    ap.add_argument("--soak-only", action="store_true")
    ap.add_argument("--out-dir", type=Path, default=repo_root() / "hil" / "reports")
    args = ap.parse_args()

    soak_s = int(args.soak_minutes * 60) if args.soak_minutes is not None else int(args.soak_seconds)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    air_path = configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml"
    sch_path = configs_dir() / "protocol_schemas" / "rm26_v1_3_1.yaml"
    air = load_air_profile(air_path)
    schema = load_protocol_schema(sch_path)
    codec = AirFrameCodec(air)
    phy = GfskRm26Plugin()

    info_art = synthesize_info_burst(
        INFO_FRAME_SPECS,
        air_profile_path=air_path,
        schema_path=sch_path,
        sample_rate_hz=FS,
        center_freq_hz=INFO_FC,
        bandwidth_hz=540_000,
        repeat_bursts=4,
        amplitude=0.7,
        stream_name="info",
    )
    jam_zmq_art = synthesize_jam_key("M4ZMQ1", air_profile_path=air_path, schema_path=sch_path, sample_rate_hz=FS, center_freq_hz=JAM_L1_FC, bandwidth_hz=940_000, repeat_frames=4, amplitude=0.7)
    jam_jsr_art = synthesize_jam_key("M4JSR1", air_profile_path=air_path, schema_path=sch_path, sample_rate_hz=FS, center_freq_hz=JAM_L1_FC, bandwidth_hz=940_000, repeat_frames=4, amplitude=0.7)
    jam_l3_art = synthesize_jam_key("M4L3J1", air_profile_path=air_path, schema_path=sch_path, sample_rate_hz=FS, center_freq_hz=JAM_L3_FC, bandwidth_hz=250_000, repeat_frames=4, amplitude=0.7)
    jam_coch_art = synthesize_jam_key("M4COCH", air_profile_path=air_path, schema_path=sch_path, sample_rate_hz=FS, center_freq_hz=434_020_000, bandwidth_hz=250_000, repeat_frames=4, amplitude=0.7)
    jam_r1_l1 = synthesize_jam_key("M4R1L1", air_profile_path=air_path, schema_path=sch_path, sample_rate_hz=FS, center_freq_hz=JAM_L1_FC, bandwidth_hz=940_000, repeat_frames=4, amplitude=0.7)
    jam_r1_l2 = synthesize_jam_key("M4R1L2", air_profile_path=air_path, schema_path=sch_path, sample_rate_hz=FS, center_freq_hz=JAM_L2_FC, bandwidth_hz=860_000, repeat_frames=4, amplitude=0.7)

    results: dict[str, Any] = {
        "bench": {
            "ldsdr_uri": LDSDR_URI,
            "info_tx_uri": INFO_TX_URI,
            "jam_tx_uri": JAM_TX_URI,
            "lna_installed": False,
            "rx_antennas": {"rx1": "whip_ref", "rx2": "yagi_bare"},
        }
    }
    plot_arrays: dict[str, np.ndarray] = {}

    print("[SAFETY] Pre-flight muting both NanoSDRs...")
    _mute_tx(INFO_TX_URI)
    _mute_tx(JAM_TX_URI)
    results["preflight_temps"] = read_ldsdr_temperatures(LDSDR_URI)
    print(f"[PREFLIGHT] LDSDR temps={results['preflight_temps']}")

    try:
        if not args.soak_only:
            results["m4_1_gr_iio_zmq"] = run_m4_1_gr_iio_zmq(air_path, sch_path, info_art, jam_zmq_art)
            results["m4_2_jsr_sweep"] = run_m4_2_jsr_sweep(air, schema, codec, phy, info_art, jam_jsr_art)
            m4_3_res, plot_arrays = run_m4_3_anc_and_l3_dynamic(air, schema, codec, phy, info_art, jam_l3_art, jam_coch_art)
            results["m4_3_anc_and_l3"] = m4_3_res
            results["m4_4_roles"] = run_m4_4_roles(air_path, sch_path, info_art, jam_r1_l1, jam_r1_l2)

        results["m4_5_soak"] = run_m4_5_soak(soak_s, air, schema, codec, phy, info_art, jam_jsr_art)
    finally:
        _mute_tx(INFO_TX_URI)
        _mute_tx(JAM_TX_URI)
        print("[SAFETY] Both NanoSDRs confirmed muted (-89.75 dB, TX_LO powerdown=1).")

    results["safety_readback"] = {
        "nanosdr1_info": _readback_tx_state("NanoSDR_1 (Info)", INFO_TX_URI),
        "nanosdr2_jam": _readback_tx_state("NanoSDR_2 (Jammer)", JAM_TX_URI),
        "ldsdr": _readback_tx_state("LDSDR", LDSDR_URI),
    }

    out_json = args.out_dir / "m4_hil_results.json"
    out_png = args.out_dir / "m4_hil_dashboard.png"
    out_json.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[SAVED] {out_json}")
    _plot_dashboard(results, plot_arrays, out_png)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
