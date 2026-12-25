# LDSDR (XC7Z010 + AD9361) + `5025` 风扇 3D 打印散热顶板

基于 [板框层.dxf](file:///E:/SDR27/Hardware/LDSDR_rev3.1/9.板框层文件/板框层.dxf) 精确尺寸（`100.00 × 61.80 mm`、`R = 4.064 mm` 圆角、四角 M3 孔距 `92.38 × 54.18 mm`）与实物照片，使用 **build123d（OpenCASCADE 8.0 BREP 内核）** 参数化生成。

> **关键设计细节：兼容淘宝详情图孔距误差**  
> 商家尺寸图纸标注孔距 **`40.0 ± 0.3 mm`**（孔径 `Ø4.4 ± 0.2 mm`），但同一页面文字表写为 **`4.1 cm (41.0 mm)`**。本顶板采用 4 条 **45° 对角长圆孔（宽 `4.4 mm`，孔距覆盖 `39.6–41.4 mm`）**，两种规格均可无应力直锁。

---

## 一、输出文件清单

| 文件 | 用途 |
| --- | --- |
| [output/LDSDR_5025_TopPlate.3mf](output/LDSDR_5025_TopPlate.3mf) | **直接切片推荐**（mm 单位，Bambu Studio / OrcaSlicer / PrusaSlicer 直开） |
| [output/LDSDR_5025_TopPlate.stl](output/LDSDR_5025_TopPlate.stl) | 精细水密三角网格 STL |
| [output/LDSDR_5025_TopPlate.step](output/LDSDR_5025_TopPlate.step) | AP214 STEP 实体（可直接用 **SolidWorks 2025** 或 **FreeCAD** 打开再编辑） |
| [output/LDSDR_5025_Assembly_Ref.step](output/LDSDR_5025_Assembly_Ref.step) | 完整堆叠参考装配体（含 PCB、RJ45、Zynq/AD9361 散热片、4×SMA、`20 mm` 铜柱、顶板、`5025` 风扇） |
| [output/plate_2d_blueprint.png](output/plate_2d_blueprint.png) | 2D 工程蓝图（含板载热源虚线叠加与关键尺寸标注） |
| [output/assembly_3d_preview.png](output/assembly_3d_preview.png) | 4 视图 3D 渲染与 X-Z 侧视堆叠校验图 |
| [generate_ldsdr_5025_plate.py](generate_ldsdr_5025_plate.py) | `build123d` 参数化建模脚本（OpenCASCADE 8.0） |
| [verify_and_render.py](verify_and_render.py) | STL 水密/体积核验与出图脚本 |

---

## 二、推荐 FDM 打印参数

- **耗材**：**PETG** 首选（长期温升抗蠕变远优于 PLA）；赛场高温密闭护罩环境推荐 **ABS / ASA**
- **摆放**：**底面朝下平贴热床**（完全平整，**无需任何支撑**）
- **层高**：`0.20 mm`
- **壁厚**：`4` 圈墙（`0.4 mm` 喷嘴下约 `1.6 mm` 实壁，保证 45° 长圆孔周围强度）
- **填充**：`30%` Gyroid（螺旋体）
- **耗材用量**：约 `10–16 g`

---

## 三、装配五金 BOM 与堆叠高度

| 物料 | 规格 | 数量 | 说明 |
| --- | --- | ---: | --- |
| 散热风扇 | `5025`（`50×50×25 mm`，3000–4500 RPM 中速双滚珠 5V/12V） | 1 | **顶板上方安装，向下吹风**；勿买 7000+ RPM 暴力扇 |
| M3 六角铜柱 | **M3 × `20 mm`**（推荐，净空足）；或复用原装亚克力壳 `~15 mm` 尼龙柱 | 4 | `20 mm` 铜柱下总高 **`50.1 mm`**（RJ45 上方余 `6.5 mm`）；`15 mm` 柱下总高 **`~45.1 mm`** |
| M3 螺丝 | M3 × `8 mm` 圆头内六角 | 4 | 固定顶板到四角铜柱 |
| 风扇紧固件 | **M4 × `35 mm`** 盘头螺丝 + M4 防松螺母（也可用 M3 + 大垫片） | 4 套 | 建议**从下往上穿**，螺母在风扇顶面，避免螺杆尖端探向 PCB |
| 硅胶减振垫片 | M4 / `Ø50` 风扇角落减振垫 | 4–8 | 抑制 `5025` 机械振动传入 40 MHz 晶振引起相噪 |
| 散热片 | Zynq `20×20×6 mm` + AD9361 `14×14×6 mm` 铝/紫铜散热片 | 各 1 | 配合导热背胶或导热垫 |
| 尼龙扎带 | `2.0 mm` 宽小型扎带 | 1–2 | 穿左下角 `2.5×5.5 mm` 扎带孔，引出风扇供电线**远离右侧 4× SMA 射频馈线** |
| 防护网（可选） | `50 mm` 金属铁丝手指防护网 | 1 | 装在风扇顶部进风面 |

### 电气安全提示
- **风扇独立供电**：严禁从 LDSDR 40-pin `+5V` 或电脑 USB 取电，从雷达站独立电源总线双绞线供电。
- **板卡连接方式**：改走 **千兆网口（`192.168.3.10`）+ 单口 Type-C 独立 5V≥3A 供电**，严禁双 Type-C 一端接独立电源另一端接电脑（原理图 VBUS 直连无防倒灌）。

---

## 四、修改参数并重新生成

```powershell
& "E:\Tools\cad_venv\Scripts\python.exe" "E:\SDR27\RM27-SDR\hw_cooling\generate_ldsdr_5025_plate.py"
python "E:\SDR27\RM27-SDR\hw_cooling\verify_and_render.py"
```
