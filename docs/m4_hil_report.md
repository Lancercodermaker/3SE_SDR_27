# Gate M4a Hardware-in-the-Loop (HIL) Verification Report

> Bench run date: 2026-12-30  
> Raw dataset JSON: [m4_hil_results.json](../hil/reports/m4_hil_results.json)  
> 4-panel dashboard: [m4_hil_dashboard.png](../hil/reports/m4_hil_dashboard.png)  
> Verification script: [run_m4_hil_suite.py](../hil/run_m4_hil_suite.py)

## 1. Test Bench & Hardware Topology
- **Receiver (RX-only, `tx_enabled=False`)**: **LDSDR rev3.1** (`XC7Z010 + AD9361 2R2T`, `v0.38`) at `ip:192.168.3.10` over Cat6 GbE (`enp8s0`, `192.168.3.100/24`, `0.25 ms` RTT). Powered via single Type-C PC USB-PD (formal independent 5V≥3A PSU pending for M4b 60-min soak). Active 5025 fan mounted on top plate.
- **Bare Symmetric RX Front-End (433M BPF+LNA removed per A/B evaluation)**:
  - `RX1` (channel index `0`): reference whip antenna.
  - `RX2` (channel index `1`): directional Yagi antenna.
- **Lab Transmitters (USB RNDIS isolated to IPv6 link-local, zero IPv4 conflicts)**:
  - **NanoSDR #1 (`Info TX`)**: `ip:fe80::205:f7ff:fe30:6b35%enx00e0224d7d04` (Hub `1-4.1`), Blue Info `433.92 MHz / 540 kHz`.
  - **NanoSDR #2 (`Jammer TX`)**: `ip:fe80::205:f7ff:feae:7fc9%enx00e02205ed78` (Hub `1-4.2`), Blue Jam L1 `434.92 MHz / 940 kHz`, L2 `434.62 MHz / 860 kHz`, L3 `434.32 MHz / 250 kHz`.
- **Controlled RF Safety**: All TX strictly within `400–500 MHz`, `ARM_TOKEN` enforced, gain capped at `<= -10.0 dB`. Final IIO readback verified both NanoSDRs muted (`-89.75 dB`, `TX_LO powerdown=1`) and LDSDR `TX_LO powerdown=1`.

## 2. Prior 433M BPF+LNA A/B Characterization Summary
Before starting M4 with bare symmetric antennas, a 15-point (`405–475 MHz`) calibrated A/B sweep compared bare Yagi vs `Yagi → BPF → LNA(5V) → RX2`:
- In-band net gain at `433.92 MHz`: **`+22.8 dB`** (`ΔS = +19.1 dB`, `ΔN = +15.2 dB`), lifting weak Info (`TX1=-55 dB`) from `0/11` (`SNR +3.7 dB`) to **`11/11` (`SNR +7.8 dB`, `ΔSNR = +4.1 dB`)**.
- Out-of-band rejection: `460 / 475 MHz` suppressed **`50.2 / 55.2 dB`** below the `430 MHz` peak; however, passband is `~20 MHz` wide (`423–446 MHz`), giving only `0.4 dB` difference between `433.92` and `434.92 MHz`.
- Passband ripple dip of **`~7.4 dB`** (`430 MHz: +29.8 dB` → `434.92 MHz: +22.4 dB` → `438 MHz: +25.6 dB`) belongs to the BPF+LNA module itself.
- **Decision**: Removed the active `+22 dB` LNA for M4 and Phase C ANC to avoid near-field saturation (at `TX=-30 dB`, `RX2` RMS already reached `-14.8 dBFS`) and asymmetric group-delay dispersion between `RX1` and `RX2`.

## 3. Core Code Fixes Landed for Real Hardware
1. [iio_ldsdr.py](../src/rm27_sdr/l0_source/iio_ldsdr.py): `_resolve_iq_channels()` supports LDSDR `v0.38` naming (`voltage0/1`, `voltage2/3`); forces `TX_LO powerdown="1"` when `tx_enabled=False`; added thread-safe `read_ldsdr_temperatures(uri)` (opens a separate read-only IIO context).
2. [tx_app.py](../tx_nanosdr/tx_app.py): Migrated `PlutoIioTxBackend` from `pyadi-iio` to native `python3-libiio`, added non-blocking `start_cyclic()`, writable `bytearray` raw DMA writes, and safe mute/powerdown on `stop()`.
3. [ddc_flowgraph.py](../gnuradio/ddc_flowgraph.py): Added `DdcBranchSpec.transition_hz`; handled GR 3.10 `fmcomms2_source_fc32` lacking `.set_bandwidth()` via `_configure_iio_phy()` fallback (also sets `TX_LO powerdown="1"`).
4. [receiver_app.py](../gnuradio/receiver_app.py): Added `lo_offset_hz` alignment in `build_branches_for_profile()`, configurable `anc.primary_channel/reference_channel`, and complete `run_receiver_live_ldsdr()` with ZeroMQ slow-joiner settle.

