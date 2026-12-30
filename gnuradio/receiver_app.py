"""Clean-room GNU Radio 3.10+ receiver application wiring L0->L1->L2->L3->L4.

ZERO ROS 2 imports, ZERO serial port references, ZERO hardcoded Windows drive letters.
All rule parameters (frequencies, Access Codes, bit order, protocol schemas) come
exclusively from external YAML configs.
"""

from __future__ import annotations

import argparse
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from gnuradio.ddc_flowgraph import DdcBranchSpec, WidebandParallelDdcFlowgraph
from rm27_sdr.l0_source import RfPlan, compute_iq_telemetry, load_rf_profile
from rm27_sdr.l0_source.profiles import RfProfile
from rm27_sdr.l1_phy import ComplexNlmsAnc, default_registry
from rm27_sdr.l2_airframe import AirFrameCodec, load_air_profile
from rm27_sdr.l3_protocol import RefereeFrameStreamParser, load_protocol_schema
from rm27_sdr.l4_tactical import (
    CrackedKeyEvent,
    DecodedIntelEvent,
    RadarContext,
    ReceiverRole,
    RfPlanCommand,
    TacticalStateMachine,
    ZmqFactPublisher,
    default_ipc_endpoints,
)
from rm27_sdr.paths import configs_dir


@dataclass(frozen=True)
class ReceiverRunSummary:
    role: str
    mode: str
    rx_team: str
    branches_decoded: list[str]
    decoded_keys: list[str]
    decoded_cmd_counts: dict[str, int]
    frames_ok: int
    access_code_hits: int
    clip_pct: float
    clip_alarm: bool
    events_emitted: int
    cooldown_suppressed: int
    branch_snr_db: dict[str, float]
    branch_cfo_hz: dict[str, float]
    branch_sps: dict[str, float]


def _choose_decimation(sample_rate_hz: int, channel_bw_hz: float) -> int:
    """Choose a clean integer decimation keeping >= 1 MSPS and margin over channel BW."""
    min_rate = max(1_000_000.0, float(channel_bw_hz) * 1.15)
    best = 1
    for dec in (4, 3, 2):
        if sample_rate_hz % dec == 0 and (sample_rate_hz / dec) >= min_rate:
            best = dec
            break
    return best


