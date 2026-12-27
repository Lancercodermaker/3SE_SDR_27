"""Clean-room GFSK PHY plugin matching RM26 V1.5 nominal parameters.

Invariant from AGENTS.md:
- TX and simulator MUST always use the nominal symbol rate
  52 SPS @ 1 MSPS (19230.76923076923 sym/s), scaled linearly with sample_rate_hz.
- ONLY the RX timing search tolerates 47-52 SPS @ 1 MSPS clock drift.
"""

from __future__ import annotations

import math

import numpy as np
from scipy.signal import firwin, kaiserord, lfilter

from rm27_sdr.l1_phy.registry import DemodResult, PhyPlugin, PhyTelemetry

NOMINAL_SPS_AT_1MSPS = 52.0
NOMINAL_SYMBOL_RATE_HZ = 1_000_000.0 / NOMINAL_SPS_AT_1MSPS
DEFAULT_BT = 0.35
DEFAULT_RX_SPS_RANGE_1MSPS = (47.0, 52.0)


def _gaussian_taps(sps: int, bt: float) -> np.ndarray:
    taps_t = np.arange(-2.0, 2.0 + 1.0 / sps, 1.0 / sps, dtype=np.float64)
    taps = np.exp(-2.0 * (np.pi * math.sqrt(math.log(2.0)) / bt * taps_t) ** 2)
    return taps / float(np.sum(taps))


def _linear_resample(samples: np.ndarray, in_rate_hz: float, out_rate_hz: float) -> np.ndarray:
    if abs(in_rate_hz - out_rate_hz) < 1e-6:
        return samples.astype(np.complex64, copy=True)
    out_count = max(1, int(round(samples.size * out_rate_hz / in_rate_hz)))
    positions = np.linspace(0.0, float(samples.size - 1), out_count)
    idx = np.arange(samples.size, dtype=np.float64)
    re = np.interp(positions, idx, samples.real)
    im = np.interp(positions, idx, samples.imag)
    return (re + 1j * im).astype(np.complex64)


