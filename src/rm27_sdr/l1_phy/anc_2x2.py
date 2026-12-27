"""Clean-room 2x2 coherent complex NLMS interference canceller (Phase C)."""

from __future__ import annotations

import numpy as np


def estimate_channel_phase_offset(primary: np.ndarray, reference: np.ndarray) -> float:
    """Estimate constant inter-channel phase difference delta_theta (radians).

    Returns angle(E[primary * conj(reference)]) suitable for shared-LO AD9361
    startup phase calibration.
    """
    x1 = np.asarray(primary, dtype=np.complex128).ravel()
    x2 = np.asarray(reference, dtype=np.complex128).ravel()
    n = min(x1.size, x2.size)
    if n == 0:
        return 0.0
    cross = np.vdot(x2[:n], x1[:n])  # sum(conj(x2) * x1)
    if abs(cross) < 1e-18:
        return 0.0
    return float(np.angle(cross))


class ComplexNlmsAnc:
    """2-channel complex NLMS adaptive noise canceller.

    For 1-tap scalar case:
        y[n] = x1[n] - conj(w[n]) * x2[n]
        w[n+1] = w[n] + (mu / (|x2[n]|^2 + eps)) * x2[n] * conj(y[n])
    """

    def __init__(self, num_taps: int = 1, mu: float = 0.05, eps: float = 1e-6) -> None:
        if num_taps < 1:
            raise ValueError("num_taps must be >= 1.")
        if not (0.0 < mu < 2.0):
            raise ValueError("mu must be in (0, 2) for NLMS stability.")
        self.num_taps = int(num_taps)
        self.mu = float(mu)
        self.eps = float(eps)
        self.weights = np.zeros(self.num_taps, dtype=np.complex128)

    def reset(self) -> None:
        self.weights.fill(0.0)

    def process(self, primary: np.ndarray, reference: np.ndarray) -> np.ndarray:
        """Cancel interference correlated with `reference` from `primary`."""
        x1 = np.asarray(primary, dtype=np.complex128).ravel()
        x2 = np.asarray(reference, dtype=np.complex128).ravel()
        n = min(x1.size, x2.size)
        if n == 0:
            return np.empty(0, dtype=np.complex64)

        y = np.empty(n, dtype=np.complex128)
        w = self.weights
        taps = self.num_taps
        mu = self.mu
        eps = self.eps

        buf = np.zeros(taps, dtype=np.complex128)
        for i in range(n):
            if taps == 1:
                xr = x2[i]
                err = x1[i] - np.conj(w[0]) * xr
                y[i] = err
                denom = (xr.real * xr.real + xr.imag * xr.imag) + eps
                w[0] += (mu / denom) * xr * np.conj(err)
            else:
                buf[1:] = buf[:-1]
                buf[0] = x2[i]
                err = x1[i] - np.vdot(w, buf)
                y[i] = err
                denom = float(np.real(np.vdot(buf, buf))) + eps
                w += (mu / denom) * buf * np.conj(err)

        self.weights = w
        return y.astype(np.complex64)
