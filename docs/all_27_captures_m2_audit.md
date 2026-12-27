# RM26 全部 27 份唯一 IQ 录波 M2 GNU Radio 3.10 全量离线审计报告

> **验证红线**：全程在 `/mnt/win_e` 只读挂载（`ro`）下通过 `np.memmap(..., mode="r")` 读取 `$RM27_ASSETS_ROOT/Datasets/`，零文件修改、零硬编码盘符。全部 **27 / 27** 份去重录波均经过**真实 M2 GNU Radio 3.10 `WidebandParallelDdcFlowgraph` 接收链**。

## 一、全量审计汇总

- 覆盖文件数：**`27 / 27`（100%）**
- 状态分布：`decoded=12`，`known_fault=7`，`weak_signal=6`，`context_negative=1`，`legacy_crc_mismatch=1`
- 跨全量数据集已解出全部密钥：**`JnpRs8, JzMyK0, PAxlH8, WAeWf2, fcYqTC, fgN1FR, gS0Y6v`**
- 跨全量数据集已解出全部协议指令：**`0x0A01, 0x0A02, 0x0A03, 0x0A04, 0x0A05, 0x0A06`**

## 二、27 份录波逐一审计总表

| # | 目录 | 文件名 | 体积 (MB) | 时长 (s) | 采样率 | 窗数 (解码/扫描) | SNR max (dB) | CFO 范围 (kHz) | SPS 中位 | 最大削顶 % | AC 命中 | CRC OK | 状态 | 密钥 / 指令 / 备注 |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- | --- |
| 1 | `official_and_samples` | `RX_BLUE_ganrao_1` | 114.2 | 7.5 | 2.0M | 1/1 | 14.4 | -41..-41 | 104.0 | 0.00 | 66 | 66 | `decoded` | key=fcYqTC |
| 2 | `official_and_samples` | `RX_BLUE_ganrao_2` | 115.2 | 7.6 | 2.0M | 1/1 | 13.4 | -32..-32 | 104.0 | 0.00 | 65 | 61 | `decoded` | key=fcYqTC |
| 3 | `official_and_samples` | `RX_BLUE_ganrao_3` | 139.6 | 9.2 | 2.0M | 1/1 | 15.0 | -7..-7 | 104.0 | 0.00 | 66 | 66 | `decoded` | key=fcYqTC |
| 4 | `official_and_samples` | `RX_BLUE (2)` | 117.8 | 7.7 | 2.0M | 1/1 | 7.2 | -107..-107 | 104.0 | 0.00 | 64 | 4 | `decoded` | key=fcYqTC |
| 5 | `official_and_samples/blue_info_1M` | `blue_info_1M.fc32` | 76.3 | 10.0 | 1.0M | 1/1 | 11.6 | -24..-24 | 47.0 | 0.00 | 181 | 87 | `decoded` | 0x0A01:18,0x0A02:20,0x0A03:18,0x0A04:17,0x0A05:14 |
| 6 | `official_and_samples` | `disturb_rx_red_level1_20260522_0848_6s.fc32` | 45.8 | 6.0 | 1.0M | 1/1 | 15.0 | -7..-7 | 52.0 | 0.00 | 177 | 176 | `decoded` | key=JzMyK0 |
| 7 | `official_and_samples` | `RX_BLUE` | 150.8 | 9.9 | 2.0M | 0/1 | 4.4 | -74..+6 | 103.8 | 0.00 | 9 | 0 | `context_negative` | manifest context_negative (no JamCode expected) |
| 8 | `official_and_samples` | `RX_RED_ganrao_1` | 129.8 | 8.5 | 2.0M | 0/1 | 2.6 | -22..-22 | 97.0 | 0.00 | 0 | 0 | `known_fault` | manifest fault (red L1, low SNR) |
| 9 | `official_and_samples` | `RX_RED_ganrao_2` | 121.6 | 8.0 | 2.0M | 0/1 | 2.4 | -18..-18 | 97.0 | 0.00 | 0 | 0 | `known_fault` | manifest fault (red L2, low SNR) |
| 10 | `official_and_samples` | `RX_RED_ganrao_3` | 130.0 | 8.5 | 2.0M | 0/1 | 2.6 | +7..+7 | 100.8 | 0.00 | 0 | 0 | `known_fault` | manifest fault (red L3, low SNR) |
| 11 | `official_and_samples` | `RX_RED` | 138.8 | 9.1 | 2.0M | 0/1 | 3.5 | +19..+60 | 99.0 | 0.00 | 0 | 0 | `known_fault` | manifest fault (red team sample) |
| 12 | `official_and_samples` | `RX_RED (2)` | 281.2 | 18.4 | 2.0M | 0/1 | 2.6 | +27..+61 | 101.9 | 0.00 | 0 | 0 | `known_fault` | manifest fault (legacy CRC16=0) |
| 13 | `official_and_samples` | `blue_1` | 144.8 | 9.5 | 2.0M | 0/1 | 14.8 | -1..+0 | 104.0 | 0.00 | 0 | 0 | `known_fault` | manifest fault (legacy self-sim, 0 RM26 AC hits) |
| 14 | `official_and_samples` | `njupt_blue_干扰波1_自己模拟的` | 82.5 | 5.4 | 2.0M | 0/1 | 2.3 | +0..+0 | 99.0 | 0.00 | 0 | 0 | `known_fault` | manifest fault (legacy self-sim, 0 RM26 AC hits) |
| 15 | `RADAR_RADIO/radio_logs` | `match_20260805_103042_249600.c64` | 9449.0 | 1238.5 | 1.0M | 9/16 | 13.4 | -44..+301 | 47.0 | 0.76 (1!) | 164 | 84 | `decoded` | key=fgN1FR; 0x0A01:4,0x0A02:5,0x0A03:2,0x0A04:5,0x0A05:1 |
| 16 | `RADAR_RADIO/radio_logs` | `match_20260806_090023_018798.c64` | 5747.0 | 753.3 | 1.0M | 9/16 | 12.3 | -49..+23 | 47.0 | 0.20 | 89 | 20 | `decoded` | 0x0A01:4,0x0A02:2,0x0A03:7,0x0A04:7 |
| 17 | `RADAR_RADIO/radio_logs` | `match_20260806_195406_807264.c64` | 8873.0 | 1163.0 | 1.0M | 11/16 | 11.2 | +1..+44 | 47.0 | 0.10 | 90 | 33 | `decoded` | 0x0A01:3,0x0A02:11,0x0A03:12,0x0A04:7 |
| 18 | `RADAR_RADIO/radio_logs` | `match_20260807_111711_869013.c64` | 4012.5 | 525.9 | 1.0M | 13/16 | 11.2 | -7..+18 | 47.0 | 0.77 (1!) | 1096 | 1020 | `decoded` | key=JnpRs8 |
| 19 | `RADAR_RADIO/radio_logs` | `match_20260807_112859_864927.c64` | 3201.5 | 419.6 | 1.0M | 14/16 | 11.2 | -9..+20 | 47.0 | 0.58 (1!) | 1126 | 1007 | `decoded` | key=gS0Y6v |
| 20 | `raw_data_1_本场己方为红方` | `raw_data.bin` | 9845.5 | 1290.5 | 1.0M | 10/16 | 12.3 | -21..+29 | 52.0 | 0.00 | 882 | 882 | `decoded` | key=PAxlH8,WAeWf2 |
| 21 | `field_captures_20260521/radar_20260521_173535` | `bo3_match_own_RED_vs_BLUE_20260521_173535.c64` | 5037.8 | 264.1 | 2.5M | 0/16 | 2.5 | -10..-5 | 121.9 | 0.00 | 0 | 0 | `weak_signal` | Full match 5.0 GB low-gain 22 dB (16-window scan) |
| 22 | `field_captures_20260521` | `scanner_selftest_blue_l1.c64` | 0.9 | 0.1 | 1.0M | 0/1 | 90.0 | +0..+0 | 52.0 | 25.42 (1!) | 10 | 0 | `legacy_crc_mismatch` | Legacy May-2026 selftest (modbus CRC16, rejected by official DJI CRC16) |
| 23 | `field_replay_20260521` | `bo3_BLUE_L1_peak_005376_1s.c64` | 19.1 | 1.0 | 2.5M | 0/1 | 2.5 | -16..-16 | 129.2 | 0.00 | 0 | 0 | `weak_signal` | 1s low-gain 22 dB slice |
| 24 | `field_replay_20260521` | `bo3_BLUE_L1_peak_112128_1s.c64` | 19.1 | 1.0 | 2.5M | 0/1 | 2.2 | -1..-1 | 129.2 | 0.00 | 0 | 0 | `weak_signal` | 1s low-gain 22 dB slice |
| 25 | `field_replay_20260521/radar_20260521_173535` | `radar173535_BLUE_L1_peak_048448_1s.c64` | 19.1 | 1.0 | 2.5M | 0/1 | 2.3 | -4..-4 | 117.8 | 0.00 | 0 | 0 | `weak_signal` | 1s low-gain 22 dB slice |
| 26 | `field_replay_20260521/radar_20260521_173535` | `radar173535_BLUE_L1_burst_013504_1s.c64` | 19.1 | 1.0 | 2.5M | 0/1 | 2.4 | -5..-5 | 120.0 | 0.00 | 0 | 0 | `weak_signal` | 1s low-gain 22 dB slice |
| 27 | `field_replay_20260521/radar_20260521_173535` | `radar173535_BLUE_L1_burst_030336_1s.c64` | 19.1 | 1.0 | 2.5M | 0/1 | 2.4 | -12..-12 | 129.2 | 0.00 | 0 | 0 | `weak_signal` | 1s low-gain 22 dB slice |

