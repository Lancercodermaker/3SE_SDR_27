"""Tests for L2 AirProfile, Access Code correlator, and bidirectional AirFrameCodec."""

from __future__ import annotations

import numpy as np

from rm27_sdr.l2_airframe import AirFrameCodec, load_air_profile
from rm27_sdr.paths import configs_dir


def test_air_profile_matches_rm26_spec() -> None:
    prof = load_air_profile(configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml")
    assert prof.access_codes["info"] == bytes.fromhex("2F6F4C74B914492E")
    assert prof.access_codes["jam"] == bytes.fromhex("16E8D377151C712D")
    assert prof.header == bytes.fromhex("000F000F")
    assert prof.payload_bytes == 15
    assert prof.packet_bytes == 27
    assert prof.bit_order == "msb_first"
    assert prof.whitening == "none"
    assert prof.interleaving == "none"
    assert prof.fec == "none"


def test_airframe_roundtrip_and_bit_error_tolerance() -> None:
    prof = load_air_profile(configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml")
    codec = AirFrameCodec(prof)

    stream = bytes(range(37))  # spans 3 x 15B packets with 0xCC padding
    bits = codec.encode_stream(stream, stream_name="jam", pad=True)
    assert bits.size == 3 * 27 * 8

    # Inject random prefix noise + 1 bit flip inside first Access Code
    rng = np.random.default_rng(42)
    prefix = rng.integers(0, 2, size=53, dtype=np.uint8)
    noisy = np.concatenate([prefix, bits.copy()])
    noisy[53 + 17] ^= 1

    packets, recovered = codec.decode_bits(noisy, stream_name="jam", max_hamming=2)
    assert len(packets) == 3
    assert packets[0].hamming_distance == 1
    assert recovered[: len(stream)] == stream
    assert recovered[len(stream) :] == b"\xCC" * (45 - len(stream))


def test_soft_llr_decode() -> None:
    prof = load_air_profile(configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml")
    codec = AirFrameCodec(prof)
    payload = b"0123456789abcde"
    bits = codec.encode_stream(payload, stream_name="info", pad=False)
    llr = (bits.astype(np.float32) * 2.0 - 1.0) * 5.0
    packets, recovered = codec.decode_bits(llr, stream_name="info")
    assert len(packets) == 1
    assert recovered == payload
