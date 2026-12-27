"""L1 PHY plugin interface and registry with reserved RM27 modulation slots."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class PhyTelemetry:
    plugin_name: str
    snr_db: float
    cfo_hz: float
    estimated_sps: float
    symbol_count: int


@dataclass(frozen=True)
class DemodResult:
    llr: np.ndarray  # float32 soft bits (positive -> 1, negative -> 0)
    hard_bits: np.ndarray  # uint8 {0, 1}
    telemetry: PhyTelemetry


class PhyPlugin(ABC):
    """Abstract L1 physical layer modulation/demodulation plugin."""

    name: str = ""
    implemented: bool = True

    @abstractmethod
    def modulate(self, bits: np.ndarray, **kwargs) -> np.ndarray:
        """Modulate 0/1 bit array into complex64 baseband IQ."""

    @abstractmethod
    def demodulate(self, iq: np.ndarray, **kwargs) -> DemodResult:
        """Demodulate complex64 baseband IQ into soft LLR, hard bits, and telemetry."""


class ReservedPhyPlugin(PhyPlugin):
    """Placeholder slot for future RM27 modulations (fsk4/psk/ofdm/fhss)."""

    implemented: bool = False

    def __init__(self, name: str) -> None:
        self.name = name

    def modulate(self, bits: np.ndarray, **kwargs) -> np.ndarray:
        raise NotImplementedError(f"PHY plugin {self.name!r} is reserved for RM27 rules.")

    def demodulate(self, iq: np.ndarray, **kwargs) -> DemodResult:
        raise NotImplementedError(f"PHY plugin {self.name!r} is reserved for RM27 rules.")


class PhyRegistry:
    """Registry mapping plugin identifiers to PhyPlugin instances."""

    def __init__(self) -> None:
        self._plugins: dict[str, PhyPlugin] = {}

    def register(self, plugin: PhyPlugin) -> None:
        if not plugin.name:
            raise ValueError("PhyPlugin must define a non-empty name.")
        self._plugins[plugin.name] = plugin

    def get(self, name: str) -> PhyPlugin:
        if name not in self._plugins:
            raise KeyError(
                f"Unknown PHY plugin {name!r}. Registered: {sorted(self._plugins)}"
            )
        return self._plugins[name]

    def list_plugins(self) -> list[str]:
        return sorted(self._plugins)

    def list_implemented(self) -> list[str]:
        return sorted(k for k, v in self._plugins.items() if v.implemented)


def default_registry() -> PhyRegistry:
    """Create the default PHY registry with gfsk_rm26 and reserved RM27 slots."""
    from rm27_sdr.l1_phy.gfsk_rm26 import GfskRm26Plugin

    reg = PhyRegistry()
    reg.register(GfskRm26Plugin())
    for reserved_name in ("fsk4", "psk", "ofdm", "fhss"):
        reg.register(ReservedPhyPlugin(reserved_name))
    return reg
