"""Tests for L3 DJI CRC and dual-version RM26 V1.3.1 / RM27 V1.0.0 schemas."""

from __future__ import annotations

from rm27_sdr.l3_protocol import (
    RefereeFrameStreamParser,
    crc8_dji,
    crc16_dji,
    load_protocol_schema,
)
from rm27_sdr.paths import configs_dir


def _crc8_ref(data: bytes) -> int:
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc >> 1) ^ 0x8C) & 0xFF if (crc & 1) else (crc >> 1) & 0xFF
    return crc


def _crc16_ref(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc >> 1) ^ 0x8408) & 0xFFFF if (crc & 1) else (crc >> 1) & 0xFFFF
    return crc


def test_crc_matches_bitwise_reference() -> None:
    sample = b"\xA5\x06\x00\x07\x91\x06\x0Aabcdef"
    assert crc8_dji(sample[:4]) == _crc8_ref(sample[:4])
    assert crc16_dji(sample) == _crc16_ref(sample)


def test_rm26_and_rm27_schema_roundtrip_and_length_expansion() -> None:
    rm26 = load_protocol_schema(configs_dir() / "protocol_schemas" / "rm26_v1_3_1.yaml")
    rm27 = load_protocol_schema(configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml")

    assert rm26.command_length(0x020E) == 1
    assert rm27.command_length(0x020E) == 8
    assert rm26.command_length(0x0301, 0x0121) == 8
    assert rm27.command_length(0x0301, 0x0121) == 13
    assert rm26.command_length(0x0A04) == 8
    assert rm27.command_length(0x0A04) == 12
    assert rm26.command_length(0x0A05) == 36
    assert rm27.command_length(0x0A05) == 47

    # RM26 0x020E (1B)
    p26_020e = rm26.pack_payload(
        0x020E,
        {
            "radar_info_bits": {
                "double_vuln_chances": 1,
                "enemy_double_vuln_active": 0,
                "own_encrypt_level": 2,
                "key_mutable": 1,
            }
        },
    )
    assert len(p26_020e) == 1
    d26 = rm26.decode_payload(0x020E, p26_020e)
    assert d26.valid_schema is True
    assert d26.fields["radar_info_bits"]["own_encrypt_level"] == 2

    # RM27 0x020E (8B)
    p27_020e = rm27.pack_payload(
        0x020E,
        {
            "radar_info_bits": {"own_encrypt_level": 3, "key_mutable": 0},
            "radar_info_2_bits": {"fortify_active": 1, "fortify_chances_remaining": 2},
            "fortify_center_x_mm": 1200,
            "fortify_center_y_mm": 3400,
            "fortify_radius_mm": 500,
        },
    )
    assert len(p27_020e) == 8
    d27 = rm27.decode_payload(0x020E, p27_020e)
    assert d27.valid_schema is True
    assert d27.fields["radar_info_2_bits"]["fortify_active"] == 1
    assert d27.fields["fortify_radius_mm"] == 500

    # RM26 & RM27 0x0301 / 0x0121 (outer 14B -> 19B)
    p26_0121 = rm26.pack_payload(
        0x0301,
        {"radar_cmd": 1, "password_cmd": 2, "password": "Ab12Cd"},
        sub_cmd_id=0x0121,
    )
    assert len(p26_0121) == 14
    d26_0121 = rm26.decode_payload(0x0301, p26_0121)
    assert d26_0121.valid_schema is True
    assert d26_0121.fields["password"] == "Ab12Cd"

    p27_0121 = rm27.pack_payload(
        0x0301,
        {
            "radar_cmd": 1,
            "password_cmd": 2,
            "password": "Zy98Wx",
            "armor_fortify_cmd": 1,
            "fortify_center_x_mm": 400,
            "fortify_center_y_mm": 600,
        },
        sub_cmd_id=0x0121,
    )
    assert len(p27_0121) == 19
    d27_0121 = rm27.decode_payload(0x0301, p27_0121)
    assert d27_0121.valid_schema is True
    assert d27_0121.fields["armor_fortify_cmd"] == 1
    assert d27_0121.fields["fortify_center_x_mm"] == 400

    # RM27 0x0A05 (47B)
    p27_0a05 = rm27.pack_payload(
        0x0A05,
        {
            "heavy_recovery_pct": 10,
            "sentry_posture": 6,
            "heavy_state": 2,
            "sentry_state": 3,
            "enemy_fortify_center_x_mm": 777,
            "enemy_fortify_center_y_mm": 888,
            "enemy_fortify_radius_mm": 250,
        },
    )
    assert len(p27_0a05) == 47
    d27_0a05 = rm27.decode_payload(0x0A05, p27_0a05)
    assert d27_0a05.valid_schema is True
    assert d27_0a05.fields["sentry_posture"] == 6
    assert d27_0a05.fields["enemy_fortify_radius_mm"] == 250


def test_stream_parser_cross_chunk_and_unknown_raw_hex_passthrough() -> None:
    rm27 = load_protocol_schema(configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml")
    parser = RefereeFrameStreamParser(rm27)

    f_key = rm27.build_frame(0x0A06, b"fcYqTC", seq=7)
    f_unknown = rm27.build_frame(0x0AFF, b"\xDE\xAD\xBE\xEF", seq=8)
    f_bad_len = rm27.build_frame(0x020E, b"\x11\x22", seq=9)  # wrong length (neither 1 nor 8)
    stream = b"\xCC\xCC" + f_key + f_unknown + f_bad_len

    # Feed in 15-byte air-packet chunks
    msgs = []
    for i in range(0, len(stream), 15):
        msgs.extend(parser.feed(stream[i : i + 15]))

    assert len(msgs) == 3
    assert msgs[0].cmd_id == 0x0A06 and msgs[0].valid_schema and msgs[0].fields["key"] == "fcYqTC"
    assert msgs[1].cmd_id == 0x0AFF and not msgs[1].valid_schema and msgs[1].raw_hex == "deadbeef"
    assert msgs[2].cmd_id == 0x020E and not msgs[2].valid_schema and msgs[2].raw_hex == "1122"
    assert parser.stats.unknown_cmd_count == 1
    assert parser.stats.schema_mismatch_count == 1
