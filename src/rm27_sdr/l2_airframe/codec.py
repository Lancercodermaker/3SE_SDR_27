"""Bidirectional L2 AirFrameCodec shared identically by TX, RX, and Simulator."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from rm27_sdr.l2_airframe.correlator import AccessCodeCorrelator
from rm27_sdr.l2_airframe.profile import AirProfile


@dataclass(frozen=True)
class AirPacket:
    stream_name: str
    bit_offset: int
    hamming_distance: int
    header_ok: bool
    payload: bytes


class AirFrameCodec:
    """Packs/unpacks air packets using an externalized AirProfile YAML."""

    def __init__(self, profile: AirProfile) -> None:
        self.profile = profile
        self._correlator = AccessCodeCorrelator(
            profile.access_codes, np_bitorder=profile.np_bitorder
        )
        # Validate reserved channel-coding slots explicitly
        for stage in ("whitening", "interleaving", "fec"):
            mode = getattr(profile, stage)
            if mode != "none":
                raise NotImplementedError(
                    f"Channel coding stage {stage}={mode!r} is reserved for RM27 plugin hooks."
                )

    def _apply_channel_coding(self, payload: bytes) -> bytes:
        return payload

    def _remove_channel_coding(self, payload: bytes) -> bytes:
        return payload

    def pack_packet(self, stream_name: str, payload: bytes) -> bytes:
        """Wrap one payload chunk (15B for RM26) into a full air packet (27B)."""
        if stream_name not in self.profile.access_codes:
            raise KeyError(
                f"Unknown access code stream {stream_name!r}; "
                f"available: {sorted(self.profile.access_codes)}"
            )
        if len(payload) != self.profile.payload_bytes:
            raise ValueError(
                f"Air packet payload must be exactly {self.profile.payload_bytes} bytes, "
                f"got {len(payload)}."
            )
        coded = self._apply_channel_coding(payload)
        return (
            self.profile.preamble
            + self.profile.access_codes[stream_name]
            + self.profile.header
            + coded
        )

    def encode_packets(self, packets: list[bytes]) -> np.ndarray:
        """Convert one or more packed air packets into a 0/1 bit array."""
        for pkt in packets:
            if len(pkt) != self.profile.packet_bytes:
                raise ValueError(
                    f"Expected {self.profile.packet_bytes}-byte air packet, got {len(pkt)}."
                )
        raw = b"".join(packets)
        if not raw:
            return np.empty(0, dtype=np.uint8)
        return np.unpackbits(
            np.frombuffer(raw, dtype=np.uint8),
            bitorder=self.profile.np_bitorder,  # type: ignore[arg-type]
        )

    def encode_stream(
        self,
        stream_bytes: bytes,
        stream_name: str = "jam",
        *,
        pad: bool = True,
    ) -> np.ndarray:
        """Chunk an arbitrary byte stream into air packets and unpack to bits."""
        if not stream_bytes:
            return np.empty(0, dtype=np.uint8)
        chunk_sz = self.profile.payload_bytes
        rem = len(stream_bytes) % chunk_sz
        if rem != 0:
            if not pad:
                raise ValueError(
                    f"stream_bytes length ({len(stream_bytes)}) is not a multiple of {chunk_sz}."
                )
            stream_bytes = stream_bytes + (self.profile.pad_byte * (chunk_sz - rem))
        packets = [
            self.pack_packet(stream_name, stream_bytes[i : i + chunk_sz])
            for i in range(0, len(stream_bytes), chunk_sz)
        ]
        return self.encode_packets(packets)

    def _header_matches(self, header_bytes: bytes) -> bool:
        expected = self.profile.header
        if not expected:
            return True
        if header_bytes == expected:
            return True
        # RM26 uses duplicated 2-byte big-endian length (00 0F 00 0F); accept single intact copy
        if len(expected) == 4 and expected[:2] == expected[2:]:
            return header_bytes[:2] == expected[:2] or header_bytes[2:] == expected[2:]
        return False

    def decode_bits(
        self,
        bits_or_llr: np.ndarray,
        *,
        stream_name: str | None = None,
        max_hamming: int | None = None,
        require_header_match: bool = True,
    ) -> tuple[list[AirPacket], bytes]:
        """Recover air packets and concatenated payload byte stream from bits or LLR."""
        arr = np.asarray(bits_or_llr).ravel()
        if arr.size == 0:
            return [], b""
        hard = (
            (arr >= 0.0).astype(np.uint8)
            if np.issubdtype(arr.dtype, np.floating)
            else arr.astype(np.uint8, copy=False)
        )

        thr = (
            self.profile.max_access_code_hamming
            if max_hamming is None
            else int(max_hamming)
        )
        hdr_bits = len(self.profile.header) * 8
        pay_bits = self.profile.payload_bytes * 8
        min_spacing = max(1, (self.profile.packet_bytes - len(self.profile.preamble)) * 8 - 8)

        hits = self._correlator.find_hits(
            arr,
            stream_name=stream_name,
            max_hamming=thr,
            min_spacing_bits=min_spacing,
        )

        packets: list[AirPacket] = []
        for hit in hits:
            ac_bits = len(self.profile.access_codes[hit.stream_name]) * 8
            start_hdr = hit.bit_offset + ac_bits
            start_pay = start_hdr + hdr_bits
            end_pay = start_pay + pay_bits
            if end_pay > hard.size:
                continue

            hdr_raw = np.packbits(
                hard[start_hdr:start_pay],
                bitorder=self.profile.np_bitorder,  # type: ignore[arg-type]
            ).tobytes()
            hdr_ok = self._header_matches(hdr_raw)
            if require_header_match and not hdr_ok:
                continue

            pay_raw = np.packbits(
                hard[start_pay:end_pay],
                bitorder=self.profile.np_bitorder,  # type: ignore[arg-type]
            ).tobytes()
            payload = self._remove_channel_coding(pay_raw)
            packets.append(
                AirPacket(
                    stream_name=hit.stream_name,
                    bit_offset=hit.bit_offset,
                    hamming_distance=hit.hamming_distance,
                    header_ok=hdr_ok,
                    payload=payload,
                )
            )

        return packets, b"".join(pkt.payload for pkt in packets)
