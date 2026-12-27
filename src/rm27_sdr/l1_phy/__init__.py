"""L1 PHY plugin registry and modulation/demodulation implementations."""

from rm27_sdr.l1_phy.anc_2x2 import ComplexNlmsAnc, estimate_channel_phase_offset
from rm27_sdr.l1_phy.gfsk_rm26 import (
    DEFAULT_BT,
    DEFAULT_RX_SPS_RANGE_1MSPS,
    NOMINAL_SPS_AT_1MSPS,
    NOMINAL_SYMBOL_RATE_HZ,
    GfskRm26Plugin,
)
from rm27_sdr.l1_phy.registry import (
    DemodResult,
    PhyPlugin,
    PhyRegistry,
    PhyTelemetry,
    ReservedPhyPlugin,
    default_registry,
)

__all__ = [
    "ComplexNlmsAnc",
    "DEFAULT_BT",
    "DEFAULT_RX_SPS_RANGE_1MSPS",
    "DemodResult",
    "GfskRm26Plugin",
    "NOMINAL_SPS_AT_1MSPS",
    "NOMINAL_SYMBOL_RATE_HZ",
    "PhyPlugin",
    "PhyRegistry",
    "PhyTelemetry",
    "ReservedPhyPlugin",
    "default_registry",
    "estimate_channel_phase_offset",
]
