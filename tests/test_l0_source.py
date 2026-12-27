"""Tests for L0 IQ sources, telemetry scaling, YAML profiles, and AD9361 boundaries."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from rm27_sdr.l0_source import (
    ChannelGainConfig,
    FileReplaySource,
    LdsdrIioSource,
    RfPlan,
    RfSimSource,
    compute_iq_telemetry,
    load_rf_profile,
    validate_ad9361_plan,
)
from rm27_sdr.paths import configs_dir


def test_all_rf_profiles_load_and_validate() -> None:
    profile_dir = configs_dir() / "rf_profiles"
    yamls = sorted(profile_dir.glob("*.yaml"))
    assert len(yamls) == 4
    ids = set()
    for p in yamls:
        prof = load_rf_profile(p)
        ids.add(prof.profile_id)
        assert prof.tx_enabled is False
        assert prof.device_uri == "ip:192.168.3.10"
        assert "red" in prof.teams and "blue" in prof.teams
    assert ids == {
        "rm26_433_single_wideband",
        "rm26_433_dual_rx_split",
        "rm26_433_dual_rx_anc",
        "rm26_433_narrowband_fsm",
    }


def test_ad9361_enforces_shared_lo_rate_bw_and_independent_gains() -> None:
    dual_plan = RfPlan(
        center_freq_hz=433_920_000,
        sample_rate_hz=4_000_000,
        rx_rf_bandwidth_hz=3_600_000,
        lo_offset_hz=400_000,
        channels=(
            ChannelGainConfig(channel=0, gain_control_mode="manual", hardwaregain_db=12.0),
            ChannelGainConfig(channel=1, gain_control_mode="slow_attack", hardwaregain_db=45.0),
        ),
        tx_enabled=False,
    )
    validate_ad9361_plan(dual_plan)

    src = LdsdrIioSource(plan=dual_plan)
    assert src.gr_iio_channel_mask() == [True, True, True, True]

    single_plan = RfPlan(
        center_freq_hz=433_920_000,
        sample_rate_hz=4_000_000,
        rx_rf_bandwidth_hz=3_600_000,
        channels=(ChannelGainConfig(channel=0, gain_control_mode="manual", hardwaregain_db=30.0),),
    )
    assert LdsdrIioSource(plan=single_plan).gr_iio_channel_mask() == [True, True, False, False]

    # Conflicting center_freq_hz between RX1/RX2 must fail
    with pytest.raises(ValueError, match="center_freq_hz"):
        validate_ad9361_plan(
            dual_plan,
            per_channel_overrides={
                0: {"center_freq_hz": 432_200_000},
                1: {"center_freq_hz": 434_920_000},
            },
        )

    # TX enabled forbidden in competition RX-only mode
    tx_plan = RfPlan(
        center_freq_hz=433_920_000,
        sample_rate_hz=1_000_000,
        rx_rf_bandwidth_hz=1_000_000,
        tx_enabled=True,
    )
    with pytest.raises(ValueError, match="RX-only"):
        validate_ad9361_plan(tx_plan)


def test_file_replay_readonly_and_clip_telemetry(tmp_path: Path) -> None:
    n = 1024
    # AD9361 12-bit scale capture with 10% clipped samples
    raw = np.full(n, 200.0 + 0j, dtype=np.complex64)
    raw[:100] = 2048.0 + 0j
    fp = tmp_path / "sample.c64"
    raw.tofile(fp)

    with FileReplaySource(fp, sample_rate_hz=1_000_000, center_freq_hz=434_920_000, full_scale=2048.0) as src:
        chunk = src.read_chunk(512)
        assert chunk is not None
        tel = chunk.telemetry[0]
        assert tel.clip_alarm is True
        assert abs(tel.clip_pct - (100.0 * 100 / 512)) < 0.2
        assert np.max(np.abs(chunk.samples)) <= 1.01

        chunk2 = src.read_chunk(512)
        assert chunk2 is not None
        assert chunk2.telemetry[0].clip_alarm is False
        assert src.read_chunk(512) is None


def test_rf_sim_source_dual_channel_and_telemetry() -> None:
    x = np.vstack([
        np.full(256, 0.25 + 0j, dtype=np.complex64),
        np.full(256, 0.5 + 0j, dtype=np.complex64),
    ])
    with RfSimSource(x, sample_rate_hz=1_000_000, center_freq_hz=433_920_000) as src:
        chunk = src.read_chunk(128)
        assert chunk is not None
        assert chunk.samples.shape == (2, 128)
        assert len(chunk.telemetry) == 2
        assert chunk.telemetry[1].dbfs > chunk.telemetry[0].dbfs

    tel = compute_iq_telemetry(np.zeros(64, dtype=np.complex64), full_scale=1.0, sample_rate_hz=1_000_000, center_freq_hz=433_920_000)
    assert tel.clip_pct == 0.0
    assert tel.clip_alarm is False
