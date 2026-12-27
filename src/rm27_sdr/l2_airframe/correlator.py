"""Fast vectorized 64-bit Access Code correlator (hard Hamming & soft score)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import correlate


@dataclass(frozen=True)
class SyncHit:
    bit_offset: int
    stream_name: str
    hamming_distance: int
    soft_score: float


class AccessCodeCorrelator:
    """FFT/vectorized correlator for one or more named Access Codes."""

    def __init__(
        self,
        access_codes: dict[str, bytes],
        *,
        np_bitorder: str = "big",
    ) -> None:
        if not access_codes:
            raise ValueError("access_codes must be non-empty.")
        self._np_bitorder = np_bitorder
        self._templates: dict[str, np.ndarray] = {}
        self._code_bits_len: dict[str, int] = {}

        for name, raw in access_codes.items():
            bits = np.unpackbits(
                np.frombuffer(raw, dtype=np.uint8), bitorder=np_bitorder  # type: ignore[arg-type]
            )
            self._templates[name] = (bits.astype(np.float32) * 2.0) - 1.0
            self._code_bits_len[name] = int(bits.size)

    def find_hits(
        self,
        bits_or_llr: np.ndarray,
        *,
        stream_name: str | None = None,
        max_hamming: int = 2,
        min_spacing_bits: int = 0,
    ) -> list[SyncHit]:
        """Locate Access Code occurrences in hard {0,1} bits or float LLR arrays."""
        arr = np.asarray(bits_or_llr).ravel()
        if arr.size == 0:
            return []

        if np.issubdtype(arr.dtype, np.floating):
            soft = arr.astype(np.float32, copy=False)
            bipolar_hard = np.where(soft >= 0.0, 1.0, -1.0).astype(np.float32)
        else:
            bipolar_hard = (arr.astype(np.float32) * 2.0) - 1.0
            soft = bipolar_hard

        names = [stream_name] if stream_name is not None else list(self._templates.keys())
        hits: list[SyncHit] = []

        for name in names:
            if name not in self._templates:
                raise KeyError(
                    f"Unknown stream_name {name!r}; available: {sorted(self._templates)}"
                )
            tmpl = self._templates[name]
            code_len = self._code_bits_len[name]
            if bipolar_hard.size < code_len:
                continue

            hard_corr = correlate(bipolar_hard, tmpl, mode="valid")
            hamming = np.rint((code_len - hard_corr) * 0.5).astype(np.int32)
            cand_indices = np.flatnonzero(hamming <= max_hamming)
            if cand_indices.size == 0:
                continue

            soft_corr = (
                hard_corr
                if soft is bipolar_hard
                else correlate(soft, tmpl, mode="valid")
            )
            name_hits = [
                SyncHit(
                    bit_offset=int(idx),
                    stream_name=name,
                    hamming_distance=int(hamming[idx]),
                    soft_score=float(soft_corr[idx]),
                )
                for idx in cand_indices
            ]

            if min_spacing_bits > 0 and len(name_hits) > 1:
                name_hits = self._suppress_overlaps(name_hits, min_spacing_bits)
            hits.extend(name_hits)

        hits.sort(key=lambda h: h.bit_offset)
        return hits

    @staticmethod
    def _suppress_overlaps(hits: list[SyncHit], min_spacing: int) -> list[SyncHit]:
        """Keep the strongest hit within any overlapping window."""
        by_quality = sorted(hits, key=lambda h: (h.hamming_distance, -h.soft_score, h.bit_offset))
        kept: list[SyncHit] = []
        for cand in by_quality:
            if all(abs(cand.bit_offset - prev.bit_offset) >= min_spacing for prev in kept):
                kept.append(cand)
        kept.sort(key=lambda h: h.bit_offset)
        return kept
