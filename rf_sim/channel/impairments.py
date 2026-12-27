"""GNU Radio 3.10 channel impairment chain modeling lossy near-field & AD9361 front-end.

Models:
- Near-field / path coupling loss (from openEMS |S21|)
- Multipath fading taps
- CFO and sample-clock timing drift (`epsilon`)
- LO phase noise (reciprocal mixing) via `channels.phase_noise_gen`
- I/Q gain/phase imbalance via `channels.iqbal_gen`
- Adjacent-channel interference at arbitrary offset & JSR
- AD9361 receiver thermal noise, soft P1dB tanh saturation, 12-bit quantization, and clipping
"""

from __future__ import annotations

import importlib
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np


def _import_system_gnuradio_channels() -> tuple[Any, Any, Any, Any]:
    """Import system GNU Radio (gr, blocks, filter, channels) avoiding repo-dir shadowing."""
    repo_parent = str(Path(__file__).resolve().parents[2])
    orig_path = list(sys.path)
    filtered = [
        p for p in orig_path if p not in ("", ".") and str(Path(p).resolve()) != repo_parent
    ]
    cached_pkg = sys.modules.get("gnuradio")
    shadowed = (
        cached_pkg is not None
        and hasattr(cached_pkg, "__file__")
        and cached_pkg.__file__ is not None
        and str(Path(cached_pkg.__file__).resolve()).startswith(repo_parent)
    )
    saved_modules: dict[str, Any] = {}
    try:
        if shadowed:
            for k in list(sys.modules.keys()):
                if k == "gnuradio" or k.startswith("gnuradio."):
                    saved_modules[k] = sys.modules.pop(k)
        sys.path = filtered
        gr = importlib.import_module("gnuradio.gr")
        gr_blocks = importlib.import_module("gnuradio.blocks")
        gr_filter = importlib.import_module("gnuradio.filter")
        gr_channels = importlib.import_module("gnuradio.channels")
        return gr, gr_blocks, gr_filter, gr_channels
    finally:
        sys.path = orig_path
        if shadowed:
            for k in list(sys.modules.keys()):
                if k == "gnuradio" or k.startswith("gnuradio."):
                    del sys.modules[k]
            sys.modules.update(saved_modules)


@dataclass(frozen=True)
class ChannelImpairmentConfig:
    coupling_loss_db: float = 0.0
    multipath_taps: tuple[complex, ...] = (1.0 + 0j,)
    cfo_hz: float = 0.0
    timing_epsilon: float = 1.0  # RX/TX sample clock ratio (e.g., 52/47 for drifted capture)
    phase_noise_mag_db: float = 0.0  # 0.0 disables phase_noise_gen; e.g., 0.005 rad rms equiv
    phase_noise_alpha: float = 0.1
    iq_amp_imbalance_db: float = 0.0
    iq_phase_imbalance_deg: float = 0.0
    noise_voltage: float = 0.0
    target_rms_dbfs: float | None = None
    rx_gain_db: float = 0.0
    adc_bits: int = 12
    adc_full_scale: float = 1.0
    p1db_dbfs: float = -1.5
    enable_adc_nonlinearity: bool = True


def apply_adc_nonlinearity(
    samples: np.ndarray,
    *,
    adc_bits: int = 12,
    full_scale: float = 1.0,
    p1db_dbfs: float = -1.5,
) -> np.ndarray:
    """Apply smooth P1dB tanh saturation, uniform N-bit quantization, and rail clipping."""
    x = np.asarray(samples, dtype=np.complex64)
    if x.size == 0:
        return x.copy()
    fs = float(full_scale)
    sat_level = fs * (10.0 ** (float(p1db_dbfs) / 20.0)) * 1.65
    mag = np.abs(x).astype(np.float64)
    # Soft compression on envelope magnitude preserving phase
    compressed_mag = sat_level * np.tanh(mag / max(sat_level, 1e-12))
    scale = np.where(mag > 1e-12, compressed_mag / np.maximum(mag, 1e-12), 1.0)
    y = x * scale.astype(np.float32)

    # Hard rail clipping
    re = np.clip(y.real, -fs, fs)
    im = np.clip(y.imag, -fs, fs)

    # Uniform AD9361 N-bit signed quantization (e.g., 12-bit -> 2048 levels per sign)
    levels = float(1 << (int(adc_bits) - 1))
    q = fs / levels
    re_q = np.rint(re / q) * q
    im_q = np.rint(im / q) * q
    return (np.clip(re_q, -fs, fs) + 1j * np.clip(im_q, -fs, fs)).astype(np.complex64)


