"""RM27-SDR NanoSDR transmitter sharing L1/L2/L3 codecs identically with RX/Sim."""

from tx_nanosdr.safety import ARM_TOKEN, SafetyError, TxRequestConfig, validate_iq_samples, validate_tx_request
from tx_nanosdr.synthesizer import (
    TxWaveformArtifact,
    synthesize_composite_wideband,
    synthesize_info_burst,
    synthesize_jam_key,
)
from tx_nanosdr.tx_app import FakeTxBackend, FileSinkTxBackend, PlutoIioTxBackend

__all__ = [
    "ARM_TOKEN",
    "FakeTxBackend",
    "FileSinkTxBackend",
    "PlutoIioTxBackend",
    "SafetyError",
    "TxRequestConfig",
    "TxWaveformArtifact",
    "synthesize_composite_wideband",
    "synthesize_info_burst",
    "synthesize_jam_key",
    "validate_iq_samples",
    "validate_tx_request",
]
