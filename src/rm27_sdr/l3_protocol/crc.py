"""Official RoboMaster / DJI CRC8 (poly 0x8C reflected) and CRC16 (poly 0x8408 reflected)."""

from __future__ import annotations


def _build_crc8_table(poly_reflected: int = 0x8C) -> tuple[int, ...]:
    table: list[int] = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            if crc & 0x01:
                crc = ((crc >> 1) ^ poly_reflected) & 0xFF
            else:
                crc = (crc >> 1) & 0xFF
        table.append(crc)
    return tuple(table)


def _build_crc16_table(poly_reflected: int = 0x8408) -> tuple[int, ...]:
    table: list[int] = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            if crc & 0x0001:
                crc = ((crc >> 1) ^ poly_reflected) & 0xFFFF
            else:
                crc = (crc >> 1) & 0xFFFF
        table.append(crc)
    return tuple(table)


CRC8_TABLE = _build_crc8_table(0x8C)
CRC16_TABLE = _build_crc16_table(0x8408)


def crc8_dji(data: bytes | bytearray | memoryview, init: int = 0xFF) -> int:
    """Compute DJI CRC8 with G(x)=x^8+x^5+x^4+1 (reflected 0x8C), init=0xFF."""
    crc = init & 0xFF
    table = CRC8_TABLE
    for b in data:
        crc = table[crc ^ b]
    return crc


def crc16_dji(data: bytes | bytearray | memoryview, init: int = 0xFFFF) -> int:
    """Compute DJI CRC16 with reflected polynomial 0x8408, init=0xFFFF."""
    crc = init & 0xFFFF
    table = CRC16_TABLE
    for b in data:
        crc = (crc >> 8) ^ table[(crc ^ b) & 0xFF]
    return crc
