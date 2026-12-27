"""Gate M3 GNU Radio 3.10 channel impairment chain and AD9361 nonlinearity model."""

from rf_sim.channel.impairments import (
    ChannelImpairmentConfig,
    apply_adc_nonlinearity,
    apply_gnuradio_channel_impairments,
    simulate_dual_rx_nearfield,
)

__all__ = [
    "ChannelImpairmentConfig",
    "apply_adc_nonlinearity",
    "apply_gnuradio_channel_impairments",
    "simulate_dual_rx_nearfield",
]
