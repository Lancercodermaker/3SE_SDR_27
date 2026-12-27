"""Streaming 0xA5 + CRC8 + cmd_id + CRC16 frame parser across 15B air chunks."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from rm27_sdr.l3_protocol.crc import crc8_dji, crc16_dji
from rm27_sdr.l3_protocol.schema import DecodedMessage, ProtocolSchema


@dataclass
class StreamStats:
    frames_ok: int = 0
    crc8_fail: int = 0
    crc16_fail: int = 0
    unknown_cmd_count: int = 0
    schema_mismatch_count: int = 0


class RefereeFrameStreamParser:
    """Reassembles and validates referee frames from arbitrary byte chunks."""

    def __init__(self, schema: ProtocolSchema, *, max_data_len: int = 512) -> None:
        self.schema = schema
        self.max_data_len = int(max_data_len)
        self._buf = bytearray()
        self.stats = StreamStats()

    def reset(self) -> None:
        self._buf.clear()
        self.stats = StreamStats()

    def feed(self, chunk: bytes) -> list[DecodedMessage]:
        """Append incoming bytes and return all complete CRC-valid decoded messages."""
        if chunk:
            self._buf.extend(chunk)
        messages: list[DecodedMessage] = []
        sof = self.schema.sof
        crc8_init = self.schema.crc8_init
        crc16_init = self.schema.crc16_init

        idx = 0
        buf = self._buf
        buf_len = len(buf)

        while idx < buf_len:
            pos = buf.find(sof, idx)
            if pos == -1:
                idx = buf_len
                break
            if pos + 5 > buf_len:
                idx = pos
                break

            header = buf[pos : pos + 5]
            if crc8_dji(header[:4], init=crc8_init) != header[4]:
                self.stats.crc8_fail += 1
                idx = pos + 1
                continue

            data_len = struct.unpack_from("<H", header, 1)[0]
            if data_len > self.max_data_len:
                self.stats.crc8_fail += 1
                idx = pos + 1
                continue

            total_len = 5 + 2 + data_len + 2
            if pos + total_len > buf_len:
                idx = pos
                break

            frame = bytes(buf[pos : pos + total_len])
            expected_crc16 = struct.unpack_from("<H", frame, total_len - 2)[0]
            actual_crc16 = crc16_dji(frame[:-2], init=crc16_init)
            if actual_crc16 != expected_crc16:
                self.stats.crc16_fail += 1
                idx = pos + 1
                continue

            seq = int(frame[3])
            cmd_id = struct.unpack_from("<H", frame, 5)[0]
            payload = frame[7 : 7 + data_len]
            msg = self.schema.decode_payload(cmd_id, payload, seq=seq)
            self.stats.frames_ok += 1
            if not msg.valid_schema:
                if msg.name == "unknown":
                    self.stats.unknown_cmd_count += 1
                else:
                    self.stats.schema_mismatch_count += 1
            messages.append(msg)
            idx = pos + total_len

        if idx > 0:
            del buf[:idx]
        return messages
