# RM26 实测录波基线画像报告（Gate M1）

> 由 `rf_sim/profiling/profile_datasets.py` 在只读挂载（`ro` + `np.memmap(..., mode="r")`）下对 `$RM27_ASSETS_ROOT/Datasets/` 自动生成。
> `Datasets/` 全程未做任何修改、移动或删除；报告与 JSON 指标均不含硬编码 Windows 盘符。

## 一、基线定量指标总表

| 标签 | 类别 | 采样率 (MSPS) | 标度 | 起始 (s) | 偏移 (kHz) | RMS (dBFS) | Clip % | 底噪 (dBFS/Hz) | BW 20dB (kHz) | SIR (dB) | CFO (kHz) | SPS | SNR (dB) | AC 命中 | CRC OK | 密钥 / 指令 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| RX_BLUE_ganrao_1 | blue_oracle | 2.00 | 1 | 0.0 | +0 | -17.3 | 0.00 | -88.3 | 1209.0 | 9.4 | -43.3 | 104.0 | 14.3 | 88 | 88 | key=fcYqTC |
| RX_BLUE_ganrao_2 | blue_oracle | 2.00 | 1 | 0.0 | +0 | -16.6 | 0.00 | -88.8 | 1370.6 | 10.2 | -34.2 | 104.0 | 13.6 | 87 | 83 | key=fcYqTC |
| RX_BLUE_ganrao_3 | blue_oracle | 2.00 | 1 | 0.0 | +0 | -17.3 | 0.00 | -89.0 | 1102.1 | 6.9 | -6.5 | 104.0 | 15.0 | 88 | 88 | key=fcYqTC |
| RX_RED_ganrao_1 | red_fault_ref | 2.00 | 1 | 0.0 | +0 | -27.5 | 0.00 | -91.9 | 1998.5 | -0.7 | -21.4 | 100.8 | 2.6 | 0 | 0 | - |
| RX_RED_ganrao_2 | red_fault_ref | 2.00 | 1 | 0.0 | +0 | -24.8 | 0.00 | -89.2 | 1851.1 | -2.1 | -22.5 | 101.0 | 2.4 | 0 | 0 | - |
| RX_RED_ganrao_3 | red_fault_ref | 2.00 | 1 | 0.0 | +0 | -23.9 | 0.00 | -89.0 | 1736.3 | -10.0 | +8.8 | 97.0 | 2.6 | 0 | 0 | - |
| RX_BLUE | context_neg | 2.00 | 1 | 0.0 | +0 | -21.2 | 0.00 | -88.8 | 1101.6 | -2.0 | -50.3 | 104.0 | 6.0 | 10 | 0 | - |
| RX_BLUE (2) [jam+1M] | composite_2m | 2.00 | 1 | 0.0 | +1000 | -18.1 | 0.00 | -88.8 | 1570.8 | 6.6 | -99.8 | 104.0 | 6.9 | 52 | 2 | key=fcYqTC |
| blue_info_1M | info_1m | 1.00 | 1 | 0.0 | +0 | -23.4 | 0.00 | -96.2 | 511.7 | 15.5 | -23.8 | 47.0 | 11.6 | 181 | 87 | 0x0A01:18,0x0A02:20,0x0A03:18,0x0A04:17,0x0A05:14 |
| disturb_red_l1 | disturb_1m | 1.00 | 1 | 0.0 | +0 | -12.0 | 0.00 | -81.4 | 913.6 | 36.7 | -6.7 | 52.0 | 15.0 | 177 | 176 | key=JzMyK0 |
| bo3_peak_005376 | field_2p5m | 2.50 | 2048 | 0.0 | +0 | -60.9 | 0.00 | -130.8 | 2499.4 | 1.0 | -16.6 | 118.8 | 2.6 | 0 | 0 | - |
| r173535_peak_048448 | field_2p5m | 2.50 | 2048 | 0.0 | +0 | -63.3 | 0.00 | -136.0 | 1775.5 | 7.4 | -4.4 | 129.4 | 2.3 | 0 | 0 | - |
| r173535_burst_013504 | field_2p5m | 2.50 | 2048 | 0.0 | +0 | -63.8 | 0.00 | -132.5 | 2499.4 | 0.7 | -5.3 | 120.0 | 2.3 | 0 | 0 | - |
| match_0805_info | full_match | 1.00 | 2048 | 185.8 | +0 | -11.5 | 0.02 | -110.6 | 999.8 | -7.9 | -48.9 | 47.0 | 11.2 | 9 | 3 | 0x0A01:1,0x0A02:1,0x0A03:1 |
| match_0806_info | full_match | 1.00 | 2048 | 523.4 | +0 | -11.1 | 0.00 | -104.9 | 715.8 | -5.1 | +42.7 | 47.0 | 10.1 | 13 | 4 | 0x0A02:2,0x0A03:2 |
| match_0807_jam | full_match | 1.00 | 2048 | 62.9 | +0 | -11.1 | 0.17 | -82.1 | 909.2 | 39.4 | -7.4 | 47.0 | 9.0 | 161 | 142 | key=gS0Y6v |
| raw_data_1_t387 | full_match | 1.00 | 1 | 387.1 | +0 | -3.4 | 0.00 | -98.0 | 265.1 | 33.9 | -20.7 | 52.0 | 7.7 | 112 | 112 | key=PAxlH8 |
| raw_data_1_t967 | full_match | 1.00 | 1 | 967.9 | +0 | -3.6 | 0.00 | -98.1 | 265.1 | 33.9 | -19.2 | 52.0 | 12.1 | 177 | 177 | key=WAeWf2 |

## 二、可视化总览