## 三、全量可视化总览

![RM26 全部 27 份录波 M2 GR3.10 审计总览](../rf_sim/profiling/reports/all_27_captures_overview.png)

## 四、7 份 GB 级整场录波时间轴扫描明细

### 15. `RADAR_RADIO/radio_logs/match_20260805_103042_249600.c64`（1238s，扫描 16 窗，解码成功 9 窗）
- `t=179.8s` [info]: SNR `11.4 dB`, CFO `-42.0 kHz`, SPS `47.0`, CRC OK `1`, keys=`[]`, cmds=`{'0x0A02': 1}`
- `t=257.4s` [info]: SNR `12.5 dB`, CFO `-41.5 kHz`, SPS `47.0`, CRC OK `2`, keys=`[]`, cmds=`{'0x0A05': 1, '0x0A01': 1}`
- `t=334.9s` [info]: SNR `11.6 dB`, CFO `-41.6 kHz`, SPS `47.0`, CRC OK `4`, keys=`[]`, cmds=`{'0x0A02': 1, '0x0A03': 1, '0x0A04': 2}`
- `t=412.5s` [info]: SNR `10.8 dB`, CFO `-42.7 kHz`, SPS `47.0`, CRC OK `3`, keys=`[]`, cmds=`{'0x0A02': 1, '0x0A03': 1, '0x0A04': 1}`
- `t=490.0s` [info]: SNR `10.0 dB`, CFO `-43.9 kHz`, SPS `47.0`, CRC OK `1`, keys=`[]`, cmds=`{'0x0A04': 1}`
- `t=800.2s` [jam]: SNR `9.2 dB`, CFO `-5.2 kHz`, SPS `47.0`, CRC OK `67`, keys=`['fgN1FR']`, cmds=`{'0x0A06': 67}`
- `t=877.8s` [info]: SNR `11.6 dB`, CFO `-43.6 kHz`, SPS `47.0`, CRC OK `2`, keys=`[]`, cmds=`{'0x0A01': 1, '0x0A02': 1}`
- `t=1032.9s` [info]: SNR `10.7 dB`, CFO `-42.8 kHz`, SPS `47.0`, CRC OK `3`, keys=`[]`, cmds=`{'0x0A01': 2, '0x0A02': 1}`

