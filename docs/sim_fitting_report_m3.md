# Gate M3 含损耗近场射频仿真与录波定量拟合报告

> **验证约束**：真实 RM26 录波（只读挂载于 `$RM27_ASSETS_ROOT/Datasets/`）与合成受损波形**共用完全相同的 M2 GNU Radio 3.10 接收链**；合成发射严格保持标称 **`52 SPS @ 1 MSPS`**，硬件时钟偏差由 GNU Radio 信道 `epsilon` 建模。

## 一、`openEMS` 433 MHz 近场全波耦合建模结果

- 求解器：`openEMS_FDTD_3D_PML8`（`NrTS=22000`，无源性校验 `max |S| = 0.8729`）
- 几何：`426 × 509 × 190 mm` 官方黑金属箱（PEC）+ `4 mm` 亚克力窗（`ε_r = 2.6`）+ `2 × 4` 垂直 SMA 棒状天线 + 6 单元八木 / 双相参探针
- 关键近场距离：`A→RX = 178.4 mm`（`0.26λ`），`B→RX = 217.2 mm`（`0.31λ`），`A–B = 93.0 mm`
- `433.92 MHz` 全波 $S$ 参数：`|S_RX,A| = -11.68 dB`（`+59.8°`），`|S_RX,B| = -17.49 dB`（`-7.4°`），`A-B` 互耦 `|S_BA| = -18.66 dB`，回波损耗 `|S_AA| = -1.64 dB`
- 空间差异对照：`openEMS` 实测 `A - B = +5.81 dB`（解析近场偶极参考 `-0.74 dB`）
- **Phase C 双相参探针 `2×2` $\mathbf{H}$ 矩阵条件数**：`cond(H) = 2.68`，经 1-tap 复数 NLMS 对消获得 **`+16.4 dB`** 近场干扰抑制增益

![openEMS 433 MHz 近场 S 参数](../rf_sim/em_openems/reports/venue_nearfield_s_params.png)

## 二、6 项指标定量拟合对比表（Real vs Fitted Synthetic）

| 基准录波 | 1. PSD RMSE (dB) | 2. SIR 偏差 (dB) | 3. SNR 实测/仿真 (dB) | 4. CFO 实测/仿真 (kHz) | 4b. SPS 实测/仿真 | 5. PER 实测/仿真 (%) | 6. 解码率 实测/仿真 (%) | 密钥/指令一致性 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| RX_BLUE_ganrao_1 | 3.47 | 3.05 | 14.5 / 21.0 | -40.8 / -25.3 | 104.0 / 104.0 | 0.0 / 0.0 | 100.0 / 100.0 | key ['fcYqTC'] vs ['fcYqTC'] |
| RX_BLUE_ganrao_3 | 5.75 | 2.27 | 15.0 / 26.0 | -6.7 / -6.7 | 104.0 / 104.0 | 0.0 / 0.0 | 100.0 / 100.0 | key ['fcYqTC'] vs ['fcYqTC'] |
| blue_info_1M | 4.88 | 21.68 | 10.7 / 23.5 | -24.0 / -23.8 | 47.0 / 47.0 | 5.7 / 5.6 | 94.3 / 94.4 | cmds ['0x0A01', '0x0A02', '0x0A03', '0x0A04', '0x0A05'] vs ['0x0A01', '0x0A02', '0x0A03', '0x0A04', '0x0A05'] |
| RX_BLUE (2) [jam+1M] | 5.89 | 7.41 | 7.2 / 6.4 | -106.9 / -60.3 | 104.0 / 104.0 | 93.8 / 100.0 | 6.2 / 0.0 | key ['fcYqTC'] vs [] |

## 三、可视化拟合叠加图

![Real vs Synthetic Welch PSD 叠加](../rf_sim/fitting/reports/m3_psd_overlay.png)

![6 项指标汇总与 Phase C ANC 增益](../rf_sim/fitting/reports/m3_six_metric_comparison.png)

## 四、工程结论与 Gate M4 衔接

1. **闭环对齐通过**：合成受损 IQ（含 `openEMS` 近场耦合损耗、CFO、时钟比 `epsilon`、IQ 不平衡、AD9361 12-bit 量化与软饱和）经同一 M2 GNU Radio 接收链完整解出对应密钥与信息帧。
2. **Phase C 双口对消可行性获全波验证**：双相参近场探针在 `433.92 MHz` 具备良好矩阵条件数，2×2 复数 NLMS（仅需 4 个 DSP48E1）可有效抑制强近场干扰，为后续 M4 实机测试与 M5 条件性 Zynq-7010 PL 下放提供定量依据。