![RM26 典型录波 Welch PSD 对比](../rf_sim/profiling/reports/rm26_psd_comparison.png)

![RM26 基线指标汇总](../rf_sim/profiling/reports/rm26_baseline_summary.png)

## 三、核心实测结论

1. **Oracle 密钥比特流仲裁（`fcYqTc` vs `fcYqTC`）**：在 `RX_BLUE_ganrao_1/2/3` 上通过官方 CRC8/CRC16 实测解出 `fcYqTC`（十六进制 `666359715443`），确认真值为 **`fcYqTC`（末尾大写 `C`）**；`official_and_samples/manifest.json` 中的 `fcYqTc` 为历史笔误。
2. **跨数据集已解码全部密钥**：`JzMyK0, PAxlH8, WAeWf2, fcYqTC, gS0Y6v`（含 `disturb_red_l1`、`match_20260807`、`raw_data_1` 两阶段切换密钥 `PAxlH8` → `WAeWf2`）。
3. **真实信息波解码验证**：`blue_info_1M` 单窗口即完整解出全部 5 类信息帧（`0x0A01`–`0x0A05`）；整场 `match_20260805` 解出 `0x0A01/0x0A02/0x0A03`、`match_20260806` 解出 `0x0A02/0x0A03`（`t=174.5s` 另解出 `0x0A04`）。
4. **双源并发实证（`RX_BLUE (2)`）**：以信息波 `433.92 MHz` 为中心 `2.0 MSPS` 采样下，L1 干扰波位于 `+1.0 MHz`（`434.92 MHz`）；数字 DDC 频移 `+1 MHz` 后，`1.0 s` 窗口（`2_000_000` 采样）可直接解出 `fcYqTC`（受 `±1 MHz` 奈奎斯特边缘与信息波叠加影响，`SNR ≈ 6.6–6.9 dB`，需在 M2 用更宽采样率或独立滤波进一步提升）。
5. **ADC 幅度标度与 `0.5%` 削顶红线**：`official_and_samples/` 与 `raw_data_1` 为归一化浮点（`full_scale=1.0`），而 `RADAR_RADIO/radio_logs/` 与 `field_replay_20260521/` 为 AD9361 12-bit 原始计数（`full_scale=2048.0`）。在 `match_20260807` 中，`t=314.7s` 窗口 `clip=0.53%` 已超过 `AGENTS.md` `clip_alarm >= 0.5%` 阈值（短窗 `0.4s` 下误锁 `sps=50.5` 导致解包归零，拉长窗口/锁定 `sps=47.0` 后仍可恢复）。
6. **符号率漂移实证（`47–52 SPS @ 1 MSPS`）**：`RX_BLUE_ganrao_1/2/3`、`disturb_red_l1` 与 `raw_data_1` 实测为 `52 SPS @ 1 MSPS`（`104 SPS @ 2 MSPS`）；`blue_info_1M`、`match_20260805/0806/0807` 实测为 `47 SPS @ 1 MSPS`。印证 **TX/仿真器严格固定标称 `52 SPS`，接收端必须保持 `47–52 SPS` 搜索容忍**。
7. **已知不可解/对照样本说明**：`RX_RED_ganrao_1/2/3` 与 `RX_RED`/`RX_RED (2)` 在 `official_and_samples/manifest.json` 及历史说明文档中已标注为 `fault` 或 `CRC16=0`；`RX_BLUE` 为 `context_negative`（无 JamCode 预期）。`field_replay_20260521` 低增益（`22 dB`）`2.5 MSPS` 切片 RMS 仅 `-60.7 ~ -63.9 dBFS`，处于远场弱信号边界，适合 M3 低信噪比拟合对照。

## 四、ADC 削顶失效对照元数据

- 记录文件：`official_and_samples/bo3_match_own_RED_vs_BLUE_20260524_111243.json`（仅元数据保留，`.c64` 未归档）
- 配置：`sample_rate=1000000` Hz，`rf_bandwidth_hz=400000` Hz，`rx_gain=64` dB，`target=L3`，`team=BLUE`
- 实测电平：`last_peak=434.0138244628906`，`last_rms=123.43070220947266`，`adc_rms=0.020732340363873683`（高增益 `64 dB` 窄带 L3 下整场不可读）

## 五、Gate M3 6 项仿真拟合验收目标（金标准）

| 拟合指标 | 对照基准来源 | 建议验收容差 |
| --- | --- | --- |
| 1. 带内 PSD RMSE | `RX_BLUE_ganrao_1/2/3`、`blue_info_1M` Welch PSD | `<= 3.0 dB` |
| 2. SIR 偏差 | `RX_BLUE (2)` 复合捕获与 `disturb_red_l1` | `<= 2.0 dB` |
| 3. 符号 SNR | L1–L3 Oracle (`13.3–15.0 dB`) / 信息波 (`11.1 dB`) / 整场 (`8.0–10.9 dB`) | `<= 1.5 dB` |
| 4. CFO / 定时漂移 | 可解样本 `cfo` 实测 `-91.0 ~ +42.2 kHz`，`sps@1MSPS` 实测 `47.0–52.0` | CFO `<= 1 kHz`，SPS 锁定误差 `<= 0.25` |
| 5. 解调 PER | 干净 Oracle `0%–6.2%`；低增益/邻道压制退化曲线对齐 | `<= 5%`（同 SNR 点） |
| 6. 密钥 / 信息帧解码率 | `RX_BLUE_ganrao_1/3` 100%，`raw_data_1` 100%，`blue_info_1M` 覆盖 `0x0A01..0x0A05` | 合成波形经同一 M2 接收链 100% 解出密钥与 5 类信息帧 |
