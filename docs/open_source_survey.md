# RM27-SDR 施工前开源生态与工具链调研清单

记录 RoboMaster 2027 赛季无线电预研阶段已核查的代表性开源项目、许可协议风险、FPGA 框架与射频仿真软件，避免闭门造车。

---

## 一、SDR 运行时框架选型

| 运行时 | 语言 / 许可 | 核心特点 | 本赛季定位结论 |
| --- | --- | --- | --- |
| **GNU Radio 3.10+ (`gr-iio`)** | C++ / Python（GPLv3） | 生态最成熟，原生支持 `libiio`（千兆网 `ip:192.168.3.10`），自带 VOLK SIMD 加速、GRC 可视化与大量通信算法块 | **✅ 27 赛季比赛主链路**（搭配自研 C++ OOT 模块） |
| **FutureSDR** (`FutureSDR/FutureSDR`) | **Rust**（**Apache 2.0**，宽松商业友好许可） | 异步高性能 SDR 运行时；支持**自定义缓冲（custom buffers）与调度器**，可零拷贝对接异构加速器——官方已提供 **GPU（WGPU）** 及 **Xilinx Zynq 用户态 AXI DMA FPGA 加速器**示例；可移植性好（桌面/嵌入式/WASM） | **🟡 保持关注、小规模验证（不进比赛主链路）**：GNU Radio 的 OOT 模块和 GRC 流图无法直接复用，且组内目前无 Rust 工程积累 |

---

## 二、RoboMaster 2026 雷达无线电代表性开源仓库

> 本地已归档镜像位于 `$RM27_ASSETS_ROOT/Docs/External_Refs/`（标注 `本地` 者）。

| 项目 / 战队 | 架构与核心亮点 | 风险与借鉴策略 |
| --- | --- | --- |
| **东北大学 T-DT `RM_sdr`** (`T-DT-Algorithm-2026/RM_sdr`) | 单 SDR 宽带一次采样 + GNU Radio 多信道并行 DDC/滤波/GFSK 解调 + **64-bit Access Code 前缀和加速互相关** + ZeroMQ 解耦 ROS2 | **最契合 27 赛季主方向**，优先借鉴宽带多信道并行与前缀和相关加速 |
| **华南师大 PIONEER `PinyRadioV2` (`gr-roboframeV2`)** *（本地）* | 双波并行 GNU Radio OOT + 动态 RF Plan + LO/DC 避让 + PyQt GUI + 上下位机职责边界清晰 | **⚠️ GPL 强传染许可**：严禁直接复制源码进非 GPL 工程；采用 **Clean-room（洁净室）** 方式仅借鉴架构思路并独立实现 |
| **北师港浸大 BNBU `RMUC2026_RF`** *（本地）* | 软硬件结合：GNU Radio 自适应干扰对消（`anc.grc`）+ 开源 KiCad **前置带通滤波器 + LNA PCB**（`Hardware/BPF_LNA`） | 直击 50 dB 强邻道阻塞痛点，硬件前端设计极具参考价值 |
| **厦门大学嘉庚学院 `TCR-RM2026-Radar`** | 单块 AD9361 分阶段状态机（`一级 → 二级 → 信息波`）、软判决、公开 IQ 样例与回归测试体系 | 短板为单通道分时切换导致信息波/干扰波无法并行；建议吸收其**状态机作为兜底回退 + 借鉴其回归测试规范** |
| **港科大（广州）PnX `RoboMaster-2026-Radar-Wireless`** | ANTSDR E200 / Pluto 实战，含 `.c64` 离线回归测试与终端看板 | 参考其离线回归测试与赛场状态看板设计 |
| **复旦星云 EGA / 西工大 WMJ (`zplszz/WMJRadar`)** | EGA 实现双 SDR 接收板热备自动接管；WMJ 的 ROS2 `wave_solver` 接口简洁 | 可借鉴双板冗余容灾思路 |
| **南理工江阴 Combat `CombatRadarSdr2026`** *（本地）* | 单板轻量实战参考 | 适合对照强干扰压制下的实测现象 |

---

## 三、Zynq-7010 (`XC7Z010 + AD9361`) FPGA SDR 开源脚手架

> 注意：`XC7Z010` 总计仅 **`17,600 LUT / 80 DSP48E1 / 60 BRAM`**。27 赛季 LDSDR 仅作接收端，建议 **RX-only 裁剪 TX 通路**（释放 ~25–30% 资源并砍掉 ~0.5–1 W 发热），只把 DDC/抽取滤波和 1 级双通道复数加权对消器 $y = x_1 - w \cdot x_2$（仅 4 DSP48E1）下放至 PL。

- **`analogdevicesinc/hdl` + `plutosdr-fw` / `MicroPhase/antsdr-fw-patch`**：标准 `axi_ad9361` + `axi_dmac` + `libiio` 参考框架，可在 RX DMA 前挂载自定义 AXI-Stream DSP IP 并继续由 GNU Radio `gr-iio` 驱动。
- **`Maia SDR` (`maia-sdr/maia-sdr`)**：**原生面向 XC7Z010（Pluto）开发**的开源 FPGA SDR 标杆，采用 Amaranth HDL（Python 写逻辑），非常适合作为 Zynq-7010 流水线与资源控制的架构参考。

---

## 四、射频仿真软件分层选型

1. **第 1 层：近场全波电磁仿真（433 MHz 关键层！`178 mm ≈ 0.26λ` 属深度电抗近场）**
   - 开源首选：**`openEMS`**（FDTD 全波求解，Python/Octave 驱动，建模“官方黑金属箱 + 亚克力窗 + 2×4 垂直 SMA + 接收天线”提取真实 $S$ 参数矩阵）
   - 轻量辅佐：**`4NEC2` / `MMANA-GAL`**（MoM，快速评估八木/双偶极子结构）
   - 商业/高校备选：**`CST Studio Suite`** / **`Ansys HFSS`**
2. **第 2 层：射频前端非线性 + 复基带抗干扰链路闭环**
   - **`GNU Radio`** + **`scikit-rf`**（S 参数级联、压缩点、ADC 削顶、AGC、ANC/LMS 误包率闭环）+ **`Qucs-S` / `ngspice`**（前置带通滤波器电路）
3. **第 3 层：大尺度赛场多径传播（面向 2.4 / 5.8 GHz 高频扩展）**
   - **`NVIDIA Sionna RT`**（Apache 2.0，GPU 加速可微光线追踪）+ **`gr-RT_Channel_Emulator`**
