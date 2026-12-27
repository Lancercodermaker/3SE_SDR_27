"""Gate M2 tests for tx_nanosdr safety guardrails, shared L1/L2/L3 synth, and backends."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from rm27_sdr.paths import configs_dir
from tx_nanosdr import (
    ARM_TOKEN,
    FakeTxBackend,
    FileSinkTxBackend,
    SafetyError,
    TxRequestConfig,
    synthesize_composite_wideband,
    synthesize_info_burst,
    synthesize_jam_key,
    validate_iq_samples,
    validate_tx_request,
)


def test_tx_safety_guardrails() -> None:
    cfg = TxRequestConfig(
        uri="ip:192.168.2.1",
        sample_rate_hz=1_000_000,
        center_freq_hz=434_920_000,
        bandwidth_hz=940_000,
        gain_db=-30.0,
        amplitude=0.5,
        duration_s=1.0,
    )
    validate_tx_request(cfg, dry_run=True, arm_token=None)
    with pytest.raises(SafetyError, match="arm token"):
        validate_tx_request(cfg, dry_run=False, arm_token=None)
    validate_tx_request(cfg, dry_run=False, arm_token=ARM_TOKEN)

    bad_gain = TxRequestConfig(uri=cfg.uri, sample_rate_hz=1_000_000, center_freq_hz=434_920_000, bandwidth_hz=940_000, gain_db=5.0)
    with pytest.raises(SafetyError, match="gain"):
        validate_tx_request(bad_gain, dry_run=True, arm_token=None)

    bad_freq = TxRequestConfig(uri=cfg.uri, sample_rate_hz=1_000_000, center_freq_hz=600_000_000, bandwidth_hz=940_000)
    with pytest.raises(SafetyError, match="400-500 MHz"):
        validate_tx_request(bad_freq, dry_run=True, arm_token=None)

    with pytest.raises(SafetyError, match="peak"):
        validate_iq_samples(np.array([1.5 + 0j], dtype=np.complex64))
    with pytest.raises(SafetyError, match="finite"):
        validate_iq_samples(np.array([np.nan + 0j], dtype=np.complex64))


def test_tx_synthesis_and_backends(tmp_path: Path) -> None:
    air_path = configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml"
    sch_path = configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml"

    jam = synthesize_jam_key("fcYqTC", air_profile_path=air_path, schema_path=sch_path, repeat_frames=4)
    assert jam.samples.dtype == np.complex64
    assert float(np.max(np.abs(jam.samples))) <= 0.501
    assert abs(jam.provenance["nominal_symbol_rate_hz"] - (1_000_000.0 / 52.0)) < 1e-9

    info = synthesize_info_burst(
        [
            (0x0A01, {"heavy_x_cm": 1200, "heavy_y_cm": 340, "sentry_x_cm": 2100, "sentry_y_cm": 800}),
            (0x0A04, {"remaining_gold": 400, "total_gold": 1000}),
            (0x0A05, {"sentry_posture": 6, "enemy_fortify_radius_mm": 300}),
        ],
        air_profile_path=air_path,
        schema_path=sch_path,
        repeat_bursts=2,
    )
    comp = synthesize_composite_wideband(info, jam, sample_rate_hz=4_000_000, jsr_db=10.0, snr_db=30.0)
    assert comp.sample_rate_hz == 4_000_000
    assert float(np.max(np.abs(comp.samples))) <= 1.0

    fake = FakeTxBackend()
    fake.transmit(jam, dry_run=True, arm_token=None)
    fake.transmit(jam, dry_run=False, arm_token=ARM_TOKEN)
    fake.stop()
    assert fake.calls == ["dry_run", "transmit", "stop"]

    out_iq = tmp_path / "jam_tx.c64"
    sink = FileSinkTxBackend(out_iq)
    sink.transmit(jam, dry_run=True, arm_token=None)
    assert out_iq.is_file()
    meta = json.loads(sink.meta_path.read_text(encoding="utf-8"))
    assert meta["samples_sha256"] == jam.samples_sha256
