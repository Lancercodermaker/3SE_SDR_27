"""End-to-end synthetic pipeline tests: L3 -> L2 -> L1 -> L0 -> L1 -> L2 -> L3 -> L4."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from rf_sim.profiling.profile_datasets import profile_capture_file
from rm27_sdr.l0_source import RfSimSource
from rm27_sdr.l1_phy import GfskRm26Plugin
from rm27_sdr.l2_airframe import AirFrameCodec, load_air_profile
from rm27_sdr.l3_protocol import RefereeFrameStreamParser, load_protocol_schema
from rm27_sdr.l4_tactical import CrackedKeyEvent, RadarContext, ReceiverRole, TacticalStateMachine
from rm27_sdr.paths import configs_dir


def _build_synthetic_iq(
    *,
    key: str,
    bandwidth_hz: float,
    sample_rate_hz: int = 1_000_000,
    cfo_hz: float = 0.0,
    snr_db: float = 20.0,
    tx_sps_override: float | None = None,
) -> np.ndarray:
    air = load_air_profile(configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml")
    codec = AirFrameCodec(air)
    schema = load_protocol_schema(configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml")
    phy = GfskRm26Plugin()

    frame = schema.build_frame(0x0A06, key.encode("ascii"), seq=3)
    # Repeat 3 times separated by fill bytes so cross-packet sync is exercised
    stream = (b"\xCC" * 5) + frame + (b"\xCC" * 4) + frame + (b"\xCC" * 5) + frame
    bits = codec.encode_stream(stream, stream_name="jam", pad=True)

    iq = phy.modulate(
        bits,
        sample_rate_hz=sample_rate_hz,
        bandwidth_hz=bandwidth_hz,
        bt=air.bt,
        sps=tx_sps_override,
        cfo_hz=cfo_hz,
        _allow_non_nominal_sps=(tx_sps_override is not None),
    )

    rng = np.random.default_rng(1234)
    sig_pwr = float(np.mean(np.abs(iq) ** 2))
    noise_pwr = sig_pwr / (10.0 ** (snr_db / 10.0))
    noise = (
        np.sqrt(noise_pwr / 2.0)
        * (rng.standard_normal(iq.size) + 1j * rng.standard_normal(iq.size))
    ).astype(np.complex64)
    return (iq + noise).astype(np.complex64)


@pytest.mark.parametrize(
    ("bw_hz", "cfo_hz", "tx_sps_sim"),
    [
        (940_000.0, 0.0, None),       # nominal L1 (52 SPS @ 1 MSPS)
        (860_000.0, 12_000.0, None),  # L2 with +12 kHz CFO
        (250_000.0, -5_000.0, 47.0),  # L3 narrowband with RX drift at 47 SPS boundary
    ],
)
def test_e2e_synthetic_gfsk_loop(bw_hz: float, cfo_hz: float, tx_sps_sim: float | None) -> None:
    expected_key = "fcYqTC"
    iq = _build_synthetic_iq(
        key=expected_key,
        bandwidth_hz=bw_hz,
        sample_rate_hz=1_000_000,
        cfo_hz=cfo_hz,
        snr_db=20.0,
        tx_sps_override=tx_sps_sim,
    )

    air = load_air_profile(configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml")
    codec = AirFrameCodec(air)
    schema = load_protocol_schema(configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml")
    parser = RefereeFrameStreamParser(schema)
    phy = GfskRm26Plugin()
    fsm = TacticalStateMachine(role=ReceiverRole.BOTH)
    fsm.update_context(RadarContext.from_020e_payload(9, bytes([1 << 3])), now=0.0)

    chunks = []
    with RfSimSource(iq, sample_rate_hz=1_000_000, center_freq_hz=434_920_000) as src:
        while True:
            ch = src.read_chunk(16384)
            if ch is None:
                break
            chunks.append(ch.samples)

    full_iq = np.concatenate(chunks)
    demod = phy.demodulate(full_iq, sample_rate_hz=1_000_000, bandwidth_hz=bw_hz)
    packets, raw_bytes = codec.decode_bits(demod.llr, stream_name="jam")
    assert len(packets) >= 3
    msgs = parser.feed(raw_bytes)
    keys = [m.fields["key"] for m in msgs if m.cmd_id == 0x0A06 and m.valid_schema]
    assert keys and all(k == expected_key for k in keys)

    # First key emits event; immediate duplicate is suppressed by 10s cooldown
    ev1 = fsm.on_decoded_frame(msgs[0], now=1.0)
    assert isinstance(ev1, CrackedKeyEvent) and ev1.key == expected_key
    ev2 = fsm.on_decoded_frame(msgs[0], now=2.0)
    assert ev2 is None


def test_profiler_smoke_on_synthetic_capture(tmp_path: Path) -> None:
    iq = (_build_synthetic_iq(key="Ab12Cd", bandwidth_hz=860_000.0, snr_db=22.0) * np.float32(0.5)).astype(
        np.complex64
    )
    fp = tmp_path / "synth_l2.c64"
    iq.tofile(fp)
    metrics = profile_capture_file(
        fp,
        label="synth_l2",
        relative_path="synth_l2.c64",
        sample_rate_hz=1_000_000,
        center_freq_hz=434_620_000,
        bandwidth_hz=860_000,
        full_scale=1.0,
        stream_name="jam",
    )
    assert metrics.crc_ok_frames >= 1
    assert "Ab12Cd" in metrics.decoded_keys
    assert metrics.clip_alarm is False
