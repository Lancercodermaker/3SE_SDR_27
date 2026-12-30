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
    """Direct python3-libiio Pluto/NanoSDR live TX backend (works on 1R1T and TX-only units)."""

    def __init__(self, cfg: TxRequestConfig) -> None:
        validate_tx_request(cfg, dry_run=True, arm_token=None)
        self.cfg = cfg
        self._ctx: Any = None
        self._phy: Any = None
        self._txdev: Any = None
        self._txbuf: Any = None

    def _connect(self) -> None:
        if self._ctx is not None:
            return
        try:
            import iio  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("python3-libiio ('iio') is required for live NanoSDR TX.") from exc
        ctx = iio.Context(self.cfg.uri)
        phy = ctx.find_device("ad9361-phy")
        txdev = ctx.find_device("cf-ad9361-dds-core-lpc")
        if phy is None or txdev is None:
            raise RuntimeError(f"AD936x TX devices not found at {self.cfg.uri}.")
        self._ctx = ctx
        self._phy = phy
        self._txdev = txdev

    def start_cyclic(
        self,
        artifact: TxWaveformArtifact,
        *,
        dry_run: bool,
        arm_token: str | None,
    ) -> None:
        """Configure TX chain and start cyclic DMA transmission without blocking."""
        validate_tx_request(self.cfg, dry_run=dry_run, arm_token=arm_token)
        validate_iq_samples(artifact.samples)
        if dry_run:
            return
        import iio  # type: ignore[import-not-found]

        self._connect()
        tx_lo = self._phy.find_channel("altvoltage1", True)
        if tx_lo is None:
            raise RuntimeError("TX_LO (altvoltage1) not found on ad9361-phy.")
        tx0 = self._phy.find_channel("voltage0", True)
        if tx0 is None:
            raise RuntimeError("TX voltage0 channel not found on ad9361-phy.")

        # Set frequency, sample rate, bandwidth, and safe gain before enabling TX_LO
        tx_lo.attrs["frequency"].value = str(int(self.cfg.center_freq_hz))
        tx0.attrs["sampling_frequency"].value = str(int(self.cfg.sample_rate_hz))
        tx0.attrs["rf_bandwidth"].value = str(int(self.cfg.bandwidth_hz))
        tx0.attrs["hardwaregain"].value = f"{float(self.cfg.gain_db):.2f}"
        if "powerdown" in tx_lo.attrs:
            tx_lo.attrs["powerdown"].value = "0"

        ch_i = self._txdev.find_channel("voltage0", True)
        ch_q = self._txdev.find_channel("voltage1", True)
        if ch_i is None or ch_q is None:
            raise RuntimeError("TX DMA voltage0/voltage1 channels not found.")
        ch_i.enabled = True
        ch_q.enabled = True

        samples = np.asarray(artifact.samples, dtype=np.complex64)
        i_data = np.clip(np.rint(np.real(samples) * _PLUTO_IQ_FULL_SCALE), -32767, 32767).astype("<i2")
        q_data = np.clip(np.rint(np.imag(samples) * _PLUTO_IQ_FULL_SCALE), -32767, 32767).astype("<i2")

        self._txbuf = iio.Buffer(self._txdev, int(samples.size), True)
        ch_i.write(self._txbuf, bytearray(i_data.tobytes()), raw=True)
        ch_q.write(self._txbuf, bytearray(q_data.tobytes()), raw=True)
        self._txbuf.push()

    def transmit(self, artifact: TxWaveformArtifact, *, dry_run: bool, arm_token: str | None) -> None:
        self.start_cyclic(artifact, dry_run=dry_run, arm_token=arm_token)
        if dry_run:
            return
        time.sleep(float(self.cfg.duration_s))

    def stop(self) -> None:
        if self._phy is not None:
            try:
                tx0 = self._phy.find_channel("voltage0", True)
                if tx0 is not None and "hardwaregain" in tx0.attrs:
                    tx0.attrs["hardwaregain"].value = "-89.75"
                tx_lo = self._phy.find_channel("altvoltage1", True)
                if tx_lo is not None and "powerdown" in tx_lo.attrs:
                    tx_lo.attrs["powerdown"].value = "1"
            except Exception:
                pass
        self._txbuf = None
        if self._txdev is not None:
            try:
                for name in ("voltage0", "voltage1"):
                    ch = self._txdev.find_channel(name, True)
                    if ch is not None:
                        ch.enabled = False
            except Exception:
                pass
        self._txdev = None
        self._phy = None
        self._ctx = None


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
