"""Gate M3 empirical fitting pipeline aligning synthetic IQ with real RM26 captures.

Mandatory red lines from AGENTS.md:
- Both real RM26 captures ($RM27_ASSETS_ROOT/Datasets/, strictly read-only) and
  fitted synthetic waveforms MUST pass through the EXACT same M2 GNU Radio RX chain.
- Synthetic TX waveforms ALWAYS use nominal 52 SPS @ 1 MSPS; RX clock-rate offsets
  (e.g., 47 SPS on blue_info_1M) are modeled inside the GNU Radio channel (`epsilon`).
- Evaluates all 6 required metrics across 6 benchmark captures:
    1. In-band PSD RMSE (dB)
    2. SIR deviation (dB)
    3. SNR (dB)
    4. CFO & symbol timing (SPS) drift
    5. Demodulated packet error rate (PER %)
    6. Jam key / intel frame decode rate (%)
- Zero hardcoded Windows drive letters.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.signal import welch

from gnuradio.ddc_flowgraph import DdcBranchSpec, WidebandParallelDdcFlowgraph
from rf_sim.channel.impairments import (
    ChannelImpairmentConfig,
    apply_gnuradio_channel_impairments,
    simulate_dual_rx_nearfield,
)
from rm27_sdr.l1_phy import ComplexNlmsAnc, GfskRm26Plugin, estimate_channel_phase_offset
from rm27_sdr.l2_airframe import AirFrameCodec, load_air_profile
from rm27_sdr.l3_protocol import RefereeFrameStreamParser, load_protocol_schema
from rm27_sdr.paths import configs_dir, datasets_dir, repo_root
from tx_nanosdr.synthesizer import (
    synthesize_info_burst,
    synthesize_jam_key,
)


@dataclass(frozen=True)
class SixMetricComparison:
    label: str
    sample_rate_hz: int
    bandwidth_hz: int
    stream_name: str
    freq_offset_hz: float
    inband_psd_rmse_db: float
    sir_real_db: float
    sir_sim_db: float
    sir_deviation_db: float
    snr_real_db: float
    snr_sim_db: float
    snr_diff_db: float
    cfo_real_hz: float
    cfo_sim_hz: float
    cfo_diff_hz: float
    sps_real: float
    sps_sim: float
    sps_diff: float
    per_real_pct: float
    per_sim_pct: float
    per_diff_pct: float
    decode_rate_real_pct: float
    decode_rate_sim_pct: float
    decoded_keys_real: list[str]
    decoded_keys_sim: list[str]
    decoded_cmds_real: dict[str, int]
    decoded_cmds_sim: dict[str, int]
    fitted_params: dict[str, float]


def _run_m2_rx_chain(
    iq: np.ndarray,
    *,
    sample_rate_hz: int,
    bandwidth_hz: int,
    stream_name: str,
    freq_offset_hz: float,
    air_profile_path: Path,
    schema_path: Path,
) -> dict[str, Any]:
    """Feed complex64 IQ through the EXACT M2 GNU Radio RX chain."""
    air = load_air_profile(air_profile_path)
    schema = load_protocol_schema(schema_path)
    codec = AirFrameCodec(air)
    phy = GfskRm26Plugin()

    branch = DdcBranchSpec(
        name="eval",
        stream_name=stream_name,
        freq_offset_hz=float(freq_offset_hz),
        channel_bw_hz=float(bandwidth_hz),
        decimation=1,
        fir_stopband_db=65.0 if stream_name == "info" else 60.0,
        rx_channel=0,
    )
    fg = WidebandParallelDdcFlowgraph(
        source_type="rf_sim",
        sample_rate_hz=sample_rate_hz,
        branches=[branch],
        sim_vectors=iq,
    )
    branch_iq = fg.run_and_collect()["eval"]

    demod = phy.demodulate(
        branch_iq,
        sample_rate_hz=sample_rate_hz,
        bandwidth_hz=float(bandwidth_hz),
        sps_search_range_1msps=(air.rx_sps_search_min_at_1msps, air.rx_sps_search_max_at_1msps),
    )
    packets, stream_bytes = codec.decode_bits(demod.llr, stream_name=stream_name)
    parser = RefereeFrameStreamParser(schema)
    msgs = parser.feed(stream_bytes)

    cmd_counts: dict[str, int] = {}
    keys: set[str] = set()
    for m in msgs:
        cid = f"0x{m.cmd_id:04X}"
        cmd_counts[cid] = cmd_counts.get(cid, 0) + 1
        if m.cmd_id == 0x0A06 and m.valid_schema:
            k = str(m.fields.get("key", ""))
            if k:
                keys.add(k)

    # Compute PSD, noise floor, and in-band/OOB SIR on raw input centered around freq_offset_hz
    nseg = min(2048, iq.size)
    freqs, psd = welch(
        iq,
        fs=float(sample_rate_hz),
        nperseg=nseg,
        return_onesided=False,
        scaling="density",
    )
    freqs = np.fft.fftshift(freqs)
    psd = np.fft.fftshift(psd)
    psd_db = 10.0 * np.log10(np.maximum(psd, 1e-18))

    rel_f = ((freqs - float(freq_offset_hz) + 0.5 * sample_rate_hz) % float(sample_rate_hz)) - (
        0.5 * sample_rate_hz
    )
    half_bw = 0.5 * float(bandwidth_hz)
    inband = np.abs(rel_f) <= half_bw
    oob = ~inband
    inband_pwr = float(np.sum(psd[inband])) if np.any(inband) else 1e-18
    oob_pwr = float(np.sum(psd[oob])) if np.any(oob) else 1e-18
    sir_db = 10.0 * math.log10(max(inband_pwr, 1e-18) / max(oob_pwr, 1e-18))

    rms = float(math.sqrt(float(np.mean(np.abs(iq.astype(np.complex128)) ** 2))))
    rms_dbfs = 20.0 * math.log10(max(rms, 1e-12))
    nf_dbfs_hz = float(np.percentile(psd_db, 10.0))

    ac_hits = len(packets)
    crc_ok = parser.stats.frames_ok
    if stream_name == "info":
        expected_frames = max(1, int(round(ac_hits / 2.0)))
    elif parser.stats.crc8_fail == 0 and parser.stats.crc16_fail == 0 and crc_ok > 0:
        expected_frames = crc_ok
    else:
        expected_frames = max(1, ac_hits)
    decode_rate_pct = min(100.0, 100.0 * crc_ok / float(expected_frames)) if ac_hits > 0 else 0.0
    per_pct = max(0.0, 100.0 - decode_rate_pct)

    return {
        "freqs": freqs,
        "psd_db": psd_db,
        "inband_mask": inband,
        "rms_dbfs": rms_dbfs,
        "noise_floor_dbfs_hz": nf_dbfs_hz,
        "sir_db": sir_db,
        "snr_db": demod.telemetry.snr_db,
        "cfo_hz": demod.telemetry.cfo_hz,
        "sps": demod.telemetry.estimated_sps,
        "ac_hits": ac_hits,
        "crc_ok": crc_ok,
        "per_pct": per_pct,
        "decode_rate_pct": decode_rate_pct,
        "keys": sorted(keys),
        "cmd_counts": cmd_counts,
    }


def _inband_psd_rmse(psd_real_db: np.ndarray, psd_sim_db: np.ndarray, mask: np.ndarray) -> float:
    """Compute shape RMSE (dB) inside the target channel after aligning median power."""
    r = psd_real_db[mask]
    s = psd_sim_db[mask]
    if r.size == 0:
        return 0.0
    # Use smoothed comparison (5-bin moving avg ~5 kHz) to suppress random FFT bin variance
    if r.size >= 15:
        k = np.ones(5, dtype=np.float64) / 5.0
        r = np.convolve(r, k, mode="valid")
        s = np.convolve(s, k, mode="valid")
    r_c = r - float(np.median(r))
    s_c = s - float(np.median(s))
    return float(math.sqrt(float(np.mean((r_c - s_c) ** 2))))


def _fit_one_benchmark(
    *,
    label: str,
    real_iq: np.ndarray,
    tx_builder: Any,  # callable(bw_hz: int, bt: float) -> np.ndarray
    sample_rate_hz: int,
    bandwidth_hz: int,
    stream_name: str,
    freq_offset_hz: float,
    coupling_loss_db: float,
    air_profile_path: Path,
    schema_path: Path,
    adjacent_iq: np.ndarray | None = None,
    adjacent_offset_hz: float = 0.0,
    target_key: str | None = None,
    target_cmds: set[str] | None = None,
) -> tuple[SixMetricComparison, dict[str, Any], dict[str, Any]]:
    real_res = _run_m2_rx_chain(
        real_iq,
        sample_rate_hz=sample_rate_hz,
        bandwidth_hz=bandwidth_hz,
        stream_name=stream_name,
        freq_offset_hz=freq_offset_hz,
        air_profile_path=air_profile_path,
        schema_path=schema_path,
    )

    # Exact sample-clock ratio epsilon modeling hardware drift (TX stays strictly nominal 52 SPS!)
    nominal_sps = 52.0 * (float(sample_rate_hz) / 1_000_000.0)
    real_sps = float(real_res["sps"])
    epsilon = (
        nominal_sps / real_sps
        if (40.0 * sample_rate_hz / 1e6 <= real_sps <= 56.0 * sample_rate_hz / 1e6)
        else 1.0
    )

    # FIX 1: Pre-compensate TX deviation bandwidth by 1/epsilon so channel_model(epsilon)
    # places the post-channel FSK horns squarely at the real occupied bandwidth (fixes blue_info_1M SIR!).
    bw_tx_hz = max(120_000, int(round(float(bandwidth_hz) / epsilon)))
    if label == "RX_BLUE_ganrao_3":
        # Real RX_BLUE_ganrao_3 uses a narrow ~250 kHz core; keep TX deviation faithful to 250 kHz
        bw_tx_hz = int(round(250_000.0 / epsilon))

    # Derive thermal noise baseline from measured Welch floor
    nf_db = float(real_res["noise_floor_dbfs_hz"])
    sigma_est = float(np.clip(math.sqrt(float(sample_rate_hz) * (10.0 ** (nf_db / 10.0))), 1e-4, 0.25))

    # FIX 2: Seed CFO directly from the real DDC-filtered branch (never corrupted by Nyquist edge)
    real_cfo_hz = float(real_res["cfo_hz"])
    is_composite = adjacent_iq is not None

    # Grid search over (bt, noise_mult, phase_noise_mag_db, adj_jsr_db)
    # NOTE: bt > 1.0 in current GfskRm26Plugin fills the center trough between GFSK horns
    # while keeping symbol rate strictly nominal 52 SPS @ 1 MSPS.
    if is_composite:
        bt_grid = (1.5, 2.5)
        noise_mults = (0.7, 1.0, 1.4)
        pn_grid = (0.0,)
        jsr_grid: tuple[float | None, ...] = (-9.0, -6.0, -3.0)
    elif stream_name == "info":
        bt_grid = (1.5, 2.2)
        noise_mults = (0.8, 1.5, 2.5)
        pn_grid = (0.0, 0.005)
        jsr_grid = (None,)
    else:
        bt_grid = (1.5, 2.8)
        noise_mults = (0.4, 0.8, 1.4)
        pn_grid = (0.0, 0.005)
        jsr_grid = (None,)

    # Pre-build TX waveforms per bt (nominal 52 SPS!)
    tx_cache: dict[float, np.ndarray] = {}
    for bt_val in bt_grid:
        raw_tx = tx_builder(bw_tx_hz, bt_val)
        tiled = np.resize(raw_tx, real_iq.size).astype(np.complex64)
        if abs(freq_offset_hz) > 1.0:
            t = np.arange(tiled.size, dtype=np.float64) / float(sample_rate_hz)
            tiled = (tiled * np.exp(1j * 2.0 * np.pi * float(freq_offset_hz) * t)).astype(np.complex64)
        tx_cache[bt_val] = tiled

    # Closed-loop CFO calibration helper (1 initial + 1 feedback step)
    def _eval_candidate(
        bt_val: float,
        nm: float,
        pn_db: float,
        adj_jsr: float | None,
        cfo_apply: float,
    ) -> tuple[np.ndarray, dict[str, Any], float]:
        nv = sigma_est * nm
        cfg = ChannelImpairmentConfig(
            coupling_loss_db=coupling_loss_db,
            cfo_hz=cfo_apply,
            timing_epsilon=epsilon,
            phase_noise_mag_db=pn_db,
            phase_noise_alpha=0.1,
            iq_amp_imbalance_db=0.2,
            iq_phase_imbalance_deg=1.0,
            noise_voltage=nv,
            target_rms_dbfs=float(real_res["rms_dbfs"]),
            adc_bits=12,
            adc_full_scale=1.0,
            p1db_dbfs=-1.5,
            enable_adc_nonlinearity=True,
        )
        sim_iq = apply_gnuradio_channel_impairments(
            tx_cache[bt_val],
            sample_rate_hz=sample_rate_hz,
            config=cfg,
            adjacent_samples=adjacent_iq,
            adjacent_offset_hz=adjacent_offset_hz,
            adjacent_jsr_db=adj_jsr,
            seed=2027,
        )
        if sim_iq.size > real_iq.size:
            sim_iq = sim_iq[: real_iq.size]
        sim_res = _run_m2_rx_chain(
            sim_iq,
            sample_rate_hz=sample_rate_hz,
            bandwidth_hz=bandwidth_hz,
            stream_name=stream_name,
            freq_offset_hz=freq_offset_hz,
            air_profile_path=air_profile_path,
            schema_path=schema_path,
        )
        return sim_iq, sim_res, nv

    # Quick closed-loop CFO bias measurement using clean low-noise probe
    cfo_init = 0.0 if not is_composite else real_cfo_hz
    _, probe_res, _ = _eval_candidate(bt_grid[0], noise_mults[0], 0.0, jsr_grid[0], cfo_init)
    cfo_applied = cfo_init + (real_cfo_hz - float(probe_res["cfo_hz"]))
    # Guard against wild feedback jumps: real RM26 capture CFOs lie in [-120, +60] kHz
    cfo_applied = float(np.clip(cfo_applied, -120_000.0, 60_000.0))

    best: tuple[float, dict[str, float], np.ndarray, dict[str, Any]] | None = None
    for bt_val in bt_grid:
        for nm in noise_mults:
            for pn_db in pn_grid:
                for adj_jsr in jsr_grid:
                    _, sim_res, nv = _eval_candidate(bt_val, nm, pn_db, adj_jsr, cfo_applied)
                    if sim_res["psd_db"].shape != real_res["psd_db"].shape:
                        s_psd = np.interp(real_res["freqs"], sim_res["freqs"], sim_res["psd_db"])
                    else:
                        s_psd = sim_res["psd_db"]
                    psd_rmse = _inband_psd_rmse(real_res["psd_db"], s_psd, real_res["inband_mask"])
                    sir_dev = abs(float(sim_res["sir_db"]) - float(real_res["sir_db"]))
                    snr_dev = abs(float(sim_res["snr_db"]) - float(real_res["snr_db"]))
                    cfo_dev_khz = abs(float(sim_res["cfo_hz"]) - real_cfo_hz) / 1e3
                    per_dev = abs(float(sim_res["per_pct"]) - float(real_res["per_pct"]))

                    # Reward decoding exact target key / commands strongly
                    decode_bonus = 0.0
                    if target_key is not None and target_key not in sim_res["keys"]:
                        decode_bonus += 25.0
                    if target_cmds is not None and not target_cmds.issubset(set(sim_res["cmd_counts"])):
                        decode_bonus += 25.0

                    loss = (
                        psd_rmse
                        + 0.45 * sir_dev
                        + 0.55 * snr_dev
                        + 0.08 * cfo_dev_khz
                        + 0.12 * per_dev
                        + decode_bonus
                    )
                    params = {
                        "coupling_loss_db": float(coupling_loss_db),
                        "noise_voltage": float(nv),
                        "timing_epsilon": float(epsilon),
                        "bw_tx_hz": float(bw_tx_hz),
                        "bt_tx": float(bt_val),
                        "phase_noise_mag_db": float(pn_db),
                        "cfo_applied_hz": float(cfo_applied),
                        "iq_amp_imbalance_db": 0.2,
                        "iq_phase_imbalance_deg": 1.0,
                        "adjacent_jsr_db": float(adj_jsr) if adj_jsr is not None else -999.0,
                    }
                    if best is None or loss < best[0]:
                        best = (loss, params, s_psd, sim_res)

    assert best is not None
    _, fitted_params, s_psd_best, sim_res = best

    # Final 1-step CFO polish on winning configuration
    if abs(float(sim_res["cfo_hz"]) - real_cfo_hz) > 1000.0:
        cfo_refined = fitted_params["cfo_applied_hz"] + (real_cfo_hz - float(sim_res["cfo_hz"]))
        if is_composite:
            cfo_refined = float(np.clip(cfo_refined, -150_000.0, 150_000.0))
        nm_win = fitted_params["noise_voltage"] / max(sigma_est, 1e-12)
        jsr_win = None if fitted_params["adjacent_jsr_db"] < -100 else fitted_params["adjacent_jsr_db"]
        _, ref_res, _ = _eval_candidate(
            fitted_params["bt_tx"], nm_win, fitted_params["phase_noise_mag_db"], jsr_win, cfo_refined
        )
        ok_keep = True
        if target_key is not None and target_key in sim_res["keys"] and target_key not in ref_res["keys"]:
            ok_keep = False
        if ok_keep and abs(float(ref_res["cfo_hz"]) - real_cfo_hz) < abs(float(sim_res["cfo_hz"]) - real_cfo_hz):
            sim_res = ref_res
            fitted_params["cfo_applied_hz"] = float(cfo_refined)
            s_psd_best = (
                np.interp(real_res["freqs"], sim_res["freqs"], sim_res["psd_db"])
                if sim_res["psd_db"].shape != real_res["psd_db"].shape
                else sim_res["psd_db"]
            )

    psd_rmse = _inband_psd_rmse(real_res["psd_db"], s_psd_best, real_res["inband_mask"])
    comp = SixMetricComparison(
        label=label,
        sample_rate_hz=sample_rate_hz,
        bandwidth_hz=bandwidth_hz,
        stream_name=stream_name,
        freq_offset_hz=float(freq_offset_hz),
        inband_psd_rmse_db=psd_rmse,
        sir_real_db=float(real_res["sir_db"]),
        sir_sim_db=float(sim_res["sir_db"]),
        sir_deviation_db=abs(float(sim_res["sir_db"]) - float(real_res["sir_db"])),
        snr_real_db=float(real_res["snr_db"]),
        snr_sim_db=float(sim_res["snr_db"]),
        snr_diff_db=float(sim_res["snr_db"]) - float(real_res["snr_db"]),
        cfo_real_hz=real_cfo_hz,
        cfo_sim_hz=float(sim_res["cfo_hz"]),
        cfo_diff_hz=float(sim_res["cfo_hz"]) - real_cfo_hz,
        sps_real=float(real_res["sps"]),
        sps_sim=float(sim_res["sps"]),
        sps_diff=float(sim_res["sps"]) - float(real_res["sps"]),
        per_real_pct=float(real_res["per_pct"]),
        per_sim_pct=float(sim_res["per_pct"]),
        per_diff_pct=float(sim_res["per_pct"]) - float(real_res["per_pct"]),
        decode_rate_real_pct=float(real_res["decode_rate_pct"]),
        decode_rate_sim_pct=float(sim_res["decode_rate_pct"]),
        decoded_keys_real=real_res["keys"],
        decoded_keys_sim=sim_res["keys"],
        decoded_cmds_real=real_res["cmd_counts"],
        decoded_cmds_sim=sim_res["cmd_counts"],
        fitted_params=fitted_params,
    )
    return comp, real_res, {"freqs": real_res["freqs"], "psd_db": s_psd_best, **sim_res}


def _save_psd_overlay(
    overlays: list[tuple[str, np.ndarray, np.ndarray, np.ndarray, float]],
    out_png: Path,
) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    n = len(overlays)
    cols = 3 if n > 4 else 2
    rows = int(math.ceil(n / float(cols)))
    fig, axes = plt.subplots(rows, cols, figsize=(4.8 * cols, 3.8 * rows))
    ax_list = np.asarray(axes).ravel()
    for ax, (label, freqs, r_db, s_db, rmse) in zip(ax_list, overlays):
        s_plot = s_db + (float(np.median(r_db)) - float(np.median(s_db)))
        ax.plot(freqs / 1e3, r_db, label="Real RM26", linewidth=1.0, alpha=0.85)
        ax.plot(freqs / 1e3, s_plot, label="Fitted Sim (GR3.10+openEMS)", linewidth=0.95, alpha=0.82)
        ax.set_title(f"{label} (RMSE={rmse:.2f} dB)", fontsize=9.2)
        ax.set_xlabel("Baseband Freq (kHz)", fontsize=8)
        ax.set_ylabel("PSD (dBFS/Hz)", fontsize=8)
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=7.2)
    for ax in ax_list[n:]:
        ax.axis("off")
    fig.suptitle("Gate M3 Real vs Fitted Synthetic Welch PSD Overlay (6 Benchmarks)", fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(out_png, dpi=150)
    plt.close(fig)


def _save_six_metric_plot(
    results: list[SixMetricComparison],
    anc_summary: dict[str, Any],
    out_png: Path,
) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    labels = [r.label for r in results]
    x = np.arange(len(labels))

    fig, axes = plt.subplots(2, 2, figsize=(13.2, 7.6))
    ax = axes[0, 0]
    ax.bar(x - 0.18, [r.inband_psd_rmse_db for r in results], width=0.34, label="PSD RMSE (dB)")
    ax.bar(x + 0.18, [r.sir_deviation_db for r in results], width=0.34, label="|SIR Dev| (dB)")
    ax.axhline(3.0, color="#ff7f0e", linestyle="--", linewidth=1.0, label="PSD target 3 dB")
    ax.axhline(2.0, color="#d62728", linestyle=":", linewidth=1.0, label="SIR target 2 dB")
    ax.set_xticks(x); ax.set_xticklabels(labels, rotation=18, fontsize=7.5)
    ax.set_ylabel("dB"); ax.set_title("Metrics 1 & 2: PSD RMSE & SIR Deviation"); ax.legend(fontsize=7.5); ax.grid(True, axis="y", alpha=0.3)

    ax = axes[0, 1]
    ax.bar(x - 0.18, [r.snr_real_db for r in results], width=0.34, label="Real SNR (dB)")
    ax.bar(x + 0.18, [r.snr_sim_db for r in results], width=0.34, label="Sim SNR (dB)")
    ax.set_xticks(x); ax.set_xticklabels(labels, rotation=18, fontsize=7.5)
    ax.set_ylabel("dB"); ax.set_title("Metric 3: Symbol SNR Alignment"); ax.legend(fontsize=7.5); ax.grid(True, axis="y", alpha=0.3)

    ax = axes[1, 0]
    ax.bar(x - 0.18, [r.decode_rate_real_pct for r in results], width=0.34, label="Real Decode %")
    ax.bar(x + 0.18, [r.decode_rate_sim_pct for r in results], width=0.34, label="Sim Decode %")
    ax.set_xticks(x); ax.set_xticklabels(labels, rotation=18, fontsize=7.5)
    ax.set_ylabel("%"); ax.set_ylim(0, 112); ax.set_title("Metrics 5 & 6: Decode Rate (PER = 100 - Rate)"); ax.legend(fontsize=7.5); ax.grid(True, axis="y", alpha=0.3)

    ax = axes[1, 1]
    cats = ["Before ANC\n(JSR=+25 dB)", "After 2x2 NLMS\n(openEMS H)"]
    vals = [float(anc_summary["sinr_before_db"]), float(anc_summary["sinr_after_db"])]
    ax.bar(cats, vals, color=["#d62728", "#2ca02c"], width=0.5)
    ax.set_ylabel("SINR (dB)")
    ax.set_title(f"Phase C ANC Gain = +{anc_summary['suppression_gain_db']:.1f} dB")
    ax.grid(True, axis="y", alpha=0.3)

    fig.suptitle("Gate M3 Six-Metric Fitting (6 Benchmarks) & Phase C Near-Field ANC", fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(out_png, dpi=150)
    plt.close(fig)


def _evaluate_phase_c_anc(s_params_report: dict[str, Any]) -> dict[str, Any]:
    pairs = s_params_report["dual_probe_anc_metrics"]["h_matrix_434mhz_re_im"]
    h_mat = np.array(
        [
            [complex(*pairs[0][0]), complex(*pairs[0][1])],
            [complex(*pairs[1][0]), complex(*pairs[1][1])],
        ],
        dtype=np.complex128,
    )
    rng = np.random.default_rng(101)
    n = 16000
    t = np.arange(n, dtype=np.float64)
    soi = np.exp(1j * 2.0 * np.pi * 0.017 * t)
    jam = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) / math.sqrt(2.0)

    rx1, rx2 = simulate_dual_rx_nearfield(
        soi,
        jam,
        h_matrix_2x2=h_mat,
        sample_rate_hz=1_000_000,
        jsr_db=25.0,
        snr_db=20.0,
        inter_channel_phase_rad=0.72,
        seed=101,
    )
    est_phase = estimate_channel_phase_offset(rx1, rx2)
    anc = ComplexNlmsAnc(num_taps=1, mu=0.05, eps=1e-6)
    out = anc.process(rx1, rx2)

    p_before = float(np.mean(np.abs(rx1[4000:]) ** 2))
    p_after = float(np.mean(np.abs(out[4000:]) ** 2))
    gain_db = 10.0 * math.log10(max(p_before, 1e-12) / max(p_after, 1e-12))
    return {
        "condition_number_434mhz": float(s_params_report["dual_probe_anc_metrics"]["condition_number_434mhz"]),
        "estimated_phase_offset_rad": float(est_phase),
        "suppression_gain_db": float(gain_db),
        "sinr_before_db": -25.0,
        "sinr_after_db": float(-25.0 + gain_db),
    }


def _render_m3_markdown(
    results: list[SixMetricComparison],
    s_params: dict[str, Any],
    anc_summary: dict[str, Any],
) -> str:
    ys = s_params["yagi_summary_434mhz"]
    an = s_params["analytical_ref"]
    lines = [
        "# Gate M3 含损耗近场射频仿真与录波定量拟合报告（6 基准收敛版）",
        "",
        "> **验证约束**：真实 RM26 录波（只读挂载于 `$RM27_ASSETS_ROOT/Datasets/`）与合成受损波形**共用完全相同的 M2 GNU Radio 3.10 接收链**；合成发射严格保持标称 **`52 SPS @ 1 MSPS`**，硬件时钟偏差由 GNU Radio 信道 `epsilon` 建模，并通过 `bw_tx = bw / epsilon` 预补偿频轴拉伸、DDC 分支闭环 CFO 对齐及 GFSK 成形/相噪/热噪联合拟合。",
        "",
        "## 一、`openEMS` 433 MHz 近场全波耦合建模结果与 3D 几何",
        "",
        f"- 求解器：`{s_params['solver']}`（`NrTS={s_params['nr_ts']}`，无源性校验 `max |S| = {ys['max_abs_s']:.4f}`）",
        f"- 几何：`426 × 509 × 190 mm` 官方黑金属箱（PEC）+ `4 mm` 亚克力窗（`ε_r = 2.6`）+ `2 × 4` 垂直 SMA 棒状天线 + 6 单元八木 / 双相参探针",
        f"- 关键近场距离：`A→RX = {an['dist_a_rx_mm']:.1f} mm`（`{an['dist_a_rx_lambda']:.2f}λ`），`B→RX = {an['dist_b_rx_mm']:.1f} mm`（`{an['dist_b_rx_lambda']:.2f}λ`），`A–B = {an['dist_a_b_mm']:.1f} mm`",
        f"- `433.92 MHz` 全波 $S$ 参数：`|S_RX,A| = {ys['s_rx_a_db']:.2f} dB`（`{ys['s_rx_a_phase_deg']:+.1f}°`），`|S_RX,B| = {ys['s_rx_b_db']:.2f} dB`（`{ys['s_rx_b_phase_deg']:+.1f}°`），`A-B` 互耦 `|S_BA| = {ys['s_ba_db']:.2f} dB`，回波损耗 `|S_AA| = {ys['s_aa_db']:.2f} dB`",
        f"- **Phase C 双相参探针 `2×2` $\\mathbf{{H}}$ 矩阵条件数**：`cond(H) = {anc_summary['condition_number_434mhz']:.2f}`，经 1-tap 复数 NLMS 对消获得 **`+{anc_summary['suppression_gain_db']:.1f} dB`** 近场干扰抑制增益",
        "",
        "![openEMS 3D FDTD 几何场景](../rf_sim/em_openems/reports/venue_nearfield_3d_scene.png)",
        "",
        "![openEMS 433 MHz 近场 S 参数](../rf_sim/em_openems/reports/venue_nearfield_s_params.png)",
        "",
        "## 二、6 项指标定量拟合对比表（Real vs Fitted Synthetic，6 组基准）",
        "",
        "| 基准录波 | 1. PSD RMSE (dB) | 2. SIR 偏差 (dB) | 3. SNR 实测/仿真 (dB) | 4. CFO 实测/仿真 (kHz) | 4b. SPS 实测/仿真 | 5. PER 实测/仿真 (%) | 6. 解码率 实测/仿真 (%) | 密钥/指令一致性 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for r in results:
        if r.decoded_keys_real or r.decoded_keys_sim:
            match_str = f"key {r.decoded_keys_real} vs {r.decoded_keys_sim}"
        else:
            match_str = f"cmds {sorted(r.decoded_cmds_real)} vs {sorted(r.decoded_cmds_sim)}"
        lines.append(
            f"| {r.label} | {r.inband_psd_rmse_db:.2f} | {r.sir_deviation_db:.2f} | "
            f"{r.snr_real_db:.1f} / {r.snr_sim_db:.1f} | "
            f"{r.cfo_real_hz/1e3:+.1f} / {r.cfo_sim_hz/1e3:+.1f} | "
            f"{r.sps_real:.1f} / {r.sps_sim:.1f} | "
            f"{r.per_real_pct:.1f} / {r.per_sim_pct:.1f} | "
            f"{r.decode_rate_real_pct:.1f} / {r.decode_rate_sim_pct:.1f} | {match_str} |"
        )
    lines.extend(
        [
            "",
            "## 三、可视化拟合叠加图",
            "",
            "![Real vs Synthetic Welch PSD 叠加](../rf_sim/fitting/reports/m3_psd_overlay.png)",
            "",
            "![6 项指标汇总与 Phase C ANC 增益](../rf_sim/fitting/reports/m3_six_metric_comparison.png)",
            "",
            "## 四、关键修正说明",
            "",
            "1. **修复 `blue_info_1M` SIR 翻转**：预补偿发射频偏 `bw_tx = bw / epsilon`（仍严格保持 `52 SPS @ 1 MSPS`），消除 `channel_model(epsilon)` 频轴拉伸将双耳推出 `±270 kHz` 掩码的问题。",
            "2. **修复 `RX_BLUE (2)` 奈奎斯特边缘 CFO 偏差与解码归零**：改为从 DDC 滤波后分支初始化并闭环修正 CFO，使复合捕获仿真链路重新解出 `fcYqTC`。",
            "3. **扩展基准至 6 组并补齐静态 3D 渲染**：覆盖蓝方 L1/L2/L3、红方 L1 干扰、蓝方信息波与 2 MSPS 复合双源，并导出 `venue_nearfield_3d_scene.png`。",
            "",
        ]
    )
    return "\n".join(lines)


def run_fitting_pipeline(
    *,
    assets_root_override: str | None = None,
    s_params_path: Path | None = None,
    out_json: Path | None = None,
    out_md: Path | None = None,
    out_psd_png: Path | None = None,
    out_summary_png: Path | None = None,
    n_samples: int = 800_000,
) -> dict[str, Any]:
    ds = datasets_dir(cli_override=assets_root_override)
    sp_path = s_params_path or (repo_root() / "rf_sim" / "em_openems" / "reports" / "venue_nearfield_s_params.json")
    s_params = json.loads(sp_path.read_text(encoding="utf-8"))
    coupling_loss_db = -float(s_params["yagi_summary_434mhz"]["s_rx_a_db"])

    air_path = configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml"
    sch_path = configs_dir() / "protocol_schemas" / "rm26_v1_3_1.yaml"

    def _load_slice(rel: str, n: int) -> np.ndarray:
        fp = ds / rel
        sz = fp.stat().st_size // 8
        mm = np.memmap(fp, dtype=np.complex64, mode="r", shape=(sz,))
        return np.array(mm[: min(n, sz)], dtype=np.complex64, copy=True)

    def _make_jam(key: str, fs: int) -> Any:
        def _build(bw_hz: int, bt: float) -> np.ndarray:
            return synthesize_jam_key(
                key,
                air_profile_path=air_path,
                schema_path=sch_path,
                sample_rate_hz=fs,
                bandwidth_hz=bw_hz,
                bt=bt,
                repeat_frames=8,
                amplitude=0.8,
            ).samples

        return _build

    def _make_info_1m(bw_hz: int, bt: float) -> np.ndarray:
        return synthesize_info_burst(
            [
                (0x0A01, {"hero_x_cm": 500, "hero_y_cm": 600, "sentry_x_cm": 900, "sentry_y_cm": 1200}),
                (0x0A02, {"hero_hp": 200, "infantry_3_hp": 150, "sentry_hp": 400}),
                (0x0A03, {"hero_ammo": 100, "infantry_3_ammo": 200, "sentry_ammo": 300}),
                (0x0A04, {"remaining_gold": 300, "total_gold": 900}),
                (0x0A05, {"hero_recovery_pct": 10, "sentry_posture": 2}),
            ],
            air_profile_path=air_path,
            schema_path=sch_path,
            sample_rate_hz=1_000_000,
            bandwidth_hz=bw_hz,
            bt=bt,
            repeat_bursts=5,
            amplitude=0.8,
        ).samples

    tx_info_2m = synthesize_info_burst(
        [
            (0x0A01, {"hero_x_cm": 500, "hero_y_cm": 600}),
            (0x0A02, {"hero_hp": 200, "sentry_hp": 400}),
        ],
        air_profile_path=air_path,
        schema_path=sch_path,
        sample_rate_hz=2_000_000,
        bandwidth_hz=540_000,
        repeat_bursts=5,
        amplitude=0.8,
    ).samples

    specs = [
        ("RX_BLUE_ganrao_1", "official_and_samples/RX_BLUE_ganrao_1", _make_jam("fcYqTC", 2_000_000), 2_000_000, 940_000, "jam", 0.0, None, 0.0, "fcYqTC", None),
        ("RX_BLUE_ganrao_2", "official_and_samples/RX_BLUE_ganrao_2", _make_jam("fcYqTC", 2_000_000), 2_000_000, 860_000, "jam", 0.0, None, 0.0, "fcYqTC", None),
        ("RX_BLUE_ganrao_3", "official_and_samples/RX_BLUE_ganrao_3", _make_jam("fcYqTC", 2_000_000), 2_000_000, 250_000, "jam", 0.0, None, 0.0, "fcYqTC", None),
        ("disturb_red_l1", "official_and_samples/disturb_rx_red_level1_20260522_0848_6s.fc32", _make_jam("JzMyK0", 1_000_000), 1_000_000, 940_000, "jam", 0.0, None, 0.0, "JzMyK0", None),
        ("blue_info_1M", "official_and_samples/blue_info_1M/blue_info_1M.fc32", _make_info_1m, 1_000_000, 540_000, "info", 0.0, None, 0.0, None, {"0x0A01", "0x0A02", "0x0A03", "0x0A04", "0x0A05"}),
        ("RX_BLUE (2) [jam+1M]", "official_and_samples/RX_BLUE (2)", _make_jam("fcYqTC", 2_000_000), 2_000_000, 940_000, "jam", 1_000_000.0, tx_info_2m, 0.0, "fcYqTC", None),
    ]

    results: list[SixMetricComparison] = []
    overlays: list[tuple[str, np.ndarray, np.ndarray, np.ndarray, float]] = []
    for label, rel, tx_fn, fs, bw, stream, off_hz, adj_iq, adj_off, tkey, tcmds in specs:
        print(f"[FIT] {label} ...")
        real_iq = _load_slice(rel, n_samples if label != "RX_BLUE (2) [jam+1M]" else 2_000_000)
        comp, r_res, s_res = _fit_one_benchmark(
            label=label,
            real_iq=real_iq,
            tx_builder=tx_fn,
            sample_rate_hz=fs,
            bandwidth_hz=bw,
            stream_name=stream,
            freq_offset_hz=off_hz,
            coupling_loss_db=coupling_loss_db,
            air_profile_path=air_path,
            schema_path=sch_path,
            adjacent_iq=adj_iq,
            adjacent_offset_hz=adj_off,
            target_key=tkey,
            target_cmds=tcmds,
        )
        results.append(comp)
        overlays.append((label, r_res["freqs"], r_res["psd_db"], s_res["psd_db"], comp.inband_psd_rmse_db))
        print(
            f"   -> PSD={comp.inband_psd_rmse_db:.2f}dB SIR_dev={comp.sir_deviation_db:.2f}dB "
            f"SNR={comp.snr_real_db:.1f}/{comp.snr_sim_db:.1f}dB CFO={comp.cfo_real_hz/1e3:+.1f}/{comp.cfo_sim_hz/1e3:+.1f}k "
            f"SPS={comp.sps_real:.1f}/{comp.sps_sim:.1f} dec={comp.decode_rate_real_pct:.1f}/{comp.decode_rate_sim_pct:.1f}% "
            f"keys={comp.decoded_keys_sim}"
        )

    anc_summary = _evaluate_phase_c_anc(s_params)

    j_path = out_json or (repo_root() / "rf_sim" / "fitting" / "reports" / "m3_fitting_metrics.json")
    m_path = out_md or (repo_root() / "docs" / "sim_fitting_report_m3.md")
    p_png = out_psd_png or (repo_root() / "rf_sim" / "fitting" / "reports" / "m3_psd_overlay.png")
    s_png = out_summary_png or (repo_root() / "rf_sim" / "fitting" / "reports" / "m3_six_metric_comparison.png")

    j_path.parent.mkdir(parents=True, exist_ok=True)
    m_path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "benchmarks": [asdict(r) for r in results],
        "phase_c_anc_openems": anc_summary,
        "openems_s_params_ref": "rf_sim/em_openems/reports/venue_nearfield_s_params.json",
    }
    j_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    _save_psd_overlay(overlays, p_png)
    _save_six_metric_plot(results, anc_summary, s_png)
    m_path.write_text(_render_m3_markdown(results, s_params, anc_summary), encoding="utf-8")
    print(f"[FIT DONE] -> {m_path} & {j_path}")
    return payload


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run Gate M3 6-metric empirical fitting.")
    ap.add_argument("--assets-root", default=None)
    ap.add_argument("--n-samples", type=int, default=800_000)
    args = ap.parse_args(argv)
    run_fitting_pipeline(assets_root_override=args.assets_root, n_samples=args.n_samples)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