class GfskRm26Plugin(PhyPlugin):
    """RM26 GFSK modulator and timing-/CFO-tracking soft-LLR demodulator."""

    name = "gfsk_rm26"
    implemented = True

    def modulate(
        self,
        bits: np.ndarray,
        *,
        sample_rate_hz: int = 1_000_000,
        bandwidth_hz: float = 940_000.0,
        bt: float = DEFAULT_BT,
        sps: float | None = None,
        cfo_hz: float = 0.0,
        _allow_non_nominal_sps: bool = False,
    ) -> np.ndarray:
        """Synthesize GFSK complex64 baseband IQ at the nominal symbol rate."""
        if sample_rate_hz <= 0:
            raise ValueError("sample_rate_hz must be positive.")
        if bt <= 0.0:
            raise ValueError("bt must be positive.")

        expected_sps = float(sample_rate_hz) / NOMINAL_SYMBOL_RATE_HZ
        if sps is not None and not _allow_non_nominal_sps:
            if abs(float(sps) - expected_sps) > 1e-6:
                raise ValueError(
                    f"TX/simulator must use nominal symbol rate "
                    f"({NOMINAL_SPS_AT_1MSPS:.0f} SPS @ 1 MSPS -> {expected_sps:.6f} SPS "
                    f"@ {sample_rate_hz} Hz); got sps={sps}."
                )

        use_sps = float(sps) if (sps is not None and _allow_non_nominal_sps) else expected_sps
        bit_arr = np.asarray(bits, dtype=np.uint8).ravel()
        if bit_arr.size == 0:
            return np.empty(0, dtype=np.complex64)
        symbols = bit_arr.astype(np.float64) * 2.0 - 1.0

        # Check whether use_sps is an exact integer (e.g., 52 at 1 MSPS, 104 at 2 MSPS)
        nearest_int = int(round(use_sps))
        if abs(use_sps - nearest_int) < 1e-6 and nearest_int >= 4:
            sps_int = nearest_int
            taps = _gaussian_taps(sps_int, bt)
            shaped = np.convolve(np.repeat(symbols, sps_int), taps, mode="same")
            sym_rate = float(sample_rate_hz) / float(sps_int)
            sensitivity = 2.0 * np.pi * (bandwidth_hz / 2.0 - sym_rate) / float(sample_rate_hz)
            phase = np.cumsum(shaped * sensitivity)
            if abs(cfo_hz) > 0.0:
                n = np.arange(phase.size, dtype=np.float64)
                phase = phase + 2.0 * np.pi * cfo_hz * n / float(sample_rate_hz)
            samples = np.exp(1j * phase).astype(np.complex64)
        else:
            # Synthesize cleanly at 1 MSPS nominal (52 SPS) and resample to target rate
            base_rate = 1_000_000.0
            base_sps = int(round(base_rate / (float(sample_rate_hz) / use_sps))) if _allow_non_nominal_sps else 52
            base_sps = max(4, base_sps)
            taps = _gaussian_taps(base_sps, bt)
            shaped = np.convolve(np.repeat(symbols, base_sps), taps, mode="same")
            sym_rate = base_rate / float(base_sps)
            sensitivity = 2.0 * np.pi * (bandwidth_hz / 2.0 - sym_rate) / base_rate
            base_iq = np.exp(1j * np.cumsum(shaped * sensitivity)).astype(np.complex64)
            samples = _linear_resample(base_iq, base_rate, float(sample_rate_hz))
            if abs(cfo_hz) > 0.0:
                n = np.arange(samples.size, dtype=np.float64)
                samples = (
                    samples * np.exp(1j * 2.0 * np.pi * cfo_hz * n / float(sample_rate_hz))
                ).astype(np.complex64)

        peak = float(np.max(np.abs(samples)))
        if peak > 0.0:
            samples = (samples * np.float32(0.999998 / peak)).astype(np.complex64)
        return samples

    def demodulate(
        self,
        iq: np.ndarray,
        *,
        sample_rate_hz: int,
        bandwidth_hz: float = 940_000.0,
        freq_offset_hz: float = 0.0,
        fir_stopband_db: float = 60.0,
        sps_search_range_1msps: tuple[float, float] = DEFAULT_RX_SPS_RANGE_1MSPS,
        fixed_sps_at_1msps: float | None = None,
    ) -> DemodResult:
        """Demodulate GFSK IQ with DDC, optional LPF, CFO tracking, and timing sync."""
        x = np.asarray(iq, dtype=np.complex64).ravel()
        if x.size < 64:
            empty_f = np.empty(0, dtype=np.float32)
            empty_u = np.empty(0, dtype=np.uint8)
            return DemodResult(
                llr=empty_f,
                hard_bits=empty_u,
                telemetry=PhyTelemetry(self.name, -100.0, 0.0, 0.0, 0),
            )

        fs = float(sample_rate_hz)

        # 1) Digital DDC frequency shift
        if abs(freq_offset_hz) > 1e-3:
            n = np.arange(x.size, dtype=np.float64)
            shift = np.exp(-1j * 2.0 * np.pi * freq_offset_hz * n / fs).astype(np.complex64)
            x = x * shift

        # 2) Optional Kaiser low-pass FIR (bypassed for wide 1 MSPS L1 to prevent FM wrap/clip)
        nyq = 0.5 * fs
        cutoff_hz = 0.55 * float(bandwidth_hz) + 40_000.0
        if cutoff_hz < 0.85 * nyq and x.size > 256:
            width_hz = max(0.04 * nyq, min(0.12 * nyq, 0.25 * cutoff_hz))
            width_norm = max(0.01, min(0.4, width_hz / nyq))
            atten_db = max(40.0, float(fir_stopband_db))
            numtaps, beta = kaiserord(atten_db, width_norm)
            numtaps = int(min(max(numtaps, 15), 255))
            if numtaps % 2 == 0:
                numtaps += 1
            taps = firwin(numtaps, min(cutoff_hz / nyq, 0.95), window=("kaiser", beta))
            x = lfilter(taps, 1.0, x).astype(np.complex64)

        # 3) Quadrature FM discriminator (instantaneous frequency in Hz)
        prod = x[1:] * np.conj(x[:-1])
        inst_freq = np.angle(prod).astype(np.float64) * (fs / (2.0 * np.pi))

        # 4) Coarse CFO estimation on active samples (robust to idle silence)
        amp = np.abs(x[1:])
        amp_thr = max(float(np.percentile(amp, 20)) * 0.5, float(np.max(amp)) * 0.05, 1e-12)
        active = inst_freq[amp >= amp_thr]
        if active.size < 32:
            active = inst_freq
        p05, p95 = np.percentile(active, [5.0, 95.0])
        cfo_hz = float(0.5 * (p05 + p95))
        demod = inst_freq - cfo_hz

        # 5) Matched smoothing filter tuned to nominal symbol duration
        scale = fs / 1_000_000.0
        sps_min_nom = float(sps_search_range_1msps[0]) * scale
        sps_max_nom = float(sps_search_range_1msps[1]) * scale
        smooth_len = max(3, int(round(0.35 * 0.5 * (sps_min_nom + sps_max_nom))))
        if smooth_len % 2 == 0:
            smooth_len += 1
        kernel = np.ones(smooth_len, dtype=np.float64) / float(smooth_len)
        smoothed = np.convolve(demod, kernel, mode="same")

        # 6) Timing recovery: grid search SPS (47..52 @ 1 MSPS) & symbol phase
        if fixed_sps_at_1msps is not None:
            candidate_sps = np.array([float(fixed_sps_at_1msps) * scale], dtype=np.float64)
        else:
            step = 0.5 * scale
            n_steps = max(1, int(round((sps_max_nom - sps_min_nom) / step)))
            candidate_sps = np.linspace(sps_min_nom, sps_max_nom, n_steps + 1)

        # Use a bounded slice for fast, reliable acquisition
        acq_len = min(smoothed.size, int(round(max(candidate_sps) * 600)))
        acq = smoothed[:acq_len]

        best_score = -1e30
        best_sps = float(candidate_sps[-1])
        best_phase = 0.0

        for sps_val in candidate_sps:
            n_syms = int((acq_len - 1) / sps_val)
            if n_syms < 16:
                continue
            base_idx = np.arange(n_syms, dtype=np.float64) * sps_val
            n_phases = 16
            for p_idx in range(n_phases):
                phase = (p_idx / float(n_phases)) * sps_val
                idx = np.round(base_idx + phase).astype(np.int64)
                idx = idx[idx < acq_len]
                if idx.size < 16:
                    continue
                vals = acq[idx]
                abs_v = np.abs(vals)
                mu = float(np.mean(abs_v))
                if mu <= 1e-9:
                    continue
                sigma = float(np.std(abs_v))
                # High eye-opening ratio (mu / sigma) with bonus for crisp level separation
                score = mu / (sigma + 0.15 * mu)
                if score > best_score:
                    best_score = score
                    best_sps = float(sps_val)
                    best_phase = float(phase)

        # Fine SPS refinement around best coarse SPS when searching
        if fixed_sps_at_1msps is None and acq_len >= int(round(best_sps * 64)):
            fine_span = 0.5 * scale
            lo = max(sps_min_nom, best_sps - fine_span)
            hi = min(sps_max_nom, best_sps + fine_span)
            for sps_val in np.linspace(lo, hi, 11):
                n_syms = int((acq_len - 1) / sps_val)
                if n_syms < 16:
                    continue
                base_idx = np.arange(n_syms, dtype=np.float64) * sps_val
                for p_idx in range(16):
                    phase = (p_idx / 16.0) * sps_val
                    idx = np.round(base_idx + phase).astype(np.int64)
                    idx = idx[idx < acq_len]
                    if idx.size < 16:
                        continue
                    vals = acq[idx]
                    abs_v = np.abs(vals)
                    mu = float(np.mean(abs_v))
                    if mu <= 1e-9:
                        continue
                    sigma = float(np.std(abs_v))
                    score = mu / (sigma + 0.15 * mu)
                    if score > best_score:
                        best_score = score
                        best_sps = float(sps_val)
                        best_phase = float(phase)

        # 7) Full-buffer symbol extraction with light early-late phase tracking
        symbols = self._sample_symbols_with_tracking(smoothed, best_sps, best_phase)
        if symbols.size == 0:
            empty_f = np.empty(0, dtype=np.float32)
            empty_u = np.empty(0, dtype=np.uint8)
            return DemodResult(
                llr=empty_f,
                hard_bits=empty_u,
                telemetry=PhyTelemetry(self.name, -100.0, cfo_hz, best_sps, 0),
            )

        abs_sym = np.abs(symbols)
        mu = float(np.mean(abs_sym))
        var = float(np.var(abs_sym))
        snr_linear = (mu * mu) / max(var, 1e-9 * max(mu * mu, 1.0))
        snr_db = float(10.0 * math.log10(max(snr_linear, 1e-6)))

        sigma_eff = max(math.sqrt(var), 0.05 * max(mu, 1.0), 1e-6)
        llr = np.clip((2.0 * symbols * mu) / (sigma_eff * sigma_eff), -30.0, 30.0).astype(
            np.float32
        )
        hard_bits = (llr >= 0.0).astype(np.uint8)

        return DemodResult(
            llr=llr,
            hard_bits=hard_bits,
            telemetry=PhyTelemetry(
                plugin_name=self.name,
                snr_db=snr_db,
                cfo_hz=cfo_hz,
                estimated_sps=float(best_sps),
                symbol_count=int(symbols.size),
            ),
        )

    @staticmethod
    def _sample_symbols_with_tracking(
        smoothed: np.ndarray,
        sps: float,
        initial_phase: float,
    ) -> np.ndarray:
        """Extract symbols using zero-crossing Gardner-style gentle phase tracking."""
        n = smoothed.size
        pos = float(initial_phase)
        out: list[float] = []
        gain = 0.02 * sps
        half = 0.5 * sps
        prev_sample: float | None = None

        while pos < n - 1:
            idx = int(round(pos))
            if idx < 0:
                idx = 0
            elif idx >= n:
                break
            curr = float(smoothed[idx])
            out.append(curr)

            if prev_sample is not None:
                mid_idx = int(round(pos - half))
                if 0 <= mid_idx < n:
                    # Only update on symbol transitions
                    if (curr >= 0.0) != (prev_sample >= 0.0):
                        mid = float(smoothed[mid_idx])
                        err = mid * (prev_sample - curr)
                        norm = max(curr * curr + prev_sample * prev_sample, 1e-6)
                        delta = float(np.clip(gain * (err / norm), -0.05 * sps, 0.05 * sps))
                        pos += delta
            prev_sample = curr
            pos += sps

        return np.asarray(out, dtype=np.float64)