def apply_gnuradio_channel_impairments(
    samples: np.ndarray,
    *,
    sample_rate_hz: int,
    config: ChannelImpairmentConfig,
    adjacent_samples: np.ndarray | None = None,
    adjacent_offset_hz: float = 0.0,
    adjacent_jsr_db: float | None = None,
    seed: int = 42,
) -> np.ndarray:
    """Pass complex baseband IQ through a real GNU Radio 3.10 impairment chain."""
    gr, gr_blocks, gr_filter, gr_channels = _import_system_gnuradio_channels()
    fs = float(sample_rate_hz)
    x = np.asarray(samples, dtype=np.complex64).ravel()
    if x.size == 0:
        return x.copy()

    # Apply coupling loss + RX gain or normalize to target_rms_dbfs
    rms = float(math.sqrt(float(np.mean(np.abs(x.astype(np.complex128)) ** 2)))) or 1.0
    if config.target_rms_dbfs is not None:
        desired_rms = config.adc_full_scale * (10.0 ** (float(config.target_rms_dbfs) / 20.0))
        x_scaled = (x * np.float32(desired_rms / rms)).astype(np.complex64)
    else:
        gain_lin = 10.0 ** ((float(config.rx_gain_db) - float(config.coupling_loss_db)) / 20.0)
        x_scaled = (x * np.float32(gain_lin)).astype(np.complex64)

    # Optionally mix adjacent-channel interferer at exact JSR relative to primary
    if adjacent_samples is not None and adjacent_jsr_db is not None:
        adj = np.asarray(adjacent_samples, dtype=np.complex64).ravel()
        adj = np.resize(adj, x_scaled.size)
        pri_rms = float(math.sqrt(float(np.mean(np.abs(x_scaled.astype(np.complex128)) ** 2)))) or 1.0
        adj_rms = float(math.sqrt(float(np.mean(np.abs(adj.astype(np.complex128)) ** 2)))) or 1.0
        target_adj_rms = pri_rms * (10.0 ** (float(adjacent_jsr_db) / 20.0))
        t = np.arange(x_scaled.size, dtype=np.float64) / fs
        adj_shifted = (adj * (target_adj_rms / adj_rms)) * np.exp(
            1j * 2.0 * np.pi * float(adjacent_offset_hz) * t
        )
        x_scaled = (x_scaled + adj_shifted.astype(np.complex64)).astype(np.complex64)

    tb = gr.top_block("rm27_rf_sim_channel")
    src = gr_blocks.vector_source_c(x_scaled.tolist(), False)
    cur: Any = src

    if len(config.multipath_taps) > 1:
        mp = gr_filter.fir_filter_ccc(1, [complex(c) for c in config.multipath_taps])
        tb.connect(cur, mp)
        cur = mp

    if abs(config.iq_amp_imbalance_db) > 1e-6 or abs(config.iq_phase_imbalance_deg) > 1e-6:
        iqbal = gr_channels.iqbal_gen(
            float(config.iq_amp_imbalance_db),
            float(config.iq_phase_imbalance_deg),
            0,
        )
        tb.connect(cur, iqbal)
        cur = iqbal

    if config.phase_noise_mag_db > 1e-9:
        pn = gr_channels.phase_noise_gen(
            float(config.phase_noise_mag_db),
            float(config.phase_noise_alpha),
        )
        tb.connect(cur, pn)
        cur = pn

    ch_model = gr_channels.channel_model(
        noise_voltage=float(max(0.0, config.noise_voltage)),
        frequency_offset=float(config.cfo_hz) / fs,
        epsilon=float(config.timing_epsilon),
        taps=[1.0 + 0j],
        noise_seed=int(seed),
        block_tags=False,
    )
    sink = gr_blocks.vector_sink_c()
    tb.connect(cur, ch_model)
    tb.connect(ch_model, sink)
    tb.run()

    out = np.asarray(sink.data(), dtype=np.complex64)
    if config.enable_adc_nonlinearity:
        out = apply_adc_nonlinearity(
            out,
            adc_bits=config.adc_bits,
            full_scale=config.adc_full_scale,
            p1db_dbfs=config.p1db_dbfs,
        )
    return out


def simulate_dual_rx_nearfield(
    soi_iq: np.ndarray,
    jam_iq: np.ndarray,
    *,
    h_matrix_2x2: np.ndarray,
    sample_rate_hz: int,
    jsr_db: float = 25.0,
    snr_db: float = 20.0,
    inter_channel_phase_rad: float = 0.35,
    seed: int = 42,
) -> tuple[np.ndarray, np.ndarray]:
    """Synthesize coherent dual-RX (RX1, RX2) streams using an openEMS 2x2 H-matrix.

    H = [[h_rx1_soi, h_rx1_jam], [h_rx2_soi, h_rx2_jam]]
    Models shared-LO constant phase offset `inter_channel_phase_rad` between RX1 & RX2.
    """
    s = np.asarray(soi_iq, dtype=np.complex128).ravel()
    j = np.asarray(jam_iq, dtype=np.complex128).ravel()
    n = max(s.size, j.size)
    s = np.resize(s, n)
    j = np.resize(j, n)

    s_rms = float(math.sqrt(float(np.mean(np.abs(s) ** 2)))) or 1.0
    j_rms = float(math.sqrt(float(np.mean(np.abs(j) ** 2)))) or 1.0
    s_u = s / s_rms
    j_u = (j / j_rms) * (10.0 ** (float(jsr_db) / 20.0))

    h = np.asarray(h_matrix_2x2, dtype=np.complex128)
    if h.shape != (2, 2):
        raise ValueError("h_matrix_2x2 must have shape (2, 2).")
    # Normalize matrix by largest entry for clean numerical scaling
    h_norm = h / max(float(np.max(np.abs(h))), 1e-12)

    rx1 = h_norm[0, 0] * s_u + h_norm[0, 1] * j_u
    rx2 = (h_norm[1, 0] * s_u + h_norm[1, 1] * j_u) * np.exp(1j * float(inter_channel_phase_rad))

    rng = np.random.default_rng(seed)
    noise_std = 10.0 ** (-float(snr_db) / 20.0) / math.sqrt(2.0)
    rx1 = rx1 + noise_std * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    rx2 = rx2 + noise_std * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return rx1.astype(np.complex64), rx2.astype(np.complex64)