### 16. `RADAR_RADIO/radio_logs/match_20260806_090023_018798.c64`（753s，扫描 16 窗，解码成功 9 窗）
- `t=203.6s` [info]: SNR `10.9 dB`, CFO `-36.6 kHz`, SPS `47.0`, CRC OK `4`, keys=`[]`, cmds=`{'0x0A03': 2, '0x0A04': 2}`
- `t=250.8s` [info]: SNR `10.4 dB`, CFO `-38.3 kHz`, SPS `47.0`, CRC OK `1`, keys=`[]`, cmds=`{'0x0A01': 1}`
- `t=297.9s` [info]: SNR `11.7 dB`, CFO `-37.4 kHz`, SPS `47.0`, CRC OK `1`, keys=`[]`, cmds=`{'0x0A01': 1}`
- `t=345.0s` [info]: SNR `12.2 dB`, CFO `-38.3 kHz`, SPS `47.0`, CRC OK `1`, keys=`[]`, cmds=`{'0x0A01': 1}`
- `t=392.2s` [info]: SNR `12.3 dB`, CFO `-31.9 kHz`, SPS `47.0`, CRC OK `3`, keys=`[]`, cmds=`{'0x0A02': 1, '0x0A03': 1, '0x0A04': 1}`
- `t=439.3s` [info]: SNR `12.3 dB`, CFO `-34.2 kHz`, SPS `47.0`, CRC OK `3`, keys=`[]`, cmds=`{'0x0A03': 1, '0x0A04': 1, '0x0A02': 1}`
- `t=533.6s` [info]: SNR `10.5 dB`, CFO `-37.2 kHz`, SPS `47.1`, CRC OK `2`, keys=`[]`, cmds=`{'0x0A03': 1, '0x0A04': 1}`
- `t=580.8s` [info]: SNR `11.3 dB`, CFO `-37.7 kHz`, SPS `47.0`, CRC OK `1`, keys=`[]`, cmds=`{'0x0A01': 1}`

