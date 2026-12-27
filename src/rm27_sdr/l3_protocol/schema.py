"""Table-driven dual-version (RM26 V1.3.1 / RM27 V1.0.0) protocol schema engine."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from rm27_sdr.l3_protocol.crc import crc8_dji, crc16_dji

_STRUCT_FORMATS: dict[str, tuple[str, int]] = {
    "u8": ("<B", 1),
    "i8": ("<b", 1),
    "u16": ("<H", 2),
    "i16": ("<h", 2),
    "u32": ("<I", 4),
    "i32": ("<i", 4),
}


@dataclass(frozen=True)
class DecodedMessage:
    cmd_id: int
    name: str
    schema_version: str
    seq: int
    fields: dict[str, Any]
    raw_hex: str
    valid_schema: bool
    warning: str | None = None
    sub_cmd_id: int | None = None


def _parse_int_key(key: Any) -> int:
    if isinstance(key, int):
        return key
    return int(str(key), 0)


def _unpack_field(payload: bytes, spec: dict[str, Any], out: dict[str, Any]) -> None:
    name = str(spec["name"])
    ftype = str(spec["type"])
    offset = int(spec["offset"])
    if ftype in _STRUCT_FORMATS:
        fmt, size = _STRUCT_FORMATS[ftype]
        val = struct.unpack_from(fmt, payload, offset)[0]
        out[name] = int(val)
        bitfields = spec.get("bitfields")
        if isinstance(bitfields, dict):
            parsed_bits: dict[str, int] = {}
            for bf_name, bf_def in bitfields.items():
                shift, width = int(bf_def[0]), int(bf_def[1])
                mask = (1 << width) - 1
                parsed_bits[str(bf_name)] = (int(val) >> shift) & mask
            out[f"{name}_bits"] = parsed_bits
    elif ftype == "ascii":
        length = int(spec["length"])
        raw = payload[offset : offset + length]
        out[name] = raw.decode("ascii", errors="replace").rstrip("\x00")
    elif ftype == "bytes":
        length = int(spec["length"])
        out[name] = payload[offset : offset + length].hex()
    else:
        raise ValueError(f"Unsupported schema field type: {ftype!r}")


def _pack_fields(length: int, specs: list[dict[str, Any]], fields: dict[str, Any]) -> bytes:
    buf = bytearray(length)
    for spec in specs:
        name = str(spec["name"])
        ftype = str(spec["type"])
        offset = int(spec["offset"])
        if ftype in _STRUCT_FORMATS:
            fmt, _ = _STRUCT_FORMATS[ftype]
            if name in fields:
                val = int(fields[name])
            elif isinstance(spec.get("bitfields"), dict) and f"{name}_bits" in fields:
                val = 0
                bf_values = fields[f"{name}_bits"]
                for bf_name, bf_def in spec["bitfields"].items():
                    shift, width = int(bf_def[0]), int(bf_def[1])
                    mask = (1 << width) - 1
                    val |= (int(bf_values.get(bf_name, 0)) & mask) << shift
            else:
                val = 0
            struct.pack_into(fmt, buf, offset, val)
        elif ftype == "ascii":
            flen = int(spec["length"])
            text = str(fields.get(name, ""))
            enc = text.encode("ascii")
            if len(enc) > flen:
                raise ValueError(f"ASCII field {name!r} exceeds {flen} bytes: {text!r}")
            buf[offset : offset + len(enc)] = enc
        elif ftype == "bytes":
            flen = int(spec["length"])
            raw = bytes.fromhex(str(fields.get(name, "")))
            if len(raw) > flen:
                raise ValueError(f"Bytes field {name!r} exceeds {flen} bytes.")
            buf[offset : offset + len(raw)] = raw
        else:
            raise ValueError(f"Unsupported schema field type: {ftype!r}")
    return bytes(buf)


class ProtocolSchema:
    """Table-driven RoboMaster protocol encoder/decoder loaded from YAML."""

    def __init__(self, raw: dict[str, Any]) -> None:
        self.raw = raw
        self.version = str(raw["schema_version"])
        framing = raw.get("framing", {})
        self.sof = int(framing.get("sof", 0xA5))
        self.crc8_init = int(framing.get("crc8", {}).get("init", 0xFF))
        self.crc16_init = int(framing.get("crc16", {}).get("init", 0xFFFF))

        self.commands: dict[int, dict[str, Any]] = {}
        for k, v in raw.get("commands", {}).items():
            cmd_id = _parse_int_key(k)
            entry = dict(v)
            if "sub_commands" in entry and isinstance(entry["sub_commands"], dict):
                entry["sub_commands"] = {
                    _parse_int_key(sk): dict(sv) for sk, sv in entry["sub_commands"].items()
                }
            self.commands[cmd_id] = entry

    @classmethod
    def from_yaml(cls, path: str | Path) -> "ProtocolSchema":
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Invalid protocol schema YAML: {path}")
        return cls(data)

    def command_length(self, cmd_id: int, sub_cmd_id: int | None = None) -> int | None:
        spec = self.commands.get(cmd_id)
        if spec is None:
            return None
        if sub_cmd_id is not None and "sub_commands" in spec:
            sub = spec["sub_commands"].get(sub_cmd_id)
            if sub is None:
                return None
            return int(sub["length"])
        if "length" in spec:
            return int(spec["length"])
        return None

    def decode_payload(self, cmd_id: int, payload: bytes, *, seq: int = 0) -> DecodedMessage:
        """Decode a payload using the loaded schema; never crashes on unknown/mismatched frames."""
        raw_hex = payload.hex()
        spec = self.commands.get(cmd_id)
        if spec is None:
            return DecodedMessage(
                cmd_id=cmd_id,
                name="unknown",
                schema_version=self.version,
                seq=seq,
                fields={},
                raw_hex=raw_hex,
                valid_schema=False,
                warning=f"Unknown cmd_id 0x{cmd_id:04X} in schema {self.version}",
            )

        name = str(spec["name"])

        # Handle 0x0301 robot interaction frames with sub-command dispatch (e.g., 0x0121)
        if "sub_commands" in spec:
            hdr_len = int(spec.get("interaction_header_bytes", 6))
            if len(payload) < hdr_len:
                return DecodedMessage(
                    cmd_id=cmd_id,
                    name=name,
                    schema_version=self.version,
                    seq=seq,
                    fields={},
                    raw_hex=raw_hex,
                    valid_schema=False,
                    warning=f"0x{cmd_id:04X} payload shorter than interaction header ({len(payload)} < {hdr_len})",
                )
            fields: dict[str, Any] = {}
            for fspec in spec.get("header_fields", []):
                _unpack_field(payload, fspec, fields)
            sub_cmd_id = int(fields.get("data_cmd_id", struct.unpack_from("<H", payload, 0)[0]))
            sub_payload = payload[hdr_len:]
            sub_spec = spec["sub_commands"].get(sub_cmd_id)
            if sub_spec is None:
                return DecodedMessage(
                    cmd_id=cmd_id,
                    name=name,
                    schema_version=self.version,
                    seq=seq,
                    fields=fields,
                    raw_hex=raw_hex,
                    valid_schema=False,
                    sub_cmd_id=sub_cmd_id,
                    warning=f"Unknown sub_cmd_id 0x{sub_cmd_id:04X} under 0x{cmd_id:04X}",
                )
            expected_sub_len = int(sub_spec["length"])
            if len(sub_payload) != expected_sub_len:
                return DecodedMessage(
                    cmd_id=cmd_id,
                    name=str(sub_spec["name"]),
                    schema_version=self.version,
                    seq=seq,
                    fields=fields,
                    raw_hex=raw_hex,
                    valid_schema=False,
                    sub_cmd_id=sub_cmd_id,
                    warning=(
                        f"Length mismatch for 0x{cmd_id:04X}/0x{sub_cmd_id:04X}: "
                        f"expected sub-payload {expected_sub_len}B (outer {hdr_len + expected_sub_len}B), "
                        f"got {len(sub_payload)}B (outer {len(payload)}B)"
                    ),
                )
            for fspec in sub_spec.get("fields", []):
                _unpack_field(sub_payload, fspec, fields)
            return DecodedMessage(
                cmd_id=cmd_id,
                name=str(sub_spec["name"]),
                schema_version=self.version,
                seq=seq,
                fields=fields,
                raw_hex=raw_hex,
                valid_schema=True,
                sub_cmd_id=sub_cmd_id,
            )

        expected_len = int(spec["length"])
        if len(payload) != expected_len:
            return DecodedMessage(
                cmd_id=cmd_id,
                name=name,
                schema_version=self.version,
                seq=seq,
                fields={},
                raw_hex=raw_hex,
                valid_schema=False,
                warning=(
                    f"Length mismatch for 0x{cmd_id:04X} ({name}): "
                    f"expected {expected_len}B, got {len(payload)}B"
                ),
            )

        fields = {}
        for fspec in spec.get("fields", []):
            _unpack_field(payload, fspec, fields)
        return DecodedMessage(
            cmd_id=cmd_id,
            name=name,
            schema_version=self.version,
            seq=seq,
            fields=fields,
            raw_hex=raw_hex,
            valid_schema=True,
        )

    def pack_payload(
        self,
        cmd_id: int,
        fields: dict[str, Any],
        *,
        sub_cmd_id: int | None = None,
        sender_id: int = 9,
        receiver_id: int = 0x8080,
    ) -> bytes:
        """Pack structured field values into a payload matching this schema."""
        spec = self.commands.get(cmd_id)
        if spec is None:
            raise KeyError(f"Unknown cmd_id 0x{cmd_id:04X} in schema {self.version}")

        if "sub_commands" in spec:
            if sub_cmd_id is None:
                raise ValueError(f"cmd_id 0x{cmd_id:04X} requires sub_cmd_id.")
            sub_spec = spec["sub_commands"].get(sub_cmd_id)
            if sub_spec is None:
                raise KeyError(f"Unknown sub_cmd_id 0x{sub_cmd_id:04X} under 0x{cmd_id:04X}")
            hdr_len = int(spec.get("interaction_header_bytes", 6))
            hdr_fields = {
                "data_cmd_id": sub_cmd_id,
                "sender_id": sender_id,
                "receiver_id": receiver_id,
            }
            hdr = _pack_fields(hdr_len, list(spec.get("header_fields", [])), hdr_fields)
            sub_body = _pack_fields(int(sub_spec["length"]), list(sub_spec.get("fields", [])), fields)
            return hdr + sub_body

        return _pack_fields(int(spec["length"]), list(spec.get("fields", [])), fields)

    def build_frame(self, cmd_id: int, payload: bytes, *, seq: int = 0) -> bytes:
        """Wrap cmd_id + payload in a full 0xA5 + CRC8 + CRC16 referee frame."""
        header = bytearray(5)
        header[0] = self.sof
        struct.pack_into("<H", header, 1, len(payload))
        header[3] = seq & 0xFF
        header[4] = crc8_dji(header[:4], init=self.crc8_init)
        body = struct.pack("<H", cmd_id) + payload
        frame_wo_crc16 = bytes(header) + body
        crc16 = crc16_dji(frame_wo_crc16, init=self.crc16_init)
        return frame_wo_crc16 + struct.pack("<H", crc16)


def load_protocol_schema(path: str | Path) -> ProtocolSchema:
    return ProtocolSchema.from_yaml(path)
