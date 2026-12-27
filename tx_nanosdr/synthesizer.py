"""Shared L1/L2/L3 waveform synthesizer for NanoSDR lab TX and M2/M3 testing.

Strictly enforces the nominal RM26 symbol rate (52 SPS @ 1 MSPS, scaled linearly).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from rm27_sdr.l1_phy import NOMINAL_SYMBOL_RATE_HZ, default_registry
from rm27_sdr.l2_airframe import AirFrameCodec, load_air_profile
from rm27_sdr.l3_protocol import load_protocol_schema


@dataclass(frozen=True)
class TxWaveformArtifact:
    samples: np.ndarray  # complex64, peak <= 1.0
    sample_rate_hz: int
    center_freq_hz: int
    bandwidth_hz: int
    samples_sha256: str
    air_profile_id: str
    schema_version: str
    provenance: dict[str, Any]


def _linear_resample(samples: np.ndarray, in_rate_hz: int, out_rate_hz: int) -> np.ndarray:
    if in_rate_hz == out_rate_hz:
        return samples.astype(np.complex64, copy=True)
    out_n = max(1, int(round(samples.size * out_rate_hz / float(in_rate_hz))))
    pos = np.linspace(0.0, float(samples.size - 1), out_n)
    idx = np.arange(samples.size, dtype=np.float64)
    re = np.interp(pos, idx, samples.real)
    im = np.interp(pos, idx, samples.imag)
    return (re + 1j * im).astype(np.complex64)


def _finalize_artifact(
    samples: np.ndarray,
    *,
    sample_rate_hz: int,
    center_freq_hz: int,
    bandwidth_hz: int,
    amplitude: float,
    air_profile_id: str,
    schema_version: str,
    extra_provenance: dict[str, Any],
) -> TxWaveformArtifact:
    arr = np.asarray(samples, dtype=np.complex64)
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak > 0.0:
        arr = (arr * np.float32(min(amplitude, 0.999998) / peak)).astype(np.complex64)
    digest = hashlib.sha256(arr.tobytes(order="C")).hexdigest()
    prov = {
        "air_profile_id": air_profile_id,
        "schema_version": schema_version,
        "nominal_symbol_rate_hz": NOMINAL_SYMBOL_RATE_HZ,
        "sample_rate_hz": int(sample_rate_hz),
        "center_freq_hz": int(center_freq_hz),
        "bandwidth_hz": int(bandwidth_hz),
        "amplitude": float(amplitude),
        "sample_count": int(arr.size),
        "samples_sha256": digest,
        **extra_provenance,
    }
    return TxWaveformArtifact(
        samples=arr,
        sample_rate_hz=int(sample_rate_hz),
        center_freq_hz=int(center_freq_hz),
        bandwidth_hz=int(bandwidth_hz),
        samples_sha256=digest,
        air_profile_id=air_profile_id,
        schema_version=schema_version,
        provenance=prov,
    )


def synthesize_jam_key(
    key: str,
    *,
    air_profile_path: str | Path,
    schema_path: str | Path,
    sample_rate_hz: int = 1_000_000,
    center_freq_hz: int = 434_920_000,
    bandwidth_hz: int = 940_000,
    repeat_frames: int = 6,
    amplitude: float = 0.5,
    cfo_hz: float = 0.0,
    bt: float | None = None,
    stream_name: str = "jam",
) -> TxWaveformArtifact:
    """Synthesize a nominal-rate 0x0A06 jammer key waveform using shared L1/L2/L3."""
    if len(key) != 6 or not key.isascii() or not key.isalnum():
        raise ValueError(f"Jam key must be 6 ASCII alphanumeric characters, got {key!r}.")

    air = load_air_profile(air_profile_path)
    schema = load_protocol_schema(schema_path)
    codec = AirFrameCodec(air)
    phy = default_registry().get(air.phy_plugin)

    pad = air.pad_byte * 4
    stream = bytearray()
    for i in range(max(1, int(repeat_frames))):
        payload = schema.pack_payload(0x0A06, {"key": key})
        stream.extend(pad)
        stream.extend(schema.build_frame(0x0A06, payload, seq=i & 0xFF))
    stream.extend(pad)

    bits = codec.encode_stream(bytes(stream), stream_name=stream_name, pad=True)
    nominal_sps = float(sample_rate_hz) / NOMINAL_SYMBOL_RATE_HZ
    use_bt = float(bt) if bt is not None else float(air.bt)
    iq = phy.modulate(
        bits,
        sample_rate_hz=sample_rate_hz,
        bandwidth_hz=float(bandwidth_hz),
        bt=use_bt,
        sps=nominal_sps,
        cfo_hz=cfo_hz,
    )
    return _finalize_artifact(
        iq,
        sample_rate_hz=sample_rate_hz,
        center_freq_hz=center_freq_hz,
        bandwidth_hz=bandwidth_hz,
        amplitude=amplitude,
        air_profile_id=air.profile_id,
        schema_version=schema.version,
        extra_provenance={"mode": "jam_key", "key": key, "repeat_frames": int(repeat_frames), "cfo_hz": float(cfo_hz), "bt": use_bt},
    )


def synthesize_info_burst(
    frame_specs: list[tuple[int, dict[str, Any]]],
    *,
    air_profile_path: str | Path,
    schema_path: str | Path,
    sample_rate_hz: int = 1_000_000,
    center_freq_hz: int = 433_920_000,
    bandwidth_hz: int = 540_000,
    repeat_bursts: int = 3,
    amplitude: float = 0.5,
    cfo_hz: float = 0.0,
    bt: float | None = None,
    stream_name: str = "info",
) -> TxWaveformArtifact:
    """Synthesize a nominal-rate info waveform (0x0A01..0x0A05) using shared L1/L2/L3."""
    if not frame_specs:
        raise ValueError("frame_specs must be non-empty.")

    air = load_air_profile(air_profile_path)
    schema = load_protocol_schema(schema_path)
    codec = AirFrameCodec(air)
    phy = default_registry().get(air.phy_plugin)

    pad = air.pad_byte * 4
    stream = bytearray()
    seq = 0
    for _ in range(max(1, int(repeat_bursts))):
        for cmd_id, fields in frame_specs:
            payload = schema.pack_payload(cmd_id, fields)
            stream.extend(pad)
            stream.extend(schema.build_frame(cmd_id, payload, seq=seq & 0xFF))
            seq += 1
    stream.extend(pad)

    bits = codec.encode_stream(bytes(stream), stream_name=stream_name, pad=True)
    nominal_sps = float(sample_rate_hz) / NOMINAL_SYMBOL_RATE_HZ
    use_bt = float(bt) if bt is not None else float(air.bt)
    iq = phy.modulate(
        bits,
        sample_rate_hz=sample_rate_hz,
        bandwidth_hz=float(bandwidth_hz),
        bt=use_bt,
        sps=nominal_sps,
        cfo_hz=cfo_hz,
    )
    return _finalize_artifact(
        iq,
        sample_rate_hz=sample_rate_hz,
        center_freq_hz=center_freq_hz,
        bandwidth_hz=bandwidth_hz,
        amplitude=amplitude,
        air_profile_id=air.profile_id,
        schema_version=schema.version,
        extra_provenance={
            "mode": "info_burst",
            "cmd_ids": [f"0x{c:04X}" for c, _ in frame_specs],
            "repeat_bursts": int(repeat_bursts),
            "cfo_hz": float(cfo_hz),
            "bt": use_bt,
        },
    )


def synthesize_composite_wideband(
    info_artifact: TxWaveformArtifact,
    jam_artifact: TxWaveformArtifact,
    *,
    sample_rate_hz: int = 4_000_000,
    center_freq_hz: int = 434_420_000,
    info_offset_hz: float = -500_000.0,
    jam_offset_hz: float = 500_000.0,
    jsr_db: float = 15.0,
    snr_db: float = 25.0,
    amplitude: float = 0.7,
    seed: int = 42,
) -> TxWaveformArtifact:
    """Combine info and jammer waveforms into one wideband capture at exact JSR/SNR."""
    info_rs = _linear_resample(info_artifact.samples, info_artifact.sample_rate_hz, sample_rate_hz)
    jam_rs = _linear_resample(jam_artifact.samples, jam_artifact.sample_rate_hz, sample_rate_hz)

    n = max(info_rs.size, jam_rs.size)
    info_rep = np.resize(info_rs, n).astype(np.complex128)
    jam_rep = np.resize(jam_rs, n).astype(np.complex128)

    # Normalize each component to unit RMS then apply exact JSR
    info_rms = float(np.sqrt(np.mean(np.abs(info_rep) ** 2))) or 1.0
    jam_rms = float(np.sqrt(np.mean(np.abs(jam_rep) ** 2))) or 1.0
    info_u = info_rep / info_rms
    jam_u = jam_rep / jam_rms

    jam_scale = 10.0 ** (float(jsr_db) / 20.0)
    t = np.arange(n, dtype=np.float64) / float(sample_rate_hz)
    info_shifted = info_u * np.exp(1j * 2.0 * np.pi * float(info_offset_hz) * t)
    jam_shifted = (jam_u * jam_scale) * np.exp(1j * 2.0 * np.pi * float(jam_offset_hz) * t)
    combined = info_shifted + jam_shifted

    # AWGN referenced to info power (so snr_db is info SNR in wideband)
    if snr_db < 120.0:
        rng = np.random.default_rng(seed)
        noise_std = 10.0 ** (-float(snr_db) / 20.0) / np.sqrt(2.0)
        noise = noise_std * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
        combined = combined + noise

    return _finalize_artifact(
        combined.astype(np.complex64),
        sample_rate_hz=sample_rate_hz,
        center_freq_hz=center_freq_hz,
        bandwidth_hz=sample_rate_hz,
        amplitude=amplitude,
        air_profile_id=info_artifact.air_profile_id,
        schema_version=info_artifact.schema_version,
        extra_provenance={
            "mode": "composite_wideband",
            "info_offset_hz": float(info_offset_hz),
            "jam_offset_hz": float(jam_offset_hz),
            "jsr_db": float(jsr_db),
            "snr_db": float(snr_db),
        },
    )