## 4. Gate M4a Quantitative Results (`run_m4_hil_suite.py`)

### M4-1: Live GNU Radio 3.10 `fmcomms2_source_fc32` + ZeroMQ IPC Loopback — **PASS**
- Real 400 kHz hardware LO offset (`center_freq=434.42 MHz`, `f_LO=434.02 MHz`, `4.0 MSPS`, `RX1=15 dB / RX2=35 dB`).
- `ZmqContextSubscriber` **`CONFLATE=1`**: rapid `seq 1..5` delivered only `seq=5` (`extra=None`).
- Live decode: `keys=['M4ZMQ1']`, `cmds={'0x0A06': 13, '0x0A01': 4, '0x0A02': 4, '0x0A03': 3}`, `clip_pct=0.00%`.
- `0x0121` **10-second verification cooldown**: **`cooldown_suppressed = 12`** (13 repeated key frames → 1 published to `/sdr/cracked_key`).
- ZeroMQ IPC delivered: `decoded_intel = 11`, `cracked_key = 1`, `health = 1`.

### M4-2: Phase A (`single_wideband`) vs Phase B (`dual_rx_split`) Live JSR Sweep — **PASS**
Fixed weak Info TX (`TX1 = -52.0 dB @ 433.92 MHz`), sweeping Jammer `TX2` (`434.92 MHz`):

| `TX2` Gain | Measured OTA JSR | Phase A (`RX1=30 dB`) | Phase B (`RX1=12 / RX2=40 dB`) |
| :---: | :---: | :--- | :--- |
| `-50.0 dB` | `-22.6 dB`\* | `clip=1.73%`, `I=0`, `J=0` | `clip=0.00%/0.00%`, **`I=8`, `J=13`** |
| `-40.0 dB` | `+14.1 dB` | `clip=0.00%`, `I=10`, `J=13` | `clip=0.00%/0.00%`, `I=11`, `J=12` |
| `-30.0 dB` | `+24.1 dB` | `clip=0.00%`, `I=10`, `J=12` | `clip=0.00%/0.00%`, `I=9`, `J=12` |
| `-20.0 dB` | `+34.2 dB` | `clip=0.00%`, `I=10`, `J=12` | `clip=0.00%/0.00%`, `I=9`, `J=13` |
| `-15.0 dB` | `+38.9 dB` | `clip=0.00%`, `I=10`, `J=13` | `clip=0.00%/0.00%`, `I=10`, `J=13` |
| **`-10.0 dB`** | `+34.5 dB` (clipped) | **`clip=51.08%`, `I=0`, `J=13`** | `RX1 clip=3.45% / RX2 clip=68.92%`, **`I=10*`, `J=13`** (diversity fallback rescued Info from `RX1`!) |

> \*External intermittent 433.9 MHz energy caused a brief `1.73%` burst in Phase A at `TX2=-50 dB` (compare first run at same gain: `JSR=+3.9 dB`, `clip=0.00%`, `A: I=0/J=0`, `B: I=10/J=13`).

### M4-3: Phase C Coherent 2×2 NLMS ANC & Shared-LO Coherence
- **Shared-LO phase coherence** (5 chunks each, LDSDR `RX1` & `RX2`):
  - `Δθ_info = -47.16° (std 0.43°)` (run 1: `std 0.05°`)
  - `Δθ_jam = -48.53° (std 0.50°)` (run 1: `std 0.27°`)
  - **Spatial separation**: **`|Δθ_info - Δθ_jam| = 1.37°`** (run 1: `1.86°`) — both TX antennas currently lie at nearly the same bearing relative to the RX pair.
- **Co-channel overlap stress test** (`Info -45 dB @ 433.92 MHz` + `Jam -25 dB @ 434.02 MHz`, inside Info band):
  - Raw `RX2`: `ac=0`, `crc_ok=0`.
  - **`1-tap ComplexNlmsAnc`**: **`+41.36 dB`** real-world OTA cancellation (run 1: `+40.73 dB`, `ac=18`, **`crc_ok=1 [0x0A03]`**; run 2: `+41.36 dB`, `ac=10`, `crc_ok=0`), CPU **`348.3 ms`** per `262,144` samples (`1 MSPS`).
  - **`5-tap ComplexNlmsAnc`**: **`+41.43 dB`** cancellation (run 1: `+40.85 dB`), CPU **`853.7 ms`** per `262,144` samples (`3.26×` slower than real-time in pure Python).
- **L3 5 kHz-adjacent test** (`Info -45 dB @ 433.92 MHz` + `Jam L3 -20 dB @ 434.32 MHz`):
  - All single-bearing branches (`raw_wb`, `tight_fir_85db`, `sharp_fir_262khz`, `analog_nb_700khz`, `anc_1tap`, `anc_5tap`) returned `crc_ok=0` in this desk geometry (`+25 dB` JSR with only `1.37°` angular separation and a `5 kHz` edge gap). `analog_nb_700khz` pulled `SNR` up to `+11.67 dB` (`cfo=-28.1 kHz` vs raw `+285.0 kHz`), confirming the jammer was pushed down into the transition edge.