def build_branches_for_profile(
    rf_profile: RfProfile,
    *,
    role: ReceiverRole,
    rx_team: str,
    jam_level: int,
    plan_cmd: RfPlanCommand,
    sample_rate_hz: int,
    center_freq_hz: int,
    lo_offset_hz: int = 0,
    explicit_info_offset_hz: float | None = None,
    explicit_jam_offset_hz: float | None = None,
) -> list[DdcBranchSpec]:
    """Translate RF profile + tactical plan into parallel GNU Radio DDC branches."""
    team_key = rx_team.lower()
    if team_key not in rf_profile.teams:
        raise ValueError(f"Unknown rx_team {rx_team!r}; available: {sorted(rf_profile.teams)}")
    tplan = rf_profile.teams[team_key]
    lvl = max(1, min(3, int(jam_level)))

    baseband_center_hz = int(center_freq_hz) - int(lo_offset_hz)
    info_off = (
        float(explicit_info_offset_hz)
        if explicit_info_offset_hz is not None
        else float(tplan.info_hz - baseband_center_hz)
    )
    jam_off = (
        float(explicit_jam_offset_hz)
        if explicit_jam_offset_hz is not None
        else float(tplan.jam_freqs_hz[lvl] - baseband_center_hz)
    )
    info_bw = float(tplan.info_bw_hz)
    jam_bw = float(tplan.jam_bws_hz[lvl])
    dyn = rf_profile.raw.get("dynamic_rf_plan", {})
    l3_stopband = float(dyn.get("l3_fir_stopband_db", 85.0))
    anc_cfg = rf_profile.raw.get("anc", {})
    primary_ch = int(anc_cfg.get("primary_channel", 0))
    ref_ch = int(anc_cfg.get("reference_channel", 1))

    info_dec = _choose_decimation(sample_rate_hz, info_bw)
    jam_dec = _choose_decimation(sample_rate_hz, jam_bw)

    if role == ReceiverRole.INFO_ONLY:
        if rf_profile.mode == "dual_rx_coherent_anc":
            return [
                DdcBranchSpec("info_primary", "info", info_off, info_bw, info_dec, 65.0, rx_channel=primary_ch),
                DdcBranchSpec("info_ref", "info", info_off, info_bw, info_dec, 65.0, rx_channel=ref_ch),
            ]
        return [
            DdcBranchSpec("info", "info", info_off, info_bw, info_dec, l3_stopband, rx_channel=0)
        ]

    if role == ReceiverRole.JAM_FSM:
        if plan_cmd.target == "info":
            return [
                DdcBranchSpec("info", "info", info_off, info_bw, info_dec, l3_stopband, rx_channel=0)
            ]
        return [
            DdcBranchSpec(f"jam_l{lvl}", "jam", jam_off, jam_bw, jam_dec, 60.0, rx_channel=0)
        ]

    # ReceiverRole.BOTH
    if rf_profile.mode == "narrowband_fsm":
        if plan_cmd.target == "info":
            return [
                DdcBranchSpec("info", "info", info_off, info_bw, info_dec, l3_stopband, rx_channel=0)
            ]
        return [
            DdcBranchSpec(f"jam_l{lvl}", "jam", jam_off, jam_bw, jam_dec, 60.0, rx_channel=0)
        ]

    if plan_cmd.narrow_bandwidth_active:
        return [
            DdcBranchSpec("info", "info", info_off, info_bw, info_dec, l3_stopband, rx_channel=0)
        ]

    if rf_profile.mode == "dual_rx_split":
        branches = [
            DdcBranchSpec(f"jam_l{lvl}", "jam", jam_off, jam_bw, jam_dec, 60.0, rx_channel=0),
            DdcBranchSpec("info_rx1", "info", info_off, info_bw, info_dec, 70.0, rx_channel=1),
        ]
        ch1_cfg = next((c for c in rf_profile.raw.get("rx_channels", []) if int(c.get("index", -1)) == 1), {})
        if ch1_cfg.get("fallback_spatial_diversity_crc_select", False) and not ch1_cfg.get("external_bpf_installed", False):
            branches.append(
                DdcBranchSpec("info_rx0", "info", info_off, info_bw, info_dec, 70.0, rx_channel=0)
            )
        return branches

    if rf_profile.mode == "dual_rx_coherent_anc":
        return [
            DdcBranchSpec("info_primary", "info", info_off, info_bw, info_dec, 65.0, rx_channel=primary_ch),
            DdcBranchSpec("info_ref", "info", info_off, info_bw, info_dec, 65.0, rx_channel=ref_ch),
            DdcBranchSpec(f"jam_l{lvl}", "jam", jam_off, jam_bw, jam_dec, 60.0, rx_channel=ref_ch),
        ]

    # Phase A default: single-port wideband parallel (info + jammer concurrent)
    return [
        DdcBranchSpec("info", "info", info_off, info_bw, info_dec, 65.0, rx_channel=0),
        DdcBranchSpec(f"jam_l{lvl}", "jam", jam_off, jam_bw, jam_dec, 60.0, rx_channel=0),
    ]


def _measure_raw_telemetry(
    *,
    source_type: str,
    sample_rate_hz: int,
    center_freq_hz: int,
    file_path: Path | None,
    start_sample: int,
    max_samples: int | None,
    full_scale: float,
    sim_vectors: np.ndarray | None,
) -> tuple[float, bool, float]:
    if source_type == "file_replay" and file_path is not None:
        sz = file_path.stat().st_size // np.dtype(np.complex64).itemsize
        end = min(sz, start_sample + max_samples) if max_samples else sz
        if end <= start_sample:
            return 0.0, False, -240.0
        mm = np.memmap(file_path, dtype=np.complex64, mode="r", shape=(sz,))
        probe_end = min(end, start_sample + 500_000)
        seg = np.array(mm[start_sample:probe_end], dtype=np.complex64)
        tel = compute_iq_telemetry(
            seg,
            full_scale=full_scale,
            sample_rate_hz=sample_rate_hz,
            center_freq_hz=center_freq_hz,
        )
        return tel.clip_pct, tel.clip_alarm, tel.dbfs

    if source_type == "rf_sim" and sim_vectors is not None:
        arr = np.asarray(sim_vectors, dtype=np.complex64)
        ch0 = arr if arr.ndim == 1 else arr[0]
        tel = compute_iq_telemetry(
            ch0,
            full_scale=full_scale,
            sample_rate_hz=sample_rate_hz,
            center_freq_hz=center_freq_hz,
        )
        return tel.clip_pct, tel.clip_alarm, tel.dbfs

    return 0.0, False, -240.0


