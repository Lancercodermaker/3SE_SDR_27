# AGENTS.md — RM27-SDR Long-Term Engineering Memory

> Root-level project memory for RoboMaster 2027 Radar Wireless (RM27-SDR).
> All sessions, contributors, and cross-machine checkouts must obey these invariants.
> Paths tagged `[M0]`–`[M5]` are scheduled deliverables to be created on Ubuntu 24.04 ext4.

## 1. Repository & Cross-OS Workspace Layout
- **Git remote**: `https://github.com/Lancercodermaker/3SE_SDR_27.git` (branch `main`).
- **Development host**: Native Ubuntu 24.04 ext4 (never compile directly on NTFS).
- **Competition target host**: Ubuntu 22.04 LTS + ROS 2 Humble (co-located with main radar stack).
- **External assets (`$RM27_ASSETS_ROOT`)**: Always mounted read-only (e.g., `/mnt/win_e/SDR27` on Linux, `/mnt/e/SDR27` on WSL2, `<DRIVE>:/SDR27` on Windows).
  - **NEVER hardcode Windows drive letters** (such as `X:\` or `X:/`) in source code, tests, docs, or YAML configs.
  - Resolve all external asset paths exclusively through `RM27_ASSETS_ROOT` (env / `.env` / CLI override / `rm27_sdr.paths` at `src/rm27_sdr/paths.py [M0]`).
- **External read-only directories under `$RM27_ASSETS_ROOT`**:
  - `$RM27_ASSETS_ROOT/Datasets/` (26-season captures, 47.11 GB deduplicated; strictly read-only via `np.memmap(..., mode="r")`; never modify, move, or delete).
  - `$RM27_ASSETS_ROOT/Docs/venue_photos/` (4 venue & simulation reference photos + `README.md`).
  - `$RM27_ASSETS_ROOT/Docs/RoboMaster/` (RM2026 V1.5.0/V1.3.1 & RM2027 V1.0.0 PDFs).
  - `$RM27_ASSETS_ROOT/Hardware/` (LDSDR rev3.1 schematics, firmware, DXF).

## 2. Hardware & Near-Field Physical Constraints
- **Receiver**: **LDSDR rev3.1** (`XC7Z010 + AD9361 2R2T`) with 5025 active fan top plate (`hw_cooling/`).
  - Dual Type-C VBUS rails are shorted directly without backfeed protection: **must use single Type-C independent 5V ≥ 3A power** + **Gigabit Ethernet (`ip:192.168.3.10`)** over 3–5 m Cat6 cable.
  - Competition mode is **RX-only** (TX disabled to save power, heat, and FPGA resources).
- **Lab Transmitter**: **NanoSDR** (Pluto-compatible IIO). Read-only 26-season reference baseline lives in `tx_nanosdr_26ref/`.
- **Venue near-field geometry** (source photos: `$RM27_ASSETS_ROOT/Docs/venue_photos/`; planned config: `configs/sim_profiles/venue_nearfield_2026.yaml [M0]`):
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

## 5. Five-Layer Rule-Decoupled Architecture (`src/rm27_sdr/ [M0]`)
- **L0 (`src/rm27_sdr/l0_source/ [M0]`, `configs/rf_profiles/ [M0]`)**: Unified `IqSource` (`iio_ldsdr` / `file_replay` / `rf_sim`).
- **L1 (`src/rm27_sdr/l1_phy/ [M0]`)**: `PhyPlugin` registry.
  - `gfsk_rm26`: **`nominal 52 SPS @ 1 MSPS (19.230769 ksym/s); RX timing search tolerance 47–52 SPS`**. TX and simulator MUST always use the nominal symbol rate; only the RX timing search tolerates `47–52 SPS` clock drift. Outputs soft-bit LLR + SNR/CFO telemetry.
  - Reserved slots: `fsk4`, `psk`, `ofdm`, `fhss`.
- **L2 (`src/rm27_sdr/l2_airframe/ [M0]`, `configs/air_profiles/ [M0]`)**: Bidirectional `AirFrameCodec` (preamble, Access Code, bit order, whitening, interleaving, FEC externalized) + 64-bit Access Code fast correlator. **TX, RX, and Simulator MUST share the exact same `configs/air_profiles/*.yaml [M0]` and codec.**
- **L3 (`src/rm27_sdr/l3_protocol/ [M0]`, `configs/protocol_schemas/ [M0]`)**:
  - Frame: `0xA5` + `data_length(LE u16)` + `seq(u8)` + `CRC8(G(x)=x^8+x^5+x^4+1, init=0xFF)` + `cmd_id(LE u16)` + `data` + `CRC16(init=0xFFFF, poly 0x8408 reflected, LE)`.
  - Dual-version table-driven schemas: `configs/protocol_schemas/rm26_v1_3_1.yaml [M0]` and `configs/protocol_schemas/rm27_v1_0_0.yaml [M0]`.
  - Key RM26 → RM27 changes (verified from official PDFs):
    - `0x020E`: `1B → 8B` (adds `radar_info_2` + fortify center `x/y` + radius mm). **NEVER hardcode `len == 1` validation for `0x020E`.**
    - `0x0301` robot interaction frame sub-command `data_cmd_id = 0x0121`: sub-payload expands **`8B → 13B`** (outer `0x0301` `data_length` including the 6-byte interaction header expands **`14B → 19B`**); adds `armor_fortify_cmd` + center `x/y` mm; **`password_cmd == 2` enforces a 10-second verification cooldown**.
    - `0x0A04`: `8B → 12B`.
    - `0x0A05`: `36B → 47B` (adds major states + enemy fortify center/radius).
    - Lineup slots: `1/3/4/7` active, `2/5` reserved.
    - Unknown `cmd_id` or length mismatch: never crash; passthrough as `raw_hex`.
- **L4 (`src/rm27_sdr/l4_tactical/ [M0]`)**: Tactical FSM + ZeroMQ bus (`ipc:///run/rm27_sdr/*.sock` on Linux, `tcp://127.0.0.1:<port>` on Windows).
  - **ZERO ROS 2 imports** (`rclpy`, `rclcpp`) anywhere inside `src/rm27_sdr/ [M0]`.
  - Context subscribers **MUST set `zmq.CONFLATE=1` BEFORE `connect()`**.
- **Referee Serial Ownership & Responsibility Red Line (`L4` & `ros2_bridge/zmq_sdr_bridge/ [M2]`)**:
  - The referee system UART serial port is **exclusively owned by the main radar repository**.
  - `rm27_sdr` and `zmq_sdr_bridge` **ONLY publish decoded facts** (`cracked_key`, `decoded_intel`, `health`). They are **STRICTLY FORBIDDEN** from opening the referee serial port or directly assembling/transmitting referee autonomous decision command frames over serial.
  - Ultra-thin ROS 2 Humble bridge (`ros2_bridge/zmq_sdr_bridge/ [M2]`): `Reliable + Transient Local` QoS, `ROS_LOCALHOST_ONLY=1`, `rmw_cyclonedds_cpp`, bridging `/judge/radar_context`, `/sdr/decoded_intel`, `/sdr/cracked_key`, `/sdr/health`.

## 6. RF Simulation & Empirical Fitting (`rf_sim/`)
- **Modeling toolchain `[M3]`**:
  - **`openEMS` / `CSXCAD` (`rf_sim/em_openems/ [M3]`)**: Full-wave FDTD near-field modeling of the official black metal TX box (`426 × 509 × 190 mm`) + `2 × 4` vertical SMA antennas (`93 mm` spacing) + `178 / 217 mm` near-field RX Yagi or dual probes to extract realistic $S_{21}$, $S_{11}$, and mutual coupling matrices.
  - **GNU Radio channel impairment chain (`rf_sim/channel/ [M3]`)**: Path/near-field loss, multipath fading, CFO & LO phase noise (reciprocal mixing), I/Q gain/phase imbalance, adjacent-channel interference, AD9361 noise figure, and ADC saturation/clipping nonlinearity.
- **Empirical fitting acceptance red line (`rf_sim/fitting/ [M3]`)**:
  Synthetic IQ and real RM26 captures from `$RM27_ASSETS_ROOT/Datasets/` must be fed into the **exact same RX chain** and quantitatively aligned across **6 metrics**:
  1. In-band PSD RMSE
  2. SIR deviation
  3. SNR
  4. CFO / symbol timing drift
  5. Demodulated packet error rate (PER)
  6. Jam key / intel frame decode rate

## 7. Ubuntu 22.04 Deployment Consistency
- Maintain `docker/Dockerfile.sdr-ubuntu22 [M0]` (`ubuntu:22.04` + GNU Radio 3.10 + `libiio` + `pyzmq`) and `docker/Dockerfile.ros2-humble-bridge [M0]` (`osrf/ros:humble-desktop` + `rmw_cyclonedds_cpp`).

## 8. Open-Source License Red Lines & Approved References
- **GPL-3.0 (Clean-room algorithm & architecture ideas ONLY — NEVER copy source code)**:
  - `PinyRadioV2`
  - `RMUC2026_RF`
  - `karel/gr-adapt`
  - `cevans01/gr-adaptive`
  - `DSheirer/sdrtrunk`
  - `robotastic/trunk-recorder`
- **Permissive (MIT/BSD/Apache) references**:
  - `T-DT RM_sdr`
  - `analogdevicesinc/pyadi-iio`
  - `analogdevicesinc/hdl`
  - `TCR-RM2026-Radar`
  - `CombatRadarSdr2026`
- **Conceptual reference (verify license before any reuse)**:
  - `fromconcepttocircuit/adalm-pluto-beamforming-2tx` (AD9361 2R2T shared-LO phase calibration & MVDR nulling)
- **`FutureSDR`**: Monitor only; **do NOT place in the competition main chain**.
- **Zynq-7010 PL offload (`fpga_zynq/ [M5 conditional]`)**: Deferred until M4 HIL measurements demonstrate CPU bottleneck or clear Phase C digital ANC benefit.

## 9. Milestone Gates (M0 → M5)
| Gate | Scope | Key Exit Criteria |
| --- | --- | --- |
| **M0** | Memory & scaffold (`AGENTS.md`, `configs/ [M0]`, `src/rm27_sdr/ [M0]`, `docker/ [M0]`, `tests/ [M0]`) | `pytest` green; 0 hardcoded Windows drive-letter paths; 0 `rclpy`/`rclcpp`/serial refs in `src/rm27_sdr/` |
| **M1** | RM26 capture baseline profiling (`rf_sim/profiling/ [M1]`, `docs/baseline_report_rm26.md [M1]`) | PSD/SIR/SNR/CFO/SPS/burst/decode baseline across red/blue L1–L3 & full matches; `Datasets/` untouched |
| **M2** | GNU Radio offline demod + 5-layer decoupling + ZMQ/ROS2 loopback (`gnuradio/ [M2]`, `tx_nanosdr/ [M2]`, `ros2_bridge/zmq_sdr_bridge/ [M2]`) | Real captures decode keys & `0x0A01..0x0A05`; YAML-only freq/AC swap drill; `Transient Local` recovery |
| **M3** | Lossy near-field simulation & empirical fitting (`rf_sim/em_openems/ [M3]`, `rf_sim/channel/ [M3]`, `rf_sim/fitting/ [M3]`) | `openEMS` $S_{21}$ + 6-metric error table & overlay plots; synthetic waveform decoded by M2 RX chain |
| **M4** | Hardware-in-the-loop (HIL) & thermal soak | NanoSDR TX + LDSDR GbE/5025 fan RX; Phase A vs Phase B JSR sweep; `--role` switching; ≥60 min 0-drop soak |
| **M5** | Ubuntu 22.04 competition container & FPGA gate (`fpga_zynq/ [M5 conditional]`) | Hardware-passthrough container regression; PL offload opened only if M4 proves CPU/ANC need |