- **Concrete `RX1` 2nd-Antenna Placement Recommendation**:
  - Because current `|Δθ_info - Δθ_jam| = 1.4°–1.9°`, cancelling the jammer simultaneously attenuates the Info wave by `~10–18 dB`.
  - To unlock full ANC gain (`+41 dB` jammer null with minimal Info loss): place the `RX1` whip antenna **`~λ/2` (`≈ 35 cm`, practical range `25–45 cm`) laterally offset** from the Yagi feedpoint (not right behind/co-axial with it), angled toward the jammer box, aiming for **`|Δθ_info - Δθ_jam| ≥ 45°–90°`** using `run_m4_hil_suite.py` coherence readout.

### M4-4: `--role` Switching & `narrowband_fsm` — **PASS**
- `--role both` (`dual_rx_split`): `branches=['jam_l1', 'info_rx1', 'info_rx0']`, `keys=['M4R1L1']`, `cmds={'0x0A06': 14, '0x0A01': 4, '0x0A02': 4, '0x0A03': 3}` — **PASS**.
- `--role info_only` (`single_wideband`): `branches=['info']`, `keys=[]`, `cmds={'0x0A02': 4, '0x0A03': 4, '0x0A01': 3}` — **PASS**.
- `--role jam_fsm` (`narrowband_fsm`, `max_jam_break_level=2`, `failover_to_info_after_l2=True`): cracked `L1=['M4R1L1']`, `L2=['M4R1L2']`, then on `L3` switched `target='info'` and decoded `0x0A01/0x0A02/0x0A03` — **PASS**.
- *Hardware note*: LDSDR AD9361 native `sampling_frequency_available` without loading a 4× FIR filter is `[2,083,333, 61,440,000] Hz`, so live `narrowband_fsm` ran at `4.0 MSPS` (decimated `4×` to `1 MSPS` in DDC).

### M4-5: 180 s Continuous 2R Streaming & Thermal Soak — **PASS**
- Throughput: **`3.999 MSPS`** sustained 2R over GbE (`10,986` chunks of `65,536` samples).
- Reliability: **`dropped_chunks = 0`**, **`read_errors = 0`**, **`max_clip_pct = 0.00%`**.
- Concurrent decode: **`72/72` Info** and **`72/72` Jammer** windows decoded (100.0%, mean latency **`253.1 ms`**, max `273.7 ms`).
- Host resources: mean CPU **`27.9%`**, RSS `253.3 MB` → `353.1 MB` (initial buffer warm-up at `t=10s`) → `357.8 MB` (`t=175s`, **`+4.7 MB` steady-state drift over 165 s**).
- **Active cooling effectiveness (5025 fan)**: From `t=0–130s` (fan off/idle), temps plateaued at `Zynq 59.2–60.7°C`, `AD9361 41.2–43.0°C`. When the 5025 fan engaged at `t≈130s`, temperatures plunged in 45 s to **`Zynq 37.9°C (-22.1°C)`** and **`AD9361 21.9°C (-20.2°C)`**!

## 5. Gate M5 Zynq-7010 PL Offload Engineering Decision
- **Wideband parallel DDC + L1/L2/L3 decode**: Pure-host GR 3.10 + Python uses **`27.9%` CPU** at `4.0 MSPS` with `0` drops and `253 ms` window latency — **NO urgent PL offload required for Phase A/B**.
- **Phase C 2×2 NLMS ANC**: Pure-Python `ComplexNlmsAnc.process()` requires **`348 ms` (1-tap)** and **`854 ms` (5-tap)** per `262 ms` of `1 MSPS` IQ (`1.3×` and `3.3×` slower than real-time). **Recommendation**: first vectorize/port the NLMS kernel to C++/GNU Radio block (expected `< 5 ms` on host CPU), and reserve **Zynq-7010 PL offload** (4 DSP48E1 slices + DDC) strictly as an optional Gate M5 enhancement if multi-tap ANC or lower latency is needed on the competition host.

## 6. Remaining Items for M4b & M5
- **M4b (60-minute thermal & stability soak)**: Pending formal independent `5V ≥ 3A` Type-C PSU for LDSDR rev3.1. Command:
  ```bash
  PYTHONPATH=src:. python3 hil/run_m4_hil_suite.py --soak-only --soak-minutes 60
  ```
- **M5 (Ubuntu 22.04 + ROS 2 Humble container hardware-passthrough regression)**: `docker` is not yet installed on this host. Install Docker Engine to run `docker/Dockerfile.sdr-ubuntu22` and `docker/Dockerfile.ros2-humble-bridge` against live hardware.
- **Physical ANC spacing drill**: Reposition `RX1` whip `~35 cm` offset from the Yagi to increase `|Δθ_info - Δθ_jam|` from `1.4°` toward `45°–90°`, then re-run M4-3 to confirm full `11/11` CRC recovery under co-channel and L3 5 kHz-adjacent jamming.
