"""Tests for L1 PHY plugin registry, nominal SPS invariant, GFSK, and 2x2 NLMS ANC."""

from __future__ import annotations

import numpy as np
import pytest

from rm27_sdr.l1_phy import (
    NOMINAL_SPS_AT_1MSPS,
    NOMINAL_SYMBOL_RATE_HZ,
    ComplexNlmsAnc,
    GfskRm26Plugin,
    default_registry,
    estimate_channel_phase_offset,
)


def test_phy_registry_contains_gfsk_and_reserved_slots() -> None:
    reg = default_registry()
    assert reg.list_plugins() == ["fhss", "fsk4", "gfsk_rm26", "ofdm", "psk"]
    assert reg.list_implemented() == ["gfsk_rm26"]
    for slot in ("fsk4", "psk", "ofdm", "fhss"):
        with pytest.raises(NotImplementedError):
            reg.get(slot).demodulate(np.zeros(128, dtype=np.complex64))


def test_gfsk_tx_rejects_non_nominal_sps() -> None:
    phy = GfskRm26Plugin()
    bits = np.array([0, 1, 0, 1, 1, 0], dtype=np.uint8)
    # Nominal 52 SPS @ 1 MSPS succeeds
    iq = phy.modulate(bits, sample_rate_hz=1_000_000, sps=NOMINAL_SPS_AT_1MSPS)
    assert iq.dtype == np.complex64
    assert iq.size == bits.size * 52

    # 47 SPS on TX must be rejected
    with pytest.raises(ValueError, match="nominal symbol rate"):
        phy.modulate(bits, sample_rate_hz=1_000_000, sps=47.0)

    # Scaled sample rate requires proportionally scaled nominal SPS
    expected_2m = 2_000_000.0 / NOMINAL_SYMBOL_RATE_HZ
    iq2 = phy.modulate(bits, sample_rate_hz=2_000_000, sps=expected_2m)
    assert iq2.size == bits.size * 104


def test_complex_nlms_anc_cancels_strong_nearfield_interference() -> None:
    rng = np.random.default_rng(7)
    n = 4000
    t = np.arange(n, dtype=np.float64)
    # Weak desired signal (SOI) and strong coherent jammer (SNOI, +30 dB)
    soi = 0.05 * np.exp(1j * 2.0 * np.pi * 0.013 * t)
    jam = 1.5 * (rng.standard_normal(n) + 1j * rng.standard_normal(n)) / np.sqrt(2.0)
    delta_theta = 0.85
    h_ref_to_pri = 1.8 * np.exp(1j * delta_theta)

    primary = soi + h_ref_to_pri * jam
    reference = jam

    est_phase = estimate_channel_phase_offset(primary, reference)
    assert abs(np.angle(np.exp(1j * (est_phase - delta_theta)))) < 0.1

    anc = ComplexNlmsAnc(num_taps=1, mu=0.1, eps=1e-6)
    out = anc.process(primary, reference)
    # Measure residual power after convergence
    pwr_before = float(np.mean(np.abs(primary[1000:]) ** 2))
    pwr_after = float(np.mean(np.abs(out[1000:]) ** 2))
    suppression_db = 10.0 * np.log10(pwr_before / max(pwr_after, 1e-12))
    assert suppression_db > 20.0
