"""Controlled-RF safety guardrails for NanoSDR / Pluto lab transmission."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


class SafetyError(ValueError):
    """Raised when a TX request violates controlled laboratory RF limits."""


ARM_TOKEN = "I_CONFIRM_CONTROLLED_RF"
PLUTO_MIN_GAIN_DB = -89.75
PLUTO_MAX_GAIN_DB = 0.0
PLUTO_MAX_BANDWIDTH_HZ = 56_000_000


@dataclass(frozen=True)
class TxRequestConfig:
    uri: str
    sample_rate_hz: int
    center_freq_hz: int
    bandwidth_hz: int
    gain_db: float = -40.0
    amplitude: float = 0.5
    duration_s: float = 1.0
    allow_non_433_band: bool = False


def require_arm_token(arm_token: str | None) -> None:
    if arm_token != ARM_TOKEN:
        raise SafetyError("Explicit arm token required for live RF transmit.")


def validate_gain(gain_db: float) -> None:
    if not math.isfinite(gain_db) or not (PLUTO_MIN_GAIN_DB <= gain_db <= PLUTO_MAX_GAIN_DB):
        raise SafetyError(
            f"TX gain {gain_db} dB outside Pluto-safe range [{PLUTO_MIN_GAIN_DB}, {PLUTO_MAX_GAIN_DB}]."
        )


def validate_tx_request(
    cfg: TxRequestConfig,
    *,
    dry_run: bool = True,
    arm_token: str | None = None,
) -> None:
    if type(cfg.sample_rate_hz) is not int or cfg.sample_rate_hz <= 0:
        raise SafetyError("sample_rate_hz must be a positive integer.")
    if type(cfg.bandwidth_hz) is not int or not (0 < cfg.bandwidth_hz <= PLUTO_MAX_BANDWIDTH_HZ):
        raise SafetyError(f"bandwidth_hz must be in (0, {PLUTO_MAX_BANDWIDTH_HZ}].")
    if not cfg.allow_non_433_band and not (400_000_000 <= cfg.center_freq_hz <= 500_000_000):
        raise SafetyError("center_freq_hz outside controlled 400-500 MHz band.")
    if not (0.1 <= cfg.duration_s <= 30.0):
        raise SafetyError("duration_s must be in [0.1, 30.0].")
    if not (0.0 < cfg.amplitude <= 1.0):
        raise SafetyError("amplitude must be in (0.0, 1.0].")
    validate_gain(cfg.gain_db)
    if not dry_run:
        require_arm_token(arm_token)


def validate_iq_samples(samples: np.ndarray) -> None:
    arr = np.asarray(samples)
    if arr.ndim != 1 or not np.iscomplexobj(arr):
        raise SafetyError("IQ samples must be a 1D complex array.")
    if arr.size == 0:
        raise SafetyError("IQ samples must not be empty.")
    if not np.isfinite(arr).all():
        raise SafetyError("IQ samples must contain only finite values.")
    if float(np.max(np.abs(arr))) > 1.0:
        raise SafetyError("IQ sample peak magnitude must be <= 1.0.")
