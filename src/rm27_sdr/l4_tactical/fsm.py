"""L4 tactical state machine supporting single-/dual-board roles and 10 s key cooldown.

Responsibility red line (from AGENTS.md):
- Emits decoded FACTS only (`CrackedKeyEvent`, `DecodedIntelEvent`, `HealthEvent`).
- Never opens any hardware UART/referee link and never builds/transmits
  autonomous referee command packets.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any

from rm27_sdr.l0_source.base import IqTelemetry
from rm27_sdr.l1_phy.registry import PhyTelemetry
from rm27_sdr.l3_protocol.schema import DecodedMessage, ProtocolSchema


class ReceiverRole(str, Enum):
    BOTH = "both"
    INFO_ONLY = "info_only"
    JAM_FSM = "jam_fsm"


def team_from_self_id(self_id: int) -> tuple[str, str]:
    """Return (own_team, rx_team). RX always targets the OPPONENT team."""
    if self_id == 9 or (1 <= self_id <= 11):
        return "RED", "BLUE"
    if self_id == 109 or (101 <= self_id <= 111):
        return "BLUE", "RED"
    return "UNKNOWN", "UNKNOWN"


@dataclass(frozen=True)
class RadarContext:
    self_id: int
    own_team: str
    rx_team: str
    jam_level: int
    key_mutable: bool
    radar_info_raw: bytes
    fortify_active: bool = False
    fortify_chances: int = 0
    fortify_center_x_mm: int = 0
    fortify_center_y_mm: int = 0
    fortify_radius_mm: int = 0
    game_progress: int = 0
    match_time: int = 0
    referee_online: bool = True

    @classmethod
    def from_020e_payload(
        cls,
        self_id: int,
        payload: bytes,
        *,
        schema: ProtocolSchema | None = None,
        game_progress: int = 0,
        match_time: int = 0,
        referee_online: bool = True,
    ) -> "RadarContext":
        """Parse either RM26 (1B) or RM27 (8B) 0x020E payloads cleanly.

        Never hardcodes `len == 1`.
        """
        if len(payload) < 1:
            raise ValueError("0x020E payload must contain at least 1 byte.")
        own_team, rx_team = team_from_self_id(self_id)

        b0 = payload[0]
        jam_level = (b0 >> 3) & 0x03
        key_mutable = bool((b0 >> 5) & 0x01)
        fortify_active = False
        fortify_chances = 0
        fx = fy = fr = 0

        if schema is not None:
            decoded = schema.decode_payload(0x020E, payload)
            if decoded.valid_schema:
                bits0 = decoded.fields.get("radar_info_bits", {})
                jam_level = int(bits0.get("own_encrypt_level", jam_level))
                key_mutable = bool(bits0.get("key_mutable", key_mutable))
                bits1 = decoded.fields.get("radar_info_2_bits", {})
                fortify_active = bool(bits1.get("fortify_active", 0))
                fortify_chances = int(bits1.get("fortify_chances_remaining", 0))
                fx = int(decoded.fields.get("fortify_center_x_mm", 0))
                fy = int(decoded.fields.get("fortify_center_y_mm", 0))
                fr = int(decoded.fields.get("fortify_radius_mm", 0))
        elif len(payload) >= 8:
            b1 = payload[1]
            fortify_active = bool(b1 & 0x01)
            fortify_chances = (b1 >> 1) & 0x07
            fx = int.from_bytes(payload[2:4], "little")
            fy = int.from_bytes(payload[4:6], "little")
            fr = int.from_bytes(payload[6:8], "little")

        return cls(
            self_id=int(self_id),
            own_team=own_team,
            rx_team=rx_team,
            jam_level=jam_level,
            key_mutable=key_mutable,
            radar_info_raw=bytes(payload),
            fortify_active=fortify_active,
            fortify_chances=fortify_chances,
            fortify_center_x_mm=fx,
            fortify_center_y_mm=fy,
            fortify_radius_mm=fr,
            game_progress=int(game_progress),
            match_time=int(match_time),
            referee_online=bool(referee_online),
        )


@dataclass(frozen=True)
class RfPlanCommand:
    role: str
    rx_team: str
    target: str  # "concurrent_info_and_jam" | "info" | "jam_l1" | "jam_l2" | "jam_l3"
    narrow_bandwidth_active: bool
    recommended_fir_stopband_db: float
    failover_active: bool = False


@dataclass(frozen=True)
class CrackedKeyEvent:
    timestamp: float
    team: str
    level: int
    key: str
    target: str
    radar_info_raw_hex: str
    key_mutable: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DecodedIntelEvent:
    timestamp: float
    team: str
    cmd_id: int
    name: str
    schema_version: str
    seq: int
    valid_schema: bool
    fields: dict[str, Any]
    raw_hex: str
    warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class HealthEvent:
    timestamp: float
    role: str
    mode: str
    rx_team: str
    jam_level: int
    target: str
    clip_pct: float
    clip_alarm: bool
    dbfs: float
    snr_db: float
    cfo_hz: float
    cooldown_suppressed_count: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class TacticalStateMachine:
    """Drives RF plan transitions and enforces 10 s key-verification cooldown."""

    def __init__(
        self,
        role: ReceiverRole = ReceiverRole.BOTH,
        *,
        mode: str = "wideband_parallel",
        max_jam_break_level: int = 3,
        verify_cooldown_sec: float = 10.0,
        failover_to_info_after_l2: bool = False,
        l3_narrowband_on_key_done: bool = True,
    ) -> None:
        self.role = ReceiverRole(role)
        self.mode = str(mode)
        self.max_jam_break_level = int(max_jam_break_level)
        self.verify_cooldown_sec = float(verify_cooldown_sec)
        self.failover_to_info_after_l2 = bool(failover_to_info_after_l2)
        self.l3_narrowband_on_key_done = bool(l3_narrowband_on_key_done)

        self.context: RadarContext | None = None
        self.cracked_keys: dict[int, str] = {}
        self._last_key_emit_ts: float | None = None
        self._last_key_level: int | None = None
        self.cooldown_suppressed_count: int = 0
        self.last_plan: RfPlanCommand = RfPlanCommand(
            role=self.role.value,
            rx_team="UNKNOWN",
            target="concurrent_info_and_jam" if self.role == ReceiverRole.BOTH else "info",
            narrow_bandwidth_active=False,
            recommended_fir_stopband_db=60.0,
        )

    def update_context(self, ctx: RadarContext, now: float) -> RfPlanCommand:
        prev_level = self.context.jam_level if self.context is not None else None
        self.context = ctx
        # Reset verification cooldown immediately when referee confirms level advance
        if prev_level is not None and ctx.jam_level > prev_level:
            self._last_key_emit_ts = None

        plan = self._compute_plan(ctx)
        self.last_plan = plan
        return plan

    def _compute_plan(self, ctx: RadarContext) -> RfPlanCommand:
        lvl = ctx.jam_level
        if self.role == ReceiverRole.INFO_ONLY:
            return RfPlanCommand(
                role=self.role.value,
                rx_team=ctx.rx_team,
                target="info",
                narrow_bandwidth_active=True,
                recommended_fir_stopband_db=85.0,
            )

        if self.role == ReceiverRole.JAM_FSM:
            if lvl >= 3 and self.failover_to_info_after_l2:
                return RfPlanCommand(
                    role=self.role.value,
                    rx_team=ctx.rx_team,
                    target="info",
                    narrow_bandwidth_active=True,
                    recommended_fir_stopband_db=85.0,
                    failover_active=True,
                )
            if 1 <= lvl <= min(self.max_jam_break_level, 3):
                return RfPlanCommand(
                    role=self.role.value,
                    rx_team=ctx.rx_team,
                    target=f"jam_l{lvl}",
                    narrow_bandwidth_active=False,
                    recommended_fir_stopband_db=60.0,
                )
            return RfPlanCommand(
                role=self.role.value,
                rx_team=ctx.rx_team,
                target="info",
                narrow_bandwidth_active=True,
                recommended_fir_stopband_db=85.0,
            )

        # ReceiverRole.BOTH
        if self.mode == "narrowband_fsm":
            if 1 <= lvl <= min(self.max_jam_break_level, 2):
                return RfPlanCommand(
                    role=self.role.value,
                    rx_team=ctx.rx_team,
                    target=f"jam_l{lvl}",
                    narrow_bandwidth_active=False,
                    recommended_fir_stopband_db=60.0,
                )
            return RfPlanCommand(
                role=self.role.value,
                rx_team=ctx.rx_team,
                target="info",
                narrow_bandwidth_active=True,
                recommended_fir_stopband_db=85.0,
            )

        # Wideband parallel / dual_rx_split / dual_rx_coherent_anc
        l3_key_not_needed = (self.max_jam_break_level < 3) or (3 in self.cracked_keys)
        if lvl >= 3 and self.l3_narrowband_on_key_done and l3_key_not_needed:
            return RfPlanCommand(
                role=self.role.value,
                rx_team=ctx.rx_team,
                target="info",
                narrow_bandwidth_active=True,
                recommended_fir_stopband_db=85.0,
            )
        return RfPlanCommand(
            role=self.role.value,
            rx_team=ctx.rx_team,
            target="concurrent_info_and_jam",
            narrow_bandwidth_active=False,
            recommended_fir_stopband_db=60.0,
        )

    def submit_cracked_key(self, level: int, key: str, now: float) -> CrackedKeyEvent | None:
        """Emit a CrackedKeyEvent fact subject to the 10-second verification cooldown."""
        if len(key) != 6 or not key.isascii() or not key.isalnum():
            raise ValueError(f"Invalid 6-char ASCII alphanumeric jam key: {key!r}")
        if level not in (1, 2, 3):
            raise ValueError(f"Jam level must be 1..3, got {level}.")

        if (
            self._last_key_emit_ts is not None
            and (float(now) - self._last_key_emit_ts) < self.verify_cooldown_sec
        ):
            self.cooldown_suppressed_count += 1
            return None

        self.cracked_keys[level] = key
        self._last_key_emit_ts = float(now)
        self._last_key_level = level

        ctx = self.context
        if ctx is not None:
            self.last_plan = self._compute_plan(ctx)

        return CrackedKeyEvent(
            timestamp=float(now),
            team=ctx.rx_team if ctx is not None else "UNKNOWN",
            level=int(level),
            key=key,
            target=f"JAM_L{level}_KEY",
            radar_info_raw_hex=ctx.radar_info_raw.hex() if ctx is not None else "",
            key_mutable=ctx.key_mutable if ctx is not None else False,
        )

    def on_decoded_frame(
        self,
        msg: DecodedMessage,
        now: float,
    ) -> DecodedIntelEvent | CrackedKeyEvent | None:
        if msg.cmd_id == 0x0A06 and msg.valid_schema:
            key = str(msg.fields.get("key", ""))
            level = self.context.jam_level if (self.context and self.context.jam_level in (1, 2, 3)) else 1
            if len(key) == 6 and key.isascii() and key.isalnum():
                return self.submit_cracked_key(level, key, now)
            return None

        return DecodedIntelEvent(
            timestamp=float(now),
            team=self.context.rx_team if self.context is not None else "UNKNOWN",
            cmd_id=msg.cmd_id,
            name=msg.name,
            schema_version=msg.schema_version,
            seq=msg.seq,
            valid_schema=msg.valid_schema,
            fields=dict(msg.fields),
            raw_hex=msg.raw_hex,
            warning=msg.warning,
        )

    def build_health(
        self,
        telemetry: IqTelemetry | None,
        phy: PhyTelemetry | None,
        now: float,
    ) -> HealthEvent:
        return HealthEvent(
            timestamp=float(now),
            role=self.role.value,
            mode=self.mode,
            rx_team=self.context.rx_team if self.context is not None else "UNKNOWN",
            jam_level=self.context.jam_level if self.context is not None else 0,
            target=self.last_plan.target,
            clip_pct=telemetry.clip_pct if telemetry is not None else 0.0,
            clip_alarm=telemetry.clip_alarm if telemetry is not None else False,
            dbfs=telemetry.dbfs if telemetry is not None else -240.0,
            snr_db=phy.snr_db if phy is not None else -100.0,
            cfo_hz=phy.cfo_hz if phy is not None else 0.0,
            cooldown_suppressed_count=self.cooldown_suppressed_count,
        )
