"""NanoSDR / Pluto transmitter backend adapters and CLI entrypoint."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from rm27_sdr.paths import configs_dir
from tx_nanosdr.safety import (
    TxRequestConfig,
    require_arm_token,
    validate_iq_samples,
    validate_tx_request,
)
from tx_nanosdr.synthesizer import (
    TxWaveformArtifact,
    synthesize_composite_wideband,
    synthesize_info_burst,
    synthesize_jam_key,
)

_PLUTO_IQ_FULL_SCALE = 1 << 14


class TxBackend(Protocol):
    def transmit(self, artifact: TxWaveformArtifact, *, dry_run: bool, arm_token: str | None) -> None: ...
    def stop(self) -> None: ...


class FakeTxBackend:
    """In-memory mock TX backend for unit testing."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.last_artifact: TxWaveformArtifact | None = None

    def transmit(self, artifact: TxWaveformArtifact, *, dry_run: bool, arm_token: str | None) -> None:
        validate_iq_samples(artifact.samples)
        if dry_run:
            self.calls.append("dry_run")
            self.last_artifact = artifact
            return
        require_arm_token(arm_token)
        self.calls.append("transmit")
        self.last_artifact = artifact

    def stop(self) -> None:
        self.calls.append("stop")


class FileSinkTxBackend:
    """Writes synthesized complex64 IQ plus provenance JSON to disk (safe offline)."""

    def __init__(self, out_path: str | Path) -> None:
        self.out_path = Path(out_path)
        self.meta_path = self.out_path.with_suffix(".provenance.json")

    def transmit(self, artifact: TxWaveformArtifact, *, dry_run: bool, arm_token: str | None) -> None:
        validate_iq_samples(artifact.samples)
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        artifact.samples.astype(np.complex64, copy=False).tofile(self.out_path)
        self.meta_path.write_text(
            json.dumps(artifact.provenance, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def stop(self) -> None:
        return None


class PlutoIioTxBackend:
    """Lazy-loading Pluto/NanoSDR live TX backend with explicit arm-token safety."""

    def __init__(self, cfg: TxRequestConfig) -> None:
        validate_tx_request(cfg, dry_run=True, arm_token=None)
        self.cfg = cfg
        self._device: Any = None

    def _connect(self) -> None:
        if self._device is not None:
            return
        try:
            import adi  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("pyadi-iio ('adi') is not installed for live NanoSDR TX.") from exc
        dev = adi.Pluto(uri=self.cfg.uri)
        dev.sample_rate = int(self.cfg.sample_rate_hz)
        dev.tx_lo = int(self.cfg.center_freq_hz)
        dev.tx_hardwaregain_chan0 = float(self.cfg.gain_db)
        dev.tx_rf_bandwidth = int(self.cfg.bandwidth_hz)
        self._device = dev

    def transmit(self, artifact: TxWaveformArtifact, *, dry_run: bool, arm_token: str | None) -> None:
        validate_tx_request(self.cfg, dry_run=dry_run, arm_token=arm_token)
        validate_iq_samples(artifact.samples)
        if dry_run:
            return
        self._connect()
        codes = np.empty(artifact.samples.shape, dtype=np.complex64)
        codes.real = np.rint(np.real(artifact.samples) * _PLUTO_IQ_FULL_SCALE).astype(np.int16)
        codes.imag = np.rint(np.imag(artifact.samples) * _PLUTO_IQ_FULL_SCALE).astype(np.int16)
        self._device.tx_cyclic_buffer = True
        self._device.tx(codes)
        time.sleep(float(self.cfg.duration_s))

    def stop(self) -> None:
        if self._device is None:
            return
        try:
            self._device.tx_hardwaregain_chan0 = -89.75
        finally:
            self._device.tx_destroy_buffer()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="RM27-SDR NanoSDR controlled lab transmitter.")
    ap.add_argument("--mode", choices=("jam", "info", "composite"), default="jam")
    ap.add_argument("--key", default="fcYqTC")
    ap.add_argument("--air-profile", type=Path, default=configs_dir() / "air_profiles" / "rm26_gfsk_v1_5.yaml")
    ap.add_argument("--protocol-schema", type=Path, default=configs_dir() / "protocol_schemas" / "rm27_v1_0_0.yaml")
    ap.add_argument("--backend", choices=("fake", "file", "pluto_iio"), default="fake")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--uri", default="ip:192.168.2.1")
    ap.add_argument("--sample-rate", type=int, default=1_000_000)
    ap.add_argument("--center-freq", type=int, default=434_920_000)
    ap.add_argument("--gain-db", type=float, default=-40.0)
    ap.add_argument("--duration-s", type=float, default=1.0)
    ap.add_argument("--dry-run", action="store_true", default=True)
    ap.add_argument("--live", action="store_true", help="Disable dry-run (requires --arm-token).")
    ap.add_argument("--arm-token", default=None)
    args = ap.parse_args(argv)

    dry_run = not args.live
    if args.mode == "jam":
        art = synthesize_jam_key(
            args.key,
            air_profile_path=args.air_profile,
            schema_path=args.protocol_schema,
            sample_rate_hz=args.sample_rate,
            center_freq_hz=args.center_freq,
        )
    elif args.mode == "info":
        art = synthesize_info_burst(
            [(0x0A01, {"heavy_x_cm": 1200, "heavy_y_cm": 340, "sentry_x_cm": 2100, "sentry_y_cm": 800})],
            air_profile_path=args.air_profile,
            schema_path=args.protocol_schema,
            sample_rate_hz=args.sample_rate,
            center_freq_hz=args.center_freq,
        )
    else:
        info = synthesize_info_burst(
            [(0x0A01, {"heavy_x_cm": 1200, "heavy_y_cm": 340})],
            air_profile_path=args.air_profile,
            schema_path=args.protocol_schema,
        )
        jam = synthesize_jam_key(
            args.key,
            air_profile_path=args.air_profile,
            schema_path=args.protocol_schema,
        )
        art = synthesize_composite_wideband(info, jam, sample_rate_hz=max(2_000_000, args.sample_rate))

    if args.backend == "fake":
        backend: TxBackend = FakeTxBackend()
    elif args.backend == "file":
        if args.out is None:
            raise SystemExit("--out is required for --backend file")
        backend = FileSinkTxBackend(args.out)
    else:
        cfg = TxRequestConfig(
            uri=args.uri,
            sample_rate_hz=art.sample_rate_hz,
            center_freq_hz=art.center_freq_hz,
            bandwidth_hz=art.bandwidth_hz,
            gain_db=args.gain_db,
            duration_s=args.duration_s,
        )
        backend = PlutoIioTxBackend(cfg)

    try:
        backend.transmit(art, dry_run=dry_run, arm_token=args.arm_token)
    finally:
        backend.stop()
    print(json.dumps(art.provenance, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