### 17. `RADAR_RADIO/radio_logs/match_20260806_195406_807264.c64`（1163s，扫描 16 窗，解码成功 11 窗）
- `t=168.9s` [info]: SNR `10.8 dB`, CFO `+41.8 kHz`, SPS `47.0`, CRC OK `3`, keys=`[]`, cmds=`{'0x0A04': 1, '0x0A02': 1, '0x0A03': 1}`
- `t=241.7s` [info]: SNR `10.6 dB`, CFO `+43.4 kHz`, SPS `47.0`, CRC OK `3`, keys=`[]`, cmds=`{'0x0A01': 2, '0x0A02': 1}`
- `t=314.5s` [info]: SNR `11.0 dB`, CFO `+44.1 kHz`, SPS `47.0`, CRC OK `2`, keys=`[]`, cmds=`{'0x0A02': 1, '0x0A03': 1}`
- `t=387.3s` [info]: SNR `10.3 dB`, CFO `+43.5 kHz`, SPS `47.0`, CRC OK `3`, keys=`[]`, cmds=`{'0x0A01': 1, '0x0A02': 1, '0x0A03': 1}`
- `t=460.2s` [info]: SNR `11.2 dB`, CFO `+43.5 kHz`, SPS `47.0`, CRC OK `5`, keys=`[]`, cmds=`{'0x0A02': 2, '0x0A03': 2, '0x0A04': 1}`
- `t=533.0s` [info]: SNR `10.7 dB`, CFO `+44.3 kHz`, SPS `47.0`, CRC OK `2`, keys=`[]`, cmds=`{'0x0A02': 1, '0x0A03': 1}`
- `t=824.2s` [info]: SNR `10.9 dB`, CFO `+42.9 kHz`, SPS `47.0`, CRC OK `4`, keys=`[]`, cmds=`{'0x0A03': 2, '0x0A04': 1, '0x0A02': 1}`
- `t=897.1s` [info]: SNR `10.8 dB`, CFO `+40.4 kHz`, SPS `47.0`, CRC OK `3`, keys=`[]`, cmds=`{'0x0A04': 1, '0x0A02': 1, '0x0A03': 1}`

### 18. `RADAR_RADIO/radio_logs/match_20260807_111711_869013.c64`（526s，扫描 16 窗，解码成功 13 窗）
- `t=76.3s` [jam]: SNR `8.8 dB`, CFO `-6.9 kHz`, SPS `47.0`, CRC OK `83`, keys=`['JnpRs8']`, cmds=`{'0x0A06': 83}`
- `t=109.2s` [jam]: SNR `7.8 dB`, CFO `-7.1 kHz`, SPS `47.0`, CRC OK `72`, keys=`['JnpRs8']`, cmds=`{'0x0A06': 72}`
- `t=142.1s` [jam]: SNR `11.2 dB`, CFO `-6.9 kHz`, SPS `47.0`, CRC OK `84`, keys=`['JnpRs8']`, cmds=`{'0x0A06': 84}`
- `t=175.0s` [jam]: SNR `8.9 dB`, CFO `-6.9 kHz`, SPS `47.0`, CRC OK `78`, keys=`['JnpRs8']`, cmds=`{'0x0A06': 78}`
- `t=207.9s` [jam]: SNR `8.9 dB`, CFO `-7.1 kHz`, SPS `47.0`, CRC OK `75`, keys=`['JnpRs8']`, cmds=`{'0x0A06': 75}`
- `t=240.8s` [jam]: SNR `9.0 dB`, CFO `-6.9 kHz`, SPS `47.0`, CRC OK `79`, keys=`['JnpRs8']`, cmds=`{'0x0A06': 79}`
- `t=273.7s` [jam]: SNR `8.8 dB`, CFO `-7.3 kHz`, SPS `47.0`, CRC OK `79`, keys=`['JnpRs8']`, cmds=`{'0x0A06': 79}`
- `t=306.6s` [jam]: SNR `8.8 dB`, CFO `-6.7 kHz`, SPS `47.0`, CRC OK `79`, keys=`['JnpRs8']`, cmds=`{'0x0A06': 79}`

