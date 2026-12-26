# AGENTS.md — RM27-SDR Long-Term Engineering Memory

> Root-level project memory for RoboMaster 2027 Radar Wireless (RM27-SDR).
> All sessions, contributors, and cross-machine checkouts must obey these invariants.

## 1. Repository & Cross-OS Workspace Layout
- **Git remote**: `https://github.com/Lancercodermaker/3SE_SDR_27.git` (branch `main`).
- **Development host**: Native Ubuntu 24.04 ext4 (never compile directly on NTFS).
- **Competition target host**: Ubuntu 22.04 LTS + ROS 2 Humble (co-located with main radar stack).
- **External assets (`Datasets/`, `Docs/`, `Hardware/`)**: Always mounted read-only (e.g., `/mnt/win_e/SDR27` on Linux, `/mnt/e/SDR27` on WSL2, `E:/SDR27` on Windows).
  - **NEVER hardcode Windows drive letters (`E:\`)** in source code or YAML configs.
  - Resolve all external asset paths exclusively through `RM27_ASSETS_ROOT` (env / `.env` / CLI override / `rm27_sdr.paths`).
- **Read-only rule**: `Datasets/` (26-season captures, 47.11 GB deduplicated) is strictly read-only (`np.memmap(..., mode="r")`). Never modify, move, or delete any file in `Datasets/`.

## 2. Hardware & Near-Field Physical Constraints
- **Receiver**: **LDSDR rev3.1** (`XC7Z010 + AD9361 2R2T`) with 5025 active fan top plate (`hw_cooling/`).
  - Dual Type-C VBUS rails are shorted directly without backfeed protection: **must use single Type-C independent 5V ≥ 3A power** + **Gigabit Ethernet (`ip:192.168.3.10`)** over 3–5 m Cat6 cable.
  - Competition mode is **RX-only** (TX disabled to save power/heat/FPGA resources).
- **Lab Transmitter**: **NanoSDR** (Pluto-compatible IIO). Reference baseline lives read-only in `tx_nanosdr_26ref/`.
- **Venue near-field geometry** (see `Docs/venue_photos/` & `configs/sim_profiles/venue_nearfield_2026.yaml`):
  - Official black metal TX box: `426 × 509 × 190 mm`.
  - Acrylic window contains `2 groups × 4` vertical polarized SMA stub antennas (`A–B` spacing `93 mm`).
  - Reference coordinates (mm, `Y` up): `A=(669, 65, 420)`, `B=(762, 65, 420)`, `RX=(633, 211, 516)`.
  - Distances: `A→RX = 178 mm` (`~0.26λ` at 433 MHz), `B→RX = 217 mm` (`~0.31λ`) — deep reactive near-field coupling zone.

## 3. AD9361 2R2T Constraints & Three-Phase RX Evolution
- **Strict AD9361 hardware boundary**:
  - `RX1` and `RX2` **share a single RX LO, sample rate, and `rx_rf_bandwidth`** (cannot tune to far-apart RF bands on one board).
  - `gain_control_mode` and `hardwaregain` are **completely independent** per channel.
  - Shared LO provides natural **phase coherence** (fixed constant $\Delta\theta$ after tuning).
  - GNU Radio dual-RX driver pattern: `iio.fmcomms2_source_fc32(uri, [True, True, True, True], buffer_size)` with `set_gain_mode(0/1, ...)` and `set_gain(0/1, ...)`.
- **Three-phase evolution** (L0/L1 interfaces reserved upfront):
  - **Phase A (Baseline)**: Single-port wideband parallel capture + L3 dynamic bandwidth narrowing + one-switch narrowband fallback FSM.
  - **Phase B (Recommended competition default)**: Dual-port role split — `RX1` low-gain wideband for 1/2/3-level jammers, `RX2` narrowband BPF (or offset antenna) + high gain for weak info wave (or spatial diversity + CRC selection when no BPF).
  - **Phase C (Coherent near-field ANC)**: 2×2 complex NLMS/MVDR interference cancellation $y[n] = x_1[n] - w^*[n]x_2[n]$ with startup phase calibration (prime candidate for Zynq-7010 PL offload, only 4 DSP48E1 slices + DDC).

## 4. RF Front-End Strategy & Single-/Dual-Board Roles
- **RM26 physical-layer pain point**: Info (`-60 dBm`) vs. Jammer (`-10 dBm`) = `50 dB` JSR; Level 3 guard band is `5 kHz`; AD9361 12-bit ADC effective dynamic range is `~65–68 dB`.
- **Primary chain**: Wideband single capture + parallel digital DDC (`freq_xlating_fir_filter_ccf`, `pfb_channelizer_ccf` reserved for uniform multi-channel) + hardware LO offset (default `400 kHz` to avoid DC/LO leakage) + real-time `clip%` alarm (`>= 0.5%`).
- **Dynamic RF Plan (linked to `0x020E`)**: Keep info+jammer concurrent in L1/L2; once `0x020E` reports L3 and L3 key is no longer needed, narrow analog `rx_rf_bandwidth` around info and switch to high-stopband FIR (`>80 dB`).
- **Fallback switch**: One-config toggle to narrowband staged FSM (`jam1 -> jam2 -> info`).
- **Single-board ↔ dual-board role modes** (transparent to L3/L4 and ROS 2 bridge):
  - `--role both`: Single LDSDR decoding both info and jammer.
  - `--role info_only`: Primary board locked narrowband on info (supports `RX1+RX2` coherent ANC/diversity).
  - `--role jam_fsm`: Secondary board running `L1 -> L2` FSM; optionally fails over to `info` hot standby after L2 key crack.

## 5. Five-Layer Rule-Decoupled Architecture (`src/rm27_sdr/`)
- **L0 (`l0_source/`, `configs/rf_profiles/*.yaml`)**: Unified `IqSource` (`iio_ldsdr` / `file_replay` / `rf_sim`).
- **L1 (`l1_phy/`)**: `PhyPlugin` registry. `gfsk_rm26` (CFO tracking, `47–52 SPS @ 1 MSPS` timing recovery, soft-bit LLR + SNR/CFO telemetry); reserved slots: `fsk4`, `psk`, `ofdm`, `fhss`.
- **L2 (`l2_airframe/`, `configs/air_profiles/*.yaml`)**: Bidirectional `AirFrameCodec` (preamble, Access Code, bit order, whitening, interleaving, FEC externalized) + 64-bit Access Code fast correlator. **TX, RX, and Simulator MUST share the exact same `air_profiles/*.yaml` and codec.**
- **L3 (`l3_protocol/`, `configs/protocol_schemas/*.yaml`)**:
  - Frame: `0xA5` + `data_length(LE u16)` + `seq(u8)` + `CRC8(G(x)=x^8+x^5+x^4+1, init=0xFF)` + `cmd_id(LE u16)` + `data` + `CRC16(init=0xFFFF, poly 0x8408 reflected, LE)`.
  - Dual-version table-driven schemas: `rm26_v1_3_1.yaml` and `rm27_v1_0_0.yaml`.
  - Key RM26 → RM27 changes (verified from official PDFs):
    - `0x020E`: `1B → 8B` (adds `radar_info_2` + fortify center `x/y` + radius mm).
    - `0x0301/0x0121`: `8B → 13B` (adds `armor_fortify_cmd` + center `x/y` mm; enforces **10 s key-verification cooldown** on `password_cmd == 2`).
    - `0x0A04`: `8B → 12B`.
    - `0x0A05`: `36B → 47B` (adds major states + enemy fortify center/radius).
    - Lineup slots: `1/3/4/7` active, `2/5` reserved.
    - Unknown `cmd_id` or length mismatch: never crash; passthrough as `raw_hex`.
- **L4 (`l4_tactical/`)**: Tactical FSM + ZeroMQ bus (`ipc:///run/rm27_sdr/*.sock` on Linux, `tcp://127.0.0.1:<port>` on Windows).
  - **ZERO ROS 2 runtime imports** inside `src/rm27_sdr/`.
  - Context subscribers **MUST set `zmq.CONFLATE=1` BEFORE `connect()`**.
- **ROS 2 Bridge (`ros2_bridge/zmq_sdr_bridge/`)**: Ultra-thin Humble node (`Reliable + Transient Local` QoS, `ROS_LOCALHOST_ONLY=1`, `rmw_cyclonedds_cpp`) bridging `/judge/radar_context`, `/sdr/decoded_intel`, `/sdr/cracked_key`, `/sdr/health`.

## 6. Ubuntu 22.04 Deployment Consistency
- Maintain `docker/Dockerfile.sdr-ubuntu22` (`ubuntu:22.04` + GNU Radio 3.10 + `libiio` + `pyzmq`) and `docker/Dockerfile.ros2-humble-bridge` (`osrf/ros:humble-desktop` + `rmw_cyclonedds_cpp`).

## 7. Open-Source License Red Lines & Approved References
- **GPLv3 (Clean-room architecture ideas ONLY — NEVER copy source code)**: `PinyRadioV2`, `RMUC2026_RF`.
- **Preferred MIT/BSD/Apache references**: T-DT `RM_sdr`, `TCR-RM2026-Radar`, `CombatRadarSdr2026`, `analogdevicesinc/hdl`, `analogdevicesinc/pyadi-iio`, `DSheirer/sdrtrunk`, `robotastic/trunk-recorder`, `karel/gr-adapt`, `cevans01/gr-adaptive`, `fromconcepttocircuit/adalm-pluto-beamforming-2tx`.
- **`FutureSDR`**: Monitor only; **do NOT place in the competition main chain**.
- **Zynq-7010 PL offload (`fpga_zynq/`)**: Deferred until GNU Radio baseline passes full HIL regression with measurable benchmarks.