def run_receiver_offline(
    *,
    source_type: str,
    rf_profile_path: str | Path,
    air_profile_path: str | Path,
    protocol_schema_path: str | Path,
    role: ReceiverRole = ReceiverRole.BOTH,
    rx_team: str = "blue",
    jam_level: int = 1,
    file_path: str | Path | None = None,
    sim_vectors: np.ndarray | None = None,
    sample_rate_hz: int | None = None,
    center_freq_hz: int | None = None,
    full_scale: float = 1.0,
    start_sample: int = 0,
    max_samples: int | None = 2_000_000,
    explicit_branches: list[DdcBranchSpec] | None = None,
    explicit_info_offset_hz: float | None = None,
    explicit_jam_offset_hz: float | None = None,
    zmq_base_dir: str | None = None,
    now_ts: float = 10.0,
    max_jam_break_level: int = 3,
    l3_narrowband_on_key_done: bool = False,
) -> ReceiverRunSummary:
    """Run the full GNU Radio 3.10+ DDC -> L1 -> L2 -> L3 -> L4 pipeline."""
    rf_profile = load_rf_profile(rf_profile_path)
    air_profile = load_air_profile(air_profile_path)
    schema = load_protocol_schema(protocol_schema_path)
    codec = AirFrameCodec(air_profile)
    phy = default_registry().get(air_profile.phy_plugin)

    fs = int(sample_rate_hz or rf_profile.sample_rate_hz)
    tplan = rf_profile.teams[rx_team.lower()]
    fc = int(
        center_freq_hz
        if center_freq_hz is not None
        else (tplan.info_hz + tplan.jam_freqs_hz[max(1, min(3, jam_level))]) // 2
    )

    self_id = 9 if rx_team.lower() == "blue" else 109
    radar_info_byte = bytes([((max(1, min(3, jam_level)) & 0x03) << 3) | (1 << 5)])
    ctx = RadarContext.from_020e_payload(self_id, radar_info_byte)

    fsm = TacticalStateMachine(
        role=role,
        mode=rf_profile.mode,
        max_jam_break_level=max_jam_break_level,
        l3_narrowband_on_key_done=l3_narrowband_on_key_done,
    )
    plan_cmd = fsm.update_context(ctx, now=now_ts)

    branches = explicit_branches or build_branches_for_profile(
        rf_profile,
        role=role,
        rx_team=rx_team,
        jam_level=jam_level,
        plan_cmd=plan_cmd,
        sample_rate_hz=fs,
        center_freq_hz=fc,
        explicit_info_offset_hz=explicit_info_offset_hz,
        explicit_jam_offset_hz=explicit_jam_offset_hz,
    )

    fp = Path(file_path) if file_path is not None else None
    clip_pct, clip_alarm, dbfs = _measure_raw_telemetry(
        source_type=source_type,
        sample_rate_hz=fs,
        center_freq_hz=fc,
        file_path=fp,
        start_sample=start_sample,
        max_samples=max_samples,
        full_scale=full_scale,
        sim_vectors=sim_vectors,
    )

    fg = WidebandParallelDdcFlowgraph(
        source_type=source_type,
        sample_rate_hz=fs,
        branches=branches,
        file_path=fp,
        start_sample=start_sample,
        max_samples=max_samples,
        full_scale=full_scale,
        sim_vectors=sim_vectors,
    )
    if plan_cmd.narrow_bandwidth_active:
        dyn = rf_profile.raw.get("dynamic_rf_plan", {})
        fg.apply_dynamic_rf_plan(
            plan_cmd,
            l3_rx_rf_bandwidth_hz=int(dyn.get("l3_rx_rf_bandwidth_hz", 700_000)),
            l3_fir_stopband_db=float(dyn.get("l3_fir_stopband_db", 85.0)),
        )
    branch_iq = fg.run_and_collect()

    # Phase C coherent 2x2 NLMS ANC combination when primary + ref info branches exist
    decode_items: list[tuple[str, str, float, int, np.ndarray]] = []
    if "info_primary" in branch_iq and "info_ref" in branch_iq:
        anc_cfg = rf_profile.raw.get("anc", {})
        anc = ComplexNlmsAnc(
            num_taps=int(anc_cfg.get("taps", 1)),
            mu=float(anc_cfg.get("step_size_mu", 0.05)),
            eps=float(anc_cfg.get("eps", 1e-6)),
        )
        cleaned = anc.process(branch_iq["info_primary"], branch_iq["info_ref"])
        ref_spec = next(b for b in branches if b.name == "info_primary")
        decode_items.append(
            ("info_anc", "info", ref_spec.channel_bw_hz, fg.branch_sample_rates["info_primary"], cleaned)
        )
        for spec in branches:
            if spec.name not in ("info_primary", "info_ref"):
                decode_items.append(
                    (spec.name, spec.stream_name, spec.channel_bw_hz, fg.branch_sample_rates[spec.name], branch_iq[spec.name])
                )
    else:
        for spec in branches:
            decode_items.append(
                (spec.name, spec.stream_name, spec.channel_bw_hz, fg.branch_sample_rates[spec.name], branch_iq[spec.name])
            )

    pubs: dict[str, ZmqFactPublisher] = {}
    if zmq_base_dir:
        eps = default_ipc_endpoints(zmq_base_dir)
        for key_name, ep in (
            ("decoded_intel", eps.decoded_intel),
            ("cracked_key", eps.cracked_key),
            ("health", eps.health),
        ):
            pub = ZmqFactPublisher(ep)
            pub.open()
            pubs[key_name] = pub

    decoded_keys: set[str] = set()
    cmd_counts: dict[str, int] = {}
    seen_info_frames: set[tuple[int, int, str]] = set()
    frames_ok = 0
    ac_hits = 0
    events_emitted = 0
    branch_snr: dict[str, float] = {}
    branch_cfo: dict[str, float] = {}
    branch_sps: dict[str, float] = {}
    last_phy_tel = None

    try:
        for bname, stream_name, bw_hz, bfs, iq in decode_items:
            demod = phy.demodulate(
                iq,
                sample_rate_hz=bfs,
                bandwidth_hz=float(bw_hz),
                sps_search_range_1msps=(
                    air_profile.rx_sps_search_min_at_1msps,
                    air_profile.rx_sps_search_max_at_1msps,
                ),
            )
            branch_snr[bname] = demod.telemetry.snr_db
            branch_cfo[bname] = demod.telemetry.cfo_hz
            branch_sps[bname] = demod.telemetry.estimated_sps
            last_phy_tel = demod.telemetry

            packets, stream_bytes = codec.decode_bits(demod.llr, stream_name=stream_name)
            ac_hits += len(packets)
            parser = RefereeFrameStreamParser(schema)
            messages = parser.feed(stream_bytes)

            for msg in messages:
                if stream_name == "info":
                    dedup_key = (msg.cmd_id, msg.seq, msg.raw_hex)
                    if dedup_key in seen_info_frames:
                        continue
                    seen_info_frames.add(dedup_key)

                frames_ok += 1
                cid = f"0x{msg.cmd_id:04X}"
                cmd_counts[cid] = cmd_counts.get(cid, 0) + 1
                if msg.cmd_id == 0x0A06 and msg.valid_schema:
                    k = str(msg.fields.get("key", ""))
                    if k:
                        decoded_keys.add(k)

                ev = fsm.on_decoded_frame(msg, now=now_ts)
                if isinstance(ev, CrackedKeyEvent):
                    events_emitted += 1
                    if "cracked_key" in pubs:
                        pubs["cracked_key"].publish(ev.to_dict())
                elif isinstance(ev, DecodedIntelEvent):
                    events_emitted += 1
                    if "decoded_intel" in pubs:
                        pubs["decoded_intel"].publish(ev.to_dict())

        if "health" in pubs:
            raw_tel = compute_iq_telemetry(
                np.array([0.0], dtype=np.complex64),
                full_scale=1.0,
                sample_rate_hz=fs,
                center_freq_hz=fc,
            )
            health = fsm.build_health(raw_tel, last_phy_tel, now=now_ts)
            hd = health.to_dict()
            hd["clip_pct"] = clip_pct
            hd["clip_alarm"] = clip_alarm
            hd["dbfs"] = dbfs
            pubs["health"].publish(hd)
    finally:
        for pub in pubs.values():
            pub.close()

    return ReceiverRunSummary(
        role=role.value,
        mode=rf_profile.mode,
        rx_team=rx_team.upper(),
        branches_decoded=[b[0] for b in decode_items],
        decoded_keys=sorted(decoded_keys),
        decoded_cmd_counts=cmd_counts,
        frames_ok=frames_ok,
        access_code_hits=ac_hits,
        clip_pct=clip_pct,
        clip_alarm=clip_alarm,
        events_emitted=events_emitted,
        cooldown_suppressed=fsm.cooldown_suppressed_count,
        branch_snr_db=branch_snr,
        branch_cfo_hz=branch_cfo,
        branch_sps=branch_sps,
    )