### 19. `RADAR_RADIO/radio_logs/match_20260807_112859_864927.c64`（420s，扫描 16 窗，解码成功 14 窗）
- `t=60.8s` [jam]: SNR `10.7 dB`, CFO `-7.5 kHz`, SPS `47.0`, CRC OK `78`, keys=`['gS0Y6v']`, cmds=`{'0x0A06': 78}`
- `t=87.1s` [jam]: SNR `8.9 dB`, CFO `-7.4 kHz`, SPS `47.0`, CRC OK `74`, keys=`['gS0Y6v']`, cmds=`{'0x0A06': 74}`
- `t=113.3s` [jam]: SNR `8.3 dB`, CFO `-7.1 kHz`, SPS `47.0`, CRC OK `73`, keys=`['gS0Y6v']`, cmds=`{'0x0A06': 73}`
- `t=139.5s` [jam]: SNR `9.7 dB`, CFO `-7.4 kHz`, SPS `47.0`, CRC OK `75`, keys=`['gS0Y6v']`, cmds=`{'0x0A06': 75}`
- `t=165.8s` [jam]: SNR `8.8 dB`, CFO `-7.4 kHz`, SPS `47.0`, CRC OK `70`, keys=`['gS0Y6v']`, cmds=`{'0x0A06': 70}`
- `t=192.0s` [jam]: SNR `7.7 dB`, CFO `-7.6 kHz`, SPS `47.0`, CRC OK `66`, keys=`['gS0Y6v']`, cmds=`{'0x0A06': 66}`
- `t=218.2s` [jam]: SNR `9.5 dB`, CFO `-7.5 kHz`, SPS `47.0`, CRC OK `71`, keys=`['gS0Y6v']`, cmds=`{'0x0A06': 71}`
- `t=244.5s` [jam]: SNR `9.6 dB`, CFO `-7.3 kHz`, SPS `47.0`, CRC OK `76`, keys=`['gS0Y6v']`, cmds=`{'0x0A06': 76}`

### 20. `raw_data_1_本场己方为红方/raw_data.bin`（1290s，扫描 16 窗，解码成功 10 窗）
- `t=268.2s` [jam]: SNR `12.3 dB`, CFO `-20.3 kHz`, SPS `52.0`, CRC OK `88`, keys=`['PAxlH8']`, cmds=`{'0x0A06': 88}`
- `t=349.0s` [jam]: SNR `12.2 dB`, CFO `-20.8 kHz`, SPS `52.0`, CRC OK `89`, keys=`['PAxlH8']`, cmds=`{'0x0A06': 89}`
- `t=429.8s` [jam]: SNR `12.2 dB`, CFO `-20.7 kHz`, SPS `52.0`, CRC OK `88`, keys=`['PAxlH8']`, cmds=`{'0x0A06': 88}`
- `t=510.6s` [jam]: SNR `12.1 dB`, CFO `-20.8 kHz`, SPS `52.0`, CRC OK `88`, keys=`['PAxlH8']`, cmds=`{'0x0A06': 88}`
- `t=591.4s` [jam]: SNR `12.2 dB`, CFO `-20.9 kHz`, SPS `52.0`, CRC OK `88`, keys=`['PAxlH8']`, cmds=`{'0x0A06': 88}`
- `t=914.7s` [jam]: SNR `12.2 dB`, CFO `-19.0 kHz`, SPS `52.0`, CRC OK `89`, keys=`['WAeWf2']`, cmds=`{'0x0A06': 89}`
- `t=995.5s` [jam]: SNR `11.9 dB`, CFO `-20.0 kHz`, SPS `52.0`, CRC OK `88`, keys=`['WAeWf2']`, cmds=`{'0x0A06': 88}`
- `t=1076.3s` [jam]: SNR `11.9 dB`, CFO `-20.0 kHz`, SPS `52.0`, CRC OK `88`, keys=`['WAeWf2']`, cmds=`{'0x0A06': 88}`

### 21. `field_captures_20260521/radar_20260521_173535/bo3_match_own_RED_vs_BLUE_20260521_173535.c64`（264s，扫描 16 窗，解码成功 0 窗）
- 全时间轴扫描未检出有效官方 CRC 帧（与低增益 `22 dB` 或故障状态一致）。
