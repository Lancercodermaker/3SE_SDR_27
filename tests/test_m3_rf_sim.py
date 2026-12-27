"""Gate M3 tests: openEMS S-params sanity, GNU Radio channel impairments, ANC, and 6-metric report."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from gnuradio.receiver_app import run_receiver_offline
from rf_sim.channel import (
    ChannelImpairmentConfig,
    apply_adc_nonlinearity,
    apply_gnuradio_channel_impairments,
    simulate_dual_rx_nearfield,
)
from rf_sim.em_openems.analytical_ref import compute_analytical_nearfield_summary, load_venue_profile
from rm27_sdr.l0_source import compute_iq_telemetry
from rm27_sdr.l1_phy import ComplexNlmsAnc
from rm27_sdr.l4_tactical import ReceiverRole
from rm27_sdr.paths import configs_dir, repo_root
from tx_nanosdr import synthesize_composite_wideband, synthesize_info_burst, synthesize_jam_key


def test_analytical_nearfield_matches_venue_geometry() -> None:
    prof = load_venue_profile(configs_dir() / "sim_profiles" / "venue_nearfield_2026.yaml")
    an = compute_analytical_nearfield_summary(prof)
    assert abs(an["dist_a_rx_mm"] - 178.15) < 0.5
    assert abs(an["dist_b_rx_mm"] - 217.20) < 0.5
    assert abs(an["dist_a_b_mm"] - 93.0) < 0.5
    assert 0.24 < an["dist_a_rx_lambda"] < 0.28


def test_openems_s_params_report_physical_sanity() -> None:
    rp = repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_s_params.json"
    if not rp.is_file():
        pytest.skip("openEMS report not generated yet")
    data = json.loads(rp.read_text(encoding="utf-8"))
    assert data["solver"] == "openEMS_FDTD_3D_PML8"
    ys = data["yagi_summary_434mhz"]
    # Passive S-matrix sanity
    assert ys["max_abs_s"] <= 1.05
    assert ys["s_rx_a_db"] < 0.0
    assert ys["s_rx_b_db"] < 0.0
    assert data["dual_probe_anc_metrics"]["condition_number_434mhz"] >= 1.0
    assert (repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_s_params.png").is_file()


def test_gnuradio_channel_impairments_and_adc_clipping() -> None:
    t = np.arange(4096, dtype=np.float64) / 1_000_000.0
    tone = (0.4 * np.exp(1j * 2.0 * np.pi * 50_000.0 * t)).astype(np.complex64)

    cfg = ChannelImpairmentConfig(
        coupling_loss_db=6.0,
        cfo_hz=15_000.0,
        iq_amp_imbalance_db=1.0,
        iq_phase_imbalance_deg=3.0,
        noise_voltage=0.01,
        adc_bits=12,
        adc_full_scale=1.0,
    )
    out = apply_gnuradio_channel_impairments(tone, sample_rate_hz=1_000_000, config=cfg, seed=7)
    assert out.dtype == np.complex64
    # GNU Radio channel_model internal fractional resampler trims 8 history samples
    assert tone.size - 16 <= out.size <= tone.size
    assert np.isfinite(out).all()
    assert float(np.max(np.abs(out))) <= 1.42

    # Overdriven signal clips & triggers clip_alarm
    hot = apply_adc_nonlinearity(np.full(512, 2.5 + 0j, dtype=np.complex64), adc_bits=12, full_scale=1.0, p1db_dbfs=0.0)
    tel = compute_iq_telemetry(hot, full_scale=1.0, sample_rate_hz=1_000_000, center_freq_hz=434_000_000)
    assert tel.clip_alarm is True


def test_impaired_synthetic_waveform_decodes_via_m2_rx_chain() -> None:
    air_path = configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml"
    sch_path = configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml"
    info_art = synthesize_info_burst(
        [(0x0A01, {"heavy_x_cm": 1200, "heavy_y_cm": 300}), (0x0A05, {"sentry_posture": 4})],
        air_profile_path=air_path,
        schema_path=sch_path,
        repeat_bursts=3,
    )
    jam_art = synthesize_jam_key("SimM3K", air_profile_path=air_path, schema_path=sch_path, repeat_frames=8)
    comp = synthesize_composite_wideband(
        info_art,
        jam_art,
        sample_rate_hz=4_000_000,
        center_freq_hz=434_420_000,
        info_offset_hz=-500_000.0,
        jam_offset_hz=+500_000.0,
        jsr_db=8.0,
        snr_db=30.0,
    )
    impaired = apply_gnuradio_channel_impairments(
        comp.samples,
        sample_rate_hz=4_000_000,
        config=ChannelImpairmentConfig(
            coupling_loss_db=18.0,
            cfo_hz=5_000.0,
            iq_amp_imbalance_db=0.4,
            iq_phase_imbalance_deg=1.5,
            noise_voltage=0.015,
            target_rms_dbfs=-16.0,
            adc_bits=12,
            adc_full_scale=1.0,
        ),
        seed=99,
    )
    summary = run_receiver_offline(
        source_type="rf_sim",
        rf_profile_path=configs_dir() / "rf_profiles" / "rm26_433_single_wideband.yaml",
        air_profile_path=air_path,
        protocol_schema_path=sch_path,
        role=ReceiverRole.BOTH,
        rx_team="blue",
        jam_level=1,
        sim_vectors=impaired,
        sample_rate_hz=4_000_000,
        center_freq_hz=434_420_000,
    )
    assert "SimM3K" in summary.decoded_keys
    assert {"0x0A01", "0x0A05"}.issubset(set(summary.decoded_cmd_counts))


def test_phase_c_anc_on_openems_dual_probe_matrix() -> None:
    rp = repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_s_params.json"
    if rp.is_file():
        pairs = json.loads(rp.read_text(encoding="utf-8"))["dual_probe_anc_metrics"]["h_matrix_434mhz_re_im"]
        h_mat = np.array(
            [[complex(*pairs[0][0]), complex(*pairs[0][1])], [complex(*pairs[1][0]), complex(*pairs[1][1])]],
            dtype=np.complex128,
        )
    else:
        h_mat = np.array([[0.25 + 0.05j, 0.18 - 0.04j], [0.10 - 0.08j, 0.28 + 0.02j]], dtype=np.complex128)

    rng = np.random.default_rng(11)
    n = 10000
    t = np.arange(n, dtype=np.float64)
    soi = np.exp(1j * 2.0 * np.pi * 0.011 * t)
    jam = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) / np.sqrt(2.0)
    rx1, rx2 = simulate_dual_rx_nearfield(soi, jam, h_matrix_2x2=h_mat, sample_rate_hz=1_000_000, jsr_db=25.0, snr_db=20.0)
    out = ComplexNlmsAnc(num_taps=1, mu=0.05, eps=1e-6).process(rx1, rx2)
    gain_db = 10.0 * np.log10(float(np.mean(np.abs(rx1[3000:]) ** 2)) / max(float(np.mean(np.abs(out[3000:]) ** 2)), 1e-12))
    assert gain_db >= 15.0


def test_m3_fitting_report_six_metrics_present() -> None:
    jp = repo_root() / "rf_sim" / "fitting" / "reports" / "m3_fitting_metrics.json"
    mp = repo_root() / "docs" / "sim_fitting_report_m3.md"
    if not jp.is_file():
        pytest.skip("Gate M3 fitting report not generated yet")
    data = json.loads(jp.read_text(encoding="utf-8"))
    assert len(data["benchmarks"]) >= 6
    required_keys = {
        "inband_psd_rmse_db",
        "sir_deviation_db",
        "snr_real_db",
        "snr_sim_db",
        "cfo_real_hz",
        "cfo_sim_hz",
        "sps_real",
        "sps_sim",
        "per_real_pct",
        "per_sim_pct",
        "decode_rate_real_pct",
        "decode_rate_sim_pct",
    }
    by_label = {bm["label"]: bm for bm in data["benchmarks"]}
    for bm in data["benchmarks"]:
        assert required_keys.issubset(bm.keys())
        assert abs(bm["sps_diff"]) <= 0.25
        # Every benchmark's fitted synthetic waveform must decode the exact real keys/commands
        assert bm["decoded_keys_sim"] == bm["decoded_keys_real"]
        assert set(bm["decoded_cmds_sim"].keys()) == set(bm["decoded_cmds_real"].keys())
    assert "fcYqTC" in by_label["RX_BLUE (2) [jam+1M]"]["decoded_keys_sim"]
    assert by_label["blue_info_1M"]["sir_deviation_db"] <= 5.0
    assert mp.is_file()
    assert (repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_3d_scene.png").is_file()
    assert (repo_root() / "rf_sim" / "fitting" / "reports" / "m3_psd_overlay.png").is_file()
    assert (repo_root() / "rf_sim" / "fitting" / "reports" / "m3_six_metric_comparison.png").is_file()