def run_receiver_live_ldsdr(
    *,
    rf_profile_path: str | Path,
    air_profile_path: str | Path,
    protocol_schema_path: str | Path,
    role: ReceiverRole = ReceiverRole.BOTH,
    rx_team: str = "blue",
    jam_level: int = 1,
    iio_uri: str | None = None,
    rf_plan_override: RfPlan | None = None,
    sample_rate_hz: int | None = None,
    center_freq_hz: int | None = None,
    max_samples: int = 1_048_576,
    buffer_size: int = 65536,
    explicit_branches: list[DdcBranchSpec] | None = None,
    explicit_info_offset_hz: float | None = None,
    explicit_jam_offset_hz: float | None = None,
    zmq_base_dir: str | None = None,
    zmq_settle_s: float = 0.15,
    now_ts: float | None = None,
    max_jam_break_level: int = 3,
    l3_narrowband_on_key_done: bool = False,
) -> ReceiverRunSummary:
    """Run the full live GNU Radio 3.10+ fmcomms2_source_fc32 -> L1..L4 -> ZMQ pipeline."""
    rf_profile = load_rf_profile(rf_profile_path)
    air_profile = load_air_profile(air_profile_path)
    schema = load_protocol_schema(protocol_schema_path)
    codec = AirFrameCodec(air_profile)
    phy = default_registry().get(air_profile.phy_plugin)

    tplan = rf_profile.teams[rx_team.lower()]
    fs = int(sample_rate_hz or (rf_plan_override.sample_rate_hz if rf_plan_override else rf_profile.sample_rate_hz))
    fc = int(
        center_freq_hz
        if center_freq_hz is not None
        else (rf_plan_override.center_freq_hz if rf_plan_override else (tplan.info_hz + tplan.jam_freqs_hz[max(1, min(3, jam_level))]) // 2)
    )
    plan = rf_plan_override or rf_profile.build_rf_plan(fc)
    uri = str(iio_uri or rf_profile.device_uri)
    ts = float(time.monotonic() if now_ts is None else now_ts)

    self_id = 9 if rx_team.lower() == "blue" else 109
    radar_info_byte = bytes([((max(1, min(3, jam_level)) & 0x03) << 3) | (1 << 5)])
    ctx = RadarContext.from_020e_payload(self_id, radar_info_byte)

    fsm = TacticalStateMachine(
        role=role,
        mode=rf_profile.mode,
        max_jam_break_level=max_jam_break_level,
        l3_narrowband_on_key_done=l3_narrowband_on_key_done,
    )
    plan_cmd = fsm.update_context(ctx, now=ts)

    branches = explicit_branches or build_branches_for_profile(
        rf_profile,
        role=role,
        rx_team=rx_team,
        jam_level=jam_level,
        plan_cmd=plan_cmd,
        sample_rate_hz=fs,
        center_freq_hz=plan.center_freq_hz,
        lo_offset_hz=plan.lo_offset_hz,
        explicit_info_offset_hz=explicit_info_offset_hz,
        explicit_jam_offset_hz=explicit_jam_offset_hz,
    )

    fg = WidebandParallelDdcFlowgraph(
        source_type="iio_ldsdr",
        sample_rate_hz=fs,
        branches=branches,
        iio_uri=uri,
        rf_plan=plan,
        buffer_size=buffer_size,
        max_samples=max_samples,
    )
    if plan_cmd.narrow_bandwidth_active:
        dyn = rf_profile.raw.get("dynamic_rf_plan", {})
        fg.apply_dynamic_rf_plan(
            plan_cmd,
            l3_rx_rf_bandwidth_hz=int(dyn.get("l3_rx_rf_bandwidth_hz", 700_000)),
            l3_fir_stopband_db=float(dyn.get("l3_fir_stopband_db", 85.0)),
        )
    branch_iq = fg.run_and_collect()

    first_iq = next(iter(branch_iq.values()), np.array([0.0], dtype=np.complex64))
    raw_tel = compute_iq_telemetry(
        first_iq,
        full_scale=1.0,
        sample_rate_hz=fs,
        center_freq_hz=plan.center_freq_hz,
    )

    decode_items: list[tuple[str, str, float, int, np.ndarray]] = []
    if "info_primary" in branch_iq and "info_ref" in branch_iq:
        anc_cfg = rf_profile.raw.get("anc", {})
        anc = ComplexNlmsAnc(
            num_taps=int(anc_cfg.get("taps", 1)),
            mu=float(anc_cfg.get("step_size_mu", 0.05)),
            eps=float(anc_cfg.get("eps", 1e-6)),
        )
        cleaned = anc.process(branch_iq["info_primary"], branch_iq["info_ref"])
        ref_spec = next(b for b in branches if b.name == "info_primary")
        decode_items.append(
            ("info_anc", "info", ref_spec.channel_bw_hz, fg.branch_sample_rates["info_primary"], cleaned)
        )
        for spec in branches:
            if spec.name not in ("info_primary", "info_ref"):
                decode_items.append(
                    (spec.name, spec.stream_name, spec.channel_bw_hz, fg.branch_sample_rates[spec.name], branch_iq[spec.name])
                )
    else:
        for spec in branches:
            decode_items.append(
                (spec.name, spec.stream_name, spec.channel_bw_hz, fg.branch_sample_rates[spec.name], branch_iq[spec.name])
            )

    pubs: dict[str, ZmqFactPublisher] = {}
    if zmq_base_dir:
        Path(zmq_base_dir).mkdir(parents=True, exist_ok=True)
        eps = default_ipc_endpoints(zmq_base_dir)
        for key_name, ep in (
            ("decoded_intel", eps.decoded_intel),
            ("cracked_key", eps.cracked_key),
            ("health", eps.health),
        ):
            pub = ZmqFactPublisher(ep)
            pub.open()
            pubs[key_name] = pub
        if zmq_settle_s > 0.0:
            time.sleep(float(zmq_settle_s))

    decoded_keys: set[str] = set()
    cmd_counts: dict[str, int] = {}
    seen_info_frames: set[tuple[int, int, str]] = set()
    frames_ok = 0
    ac_hits = 0
    events_emitted = 0
    branch_snr: dict[str, float] = {}
    branch_cfo: dict[str, float] = {}
    branch_sps: dict[str, float] = {}
    last_phy_tel = None

    try:
        for bname, stream_name, bw_hz, bfs, iq in decode_items:
            demod = phy.demodulate(
                iq,
                sample_rate_hz=bfs,
                bandwidth_hz=float(bw_hz),
                sps_search_range_1msps=(
                    air_profile.rx_sps_search_min_at_1msps,
                    air_profile.rx_sps_search_max_at_1msps,
                ),
            )
            branch_snr[bname] = demod.telemetry.snr_db
            branch_cfo[bname] = demod.telemetry.cfo_hz
            branch_sps[bname] = demod.telemetry.estimated_sps
            last_phy_tel = demod.telemetry

            packets, stream_bytes = codec.decode_bits(demod.llr, stream_name=stream_name)
            ac_hits += len(packets)
            parser = RefereeFrameStreamParser(schema)
            messages = parser.feed(stream_bytes)

            for msg in messages:
                if stream_name == "info":
                    dedup_key = (msg.cmd_id, msg.seq, msg.raw_hex)
                    if dedup_key in seen_info_frames:
                        continue
                    seen_info_frames.add(dedup_key)

                frames_ok += 1
                cid = f"0x{msg.cmd_id:04X}"
                cmd_counts[cid] = cmd_counts.get(cid, 0) + 1
                if msg.cmd_id == 0x0A06 and msg.valid_schema:
                    k = str(msg.fields.get("key", ""))
                    if k:
                        decoded_keys.add(k)

                ev = fsm.on_decoded_frame(msg, now=ts)
                if isinstance(ev, CrackedKeyEvent):
                    events_emitted += 1
                    if "cracked_key" in pubs:
                        pubs["cracked_key"].publish(ev.to_dict())
                elif isinstance(ev, DecodedIntelEvent):
                    events_emitted += 1
                    if "decoded_intel" in pubs:
                        pubs["decoded_intel"].publish(ev.to_dict())

        if "health" in pubs:
            health = fsm.build_health(raw_tel, last_phy_tel, now=ts)
            hd = health.to_dict()
            hd["clip_pct"] = raw_tel.clip_pct
            hd["clip_alarm"] = raw_tel.clip_alarm
            hd["dbfs"] = raw_tel.dbfs
            pubs["health"].publish(hd)
    finally:
        for pub in pubs.values():
            pub.close()

    return ReceiverRunSummary(
        role=role.value,
        mode=rf_profile.mode,
        rx_team=rx_team.upper(),
        branches_decoded=[b[0] for b in decode_items],
        decoded_keys=sorted(decoded_keys),
        decoded_cmd_counts=cmd_counts,
        frames_ok=frames_ok,
        access_code_hits=ac_hits,
        clip_pct=raw_tel.clip_pct,
        clip_alarm=raw_tel.clip_alarm,
        events_emitted=events_emitted,
        cooldown_suppressed=fsm.cooldown_suppressed_count,
        branch_snr_db=branch_snr,
        branch_cfo_hz=branch_cfo,
        branch_sps=branch_sps,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="RM27-SDR GNU Radio 3.10+ parallel DDC receiver.")
    ap.add_argument("--source", choices=("file_replay", "rf_sim", "iio_ldsdr"), default="file_replay")
    ap.add_argument("--rf-profile", type=Path, default=configs_dir() / "rf_profiles" / "rm26_433_single_wideband.yaml")
    ap.add_argument("--air-profile", type=Path, default=configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml")
    ap.add_argument("--protocol-schema", type=Path, default=configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml")
    ap.add_argument("--role", choices=("both", "info_only", "jam_fsm"), default="both")
    ap.add_argument("--team", choices=("red", "blue"), default="blue")
    ap.add_argument("--jam-level", type=int, choices=(1, 2, 3), default=1)
    ap.add_argument("--input", type=Path, default=None)
    ap.add_argument("--sample-rate", type=int, default=None)
    ap.add_argument("--center-freq", type=int, default=None)
    ap.add_argument("--full-scale", type=float, default=1.0)
    ap.add_argument("--start-sample", type=int, default=0)
    ap.add_argument("--max-samples", type=int, default=2_000_000)
    ap.add_argument("--info-offset-hz", type=float, default=None)
    ap.add_argument("--jam-offset-hz", type=float, default=None)
    ap.add_argument("--zmq-dir", default=None)
    ap.add_argument("--no-zmq", action="store_true")
    args = ap.parse_args(argv)

    if args.source == "iio_ldsdr":
        summary = run_receiver_live_ldsdr(
            rf_profile_path=args.rf_profile,
            air_profile_path=args.air_profile,
            protocol_schema_path=args.protocol_schema,
            role=ReceiverRole(args.role),
            rx_team=args.team,
            jam_level=args.jam_level,
            sample_rate_hz=args.sample_rate,
            center_freq_hz=args.center_freq,
            max_samples=args.max_samples,
            explicit_info_offset_hz=args.info_offset_hz,
            explicit_jam_offset_hz=args.jam_offset_hz,
            zmq_base_dir=None if args.no_zmq else args.zmq_dir,
        )
        print(summary)
        return 0

    summary = run_receiver_offline(
        source_type=args.source,
        rf_profile_path=args.rf_profile,
        air_profile_path=args.air_profile,
        protocol_schema_path=args.protocol_schema,
        role=ReceiverRole(args.role),
        rx_team=args.team,
        jam_level=args.jam_level,
        file_path=args.input,
        sample_rate_hz=args.sample_rate,
        center_freq_hz=args.center_freq,
        full_scale=args.full_scale,
        start_sample=args.start_sample,
        max_samples=args.max_samples,
        explicit_info_offset_hz=args.info_offset_hz,
        explicit_jam_offset_hz=args.jam_offset_hz,
        zmq_base_dir=None if args.no_zmq else args.zmq_dir,
    )
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
