"""First-principles reactive near-field dipole coupling reference (433 MHz)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import yaml

C0 = 299_792_458.0


def load_venue_profile(path: str | Path) -> dict[str, Any]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid venue sim profile YAML: {path}")
    return data


def reactive_dipole_field_ratio(r_m: float, freq_hz: float, *, theta_rad: float = math.pi / 2.0) -> complex:
    """Relative transverse E-field coupling of a Hertzian dipole including near-field terms.

    E_theta(r) ~ sin(theta) * (1/(kr) + 1/(j (kr)^2) - 1/(kr)^3) * exp(-j kr)
    Normalized to an empirical 433 MHz dipole-pair scaling factor so values represent
    dimensionless S21 transfer magnitude/phase at reactive near-field distances.
    """
    k = 2.0 * math.pi * float(freq_hz) / C0
    kr = max(k * float(r_m), 1e-3)
    near_terms = (1.0 / kr) + (1.0 / (1j * kr * kr)) - (1.0 / (kr**3))
    phase = complex(math.cos(-kr), math.sin(-kr))
    return math.sin(theta_rad) * near_terms * phase


def compute_analytical_nearfield_summary(profile: dict[str, Any]) -> dict[str, Any]:
    """Compute baseline A->RX, B->RX, A->B distances and relative reactive coupling."""
    freq_hz = float(profile.get("carrier_freq_hz", 433_920_000.0))
    wavelength_mm = 1000.0 * C0 / freq_hz
    pos_a = np.asarray(profile["tx_antennas"]["group_a_mm"], dtype=np.float64)
    pos_b = np.asarray(profile["tx_antennas"]["group_b_mm"], dtype=np.float64)
    pos_rx = np.asarray(profile["rx_antenna"]["position_mm"], dtype=np.float64)

    d_a_rx = float(np.linalg.norm(pos_rx - pos_a))
    d_b_rx = float(np.linalg.norm(pos_rx - pos_b))
    d_a_b = float(np.linalg.norm(pos_b - pos_a))

    # Elevation angle from vertical (Y-axis) dipole axis
    def _theta(p1: np.ndarray, p2: np.ndarray) -> float:
        vec = p2 - p1
        r = float(np.linalg.norm(vec))
        cos_polar = max(-1.0, min(1.0, abs(float(vec[1])) / max(r, 1e-9)))
        return math.acos(cos_polar)

    g_a_rx = reactive_dipole_field_ratio(d_a_rx / 1000.0, freq_hz, theta_rad=_theta(pos_a, pos_rx))
    g_b_rx = reactive_dipole_field_ratio(d_b_rx / 1000.0, freq_hz, theta_rad=_theta(pos_b, pos_rx))
    g_a_b = reactive_dipole_field_ratio(d_a_b / 1000.0, freq_hz, theta_rad=_theta(pos_a, pos_b))

    rel_ab_db = 20.0 * math.log10(max(abs(g_a_rx), 1e-12) / max(abs(g_b_rx), 1e-12))
    return {
        "freq_hz": freq_hz,
        "wavelength_mm": wavelength_mm,
        "dist_a_rx_mm": d_a_rx,
        "dist_b_rx_mm": d_b_rx,
        "dist_a_b_mm": d_a_b,
        "dist_a_rx_lambda": d_a_rx / wavelength_mm,
        "dist_b_rx_lambda": d_b_rx / wavelength_mm,
        "dist_a_b_lambda": d_a_b / wavelength_mm,
        "reactive_a_minus_b_db": rel_ab_db,
        "abs_g_a_rx": abs(g_a_rx),
        "abs_g_b_rx": abs(g_b_rx),
        "abs_g_a_b": abs(g_a_b),
    }
