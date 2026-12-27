"""Externalized L2 air-frame YAML profile loader."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class AirProfile:
    profile_id: str
    phy_plugin: str
    nominal_sample_rate_hz: int
    nominal_sps: float
    nominal_symbol_rate_hz: float
    bt: float
    rx_sps_search_min_at_1msps: float
    rx_sps_search_max_at_1msps: float
    preamble: bytes
    bit_order: str  # "msb_first" or "lsb_first"
    access_codes: dict[str, bytes]
    header: bytes
    payload_bytes: int
    packet_bytes: int
    pad_byte: bytes
    max_access_code_hamming: int
    whitening: str
    interleaving: str
    fec: str

    @property
    def np_bitorder(self) -> str:
        return "big" if self.bit_order == "msb_first" else "little"

    @classmethod
    def from_yaml(cls, path: str | Path) -> "AirProfile":
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Invalid air profile YAML: {path}")

        mod = data["modulation"]
        fr = data["framing"]
        cc = data.get("channel_coding", {})

        bit_order = str(fr.get("bit_order", "msb_first")).lower()
        if bit_order not in ("msb_first", "lsb_first"):
            raise ValueError(f"Unsupported bit_order: {bit_order!r}")

        access_codes = {
            str(name): bytes.fromhex(str(hex_str))
            for name, hex_str in fr["access_codes"].items()
        }
        if not access_codes:
            raise ValueError("air profile must define at least one access_code.")

        header = bytes.fromhex(str(fr.get("header_hex", "")))
        preamble = bytes.fromhex(str(fr.get("preamble_hex", "")))
        pad_byte = bytes.fromhex(str(fr.get("pad_byte_hex", "CC")))
        if len(pad_byte) != 1:
            raise ValueError("pad_byte_hex must decode to exactly 1 byte.")

        payload_bytes = int(fr["payload_bytes"])
        packet_bytes = int(fr["packet_bytes"])
        sample_ac_len = len(next(iter(access_codes.values())))
        expected_pkt_len = len(preamble) + sample_ac_len + len(header) + payload_bytes
        if packet_bytes != expected_pkt_len:
            raise ValueError(
                f"packet_bytes ({packet_bytes}) != preamble+ac+header+payload ({expected_pkt_len})."
            )

        return cls(
            profile_id=str(data["profile_id"]),
            phy_plugin=str(data.get("phy_plugin", "gfsk_rm26")),
            nominal_sample_rate_hz=int(mod["nominal_sample_rate_hz"]),
            nominal_sps=float(mod["nominal_sps"]),
            nominal_symbol_rate_hz=float(mod["nominal_symbol_rate_hz"]),
            bt=float(mod["bt"]),
            rx_sps_search_min_at_1msps=float(mod.get("rx_sps_search_min_at_1msps", 47.0)),
            rx_sps_search_max_at_1msps=float(mod.get("rx_sps_search_max_at_1msps", 52.0)),
            preamble=preamble,
            bit_order=bit_order,
            access_codes=access_codes,
            header=header,
            payload_bytes=payload_bytes,
            packet_bytes=packet_bytes,
            pad_byte=pad_byte,
            max_access_code_hamming=int(fr.get("max_access_code_hamming", 2)),
            whitening=str(cc.get("whitening", "none")),
            interleaving=str(cc.get("interleaving", "none")),
            fec=str(cc.get("fec", "none")),
        )


def load_air_profile(path: str | Path) -> AirProfile:
    return AirProfile.from_yaml(path)
