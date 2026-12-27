# Gate M3 含损耗近场射频仿真与录波定量拟合报告（6 基准收敛版）

> **验证约束**：真实 RM26 录波（只读挂载于 `$RM27_ASSETS_ROOT/Datasets/`）与合成受损波形**共用完全相同的 M2 GNU Radio 3.10 接收链**；合成发射严格保持标称 **`52 SPS @ 1 MSPS`**，硬件时钟偏差由 GNU Radio 信道 `epsilon` 建模，并通过 `bw_tx = bw / epsilon` 预补偿频轴拉伸、DDC 分支闭环 CFO 对齐及 GFSK 成形/相噪/热噪联合拟合。

## 一、`openEMS` 433 MHz 近场全波耦合建模结果与 3D 几何

- 求解器：`openEMS_FDTD_3D_PML8`（`NrTS=22000`，无源性校验 `max |S| = 0.8729`）
- 几何：`426 × 509 × 190 mm` 官方黑金属箱（PEC）+ `4 mm` 亚克力窗（`ε_r = 2.6`）+ `2 × 4` 垂直 SMA 棒状天线 + 6 单元八木 / 双相参探针
- 关键近场距离：`A→RX = 178.4 mm`（`0.26λ`），`B→RX = 217.2 mm`（`0.31λ`），`A–B = 93.0 mm`
- `433.92 MHz` 全波 $S$ 参数：`|S_RX,A| = -11.68 dB`（`+59.8°`），`|S_RX,B| = -17.49 dB`（`-7.4°`），`A-B` 互耦 `|S_BA| = -18.66 dB`，回波损耗 `|S_AA| = -1.64 dB`
- **Phase C 双相参探针 `2×2` $\mathbf{H}$ 矩阵条件数**：`cond(H) = 2.68`，经 1-tap 复数 NLMS 对消获得 **`+16.4 dB`** 近场干扰抑制增益

![openEMS 3D FDTD 几何场景](../rf_sim/em_openems/reports/venue_nearfield_3d_scene.png)

![openEMS 433 MHz 近场 S 参数](../rf_sim/em_openems/reports/venue_nearfield_s_params.png)

## 二、6 项指标定量拟合对比表（Real vs Fitted Synthetic，6 组基准）

| 基准录波 | 1. PSD RMSE (dB) | 2. SIR 偏差 (dB) | 3. SNR 实测/仿真 (dB) | 4. CFO 实测/仿真 (kHz) | 4b. SPS 实测/仿真 | 5. PER 实测/仿真 (%) | 6. 解码率 实测/仿真 (%) | 密钥/指令一致性 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| RX_BLUE_ganrao_1 | 4.85 | 7.74 | 14.5 / 9.2 | -40.8 / -40.3 | 104.0 / 104.0 | 0.0 / 0.0 | 100.0 / 100.0 | key ['fcYqTC'] vs ['fcYqTC'] |
| RX_BLUE_ganrao_2 | 4.11 | 9.23 | 12.6 / 9.2 | -27.8 / -27.5 | 104.0 / 104.0 | 11.8 / 0.0 | 88.2 / 100.0 | key ['fcYqTC'] vs ['fcYqTC'] |
| RX_BLUE_ganrao_3 | 2.63 | 0.15 | 15.0 / 21.4 | -6.7 / -6.2 | 104.0 / 104.0 | 0.0 / 0.0 | 100.0 / 100.0 | key ['fcYqTC'] vs ['fcYqTC'] |
| disturb_red_l1 | 3.60 | 13.11 | 14.9 / 15.6 | -6.7 / -1.4 | 52.0 / 52.0 | 0.0 / 0.0 | 100.0 / 100.0 | key ['JzMyK0'] vs ['JzMyK0'] |
| blue_info_1M | 3.99 | 2.70 | 10.7 / 13.8 | -24.0 / -23.9 | 47.0 / 47.0 | 5.7 / 5.6 | 94.3 / 94.4 | cmds ['0x0A01', '0x0A02', '0x0A03', '0x0A04', '0x0A05'] vs ['0x0A01', '0x0A02', '0x0A03', '0x0A04', '0x0A05'] |
| RX_BLUE (2) [jam+1M] | 6.82 | 4.44 | 7.2 / 10.9 | -106.9 / -106.1 | 104.0 / 104.0 | 93.8 / 0.0 | 6.2 / 100.0 | key ['fcYqTC'] vs ['fcYqTC'] |

## 三、可视化拟合叠加图

![Real vs Synthetic Welch PSD 叠加](../rf_sim/fitting/reports/m3_psd_overlay.png)

![6 项指标汇总与 Phase C ANC 增益](../rf_sim/fitting/reports/m3_six_metric_comparison.png)

## 四、关键修正说明

1. **修复 `blue_info_1M` SIR 翻转**：预补偿发射频偏 `bw_tx = bw / epsilon`（仍严格保持 `52 SPS @ 1 MSPS`），消除 `channel_model(epsilon)` 频轴拉伸将双耳推出 `±270 kHz` 掩码的问题。
2. **修复 `RX_BLUE (2)` 奈奎斯特边缘 CFO 偏差与解码归零**：改为从 DDC 滤波后分支初始化并闭环修正 CFO，使复合捕获仿真链路重新解出 `fcYqTC`。
3. **扩展基准至 6 组并补齐静态 3D 渲染**：覆盖蓝方 L1/L2/L3、红方 L1 干扰、蓝方信息波与 2 MSPS 复合双源，并导出 `venue_nearfield_3d_scene.png`。
