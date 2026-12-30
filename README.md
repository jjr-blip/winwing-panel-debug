# WINWING（翼胜）32 系列面板 HID 调试工具 — AGP & RMP

面向 Windows 的**纯 Python 标准库**面板调试上位机，用于连接实体 WINWING 32 系列面板，在电脑窗口实时镜像按键/旋钮/手柄状态，并可下发指示灯与数码管报文。无第三方依赖、无需安装厂商驱动或 SimAppPro。

当前包含两块面板：

| 面板 | 型号 | USB HID | 工具 |
|---|---|---|---|
| 自动刹车和起降面板（AGP） | WINWING AGP | `VID 0x4098 / PID 0xBB80` | [`agp/agp_panel_simulator.py`](agp/agp_panel_simulator.py) |
| 无线电管理面板（RMP） | WINCTRL 32 RMP 1.0 | `VID 0x4098 / PID 0xBB85`（BOOT 模式 `0xBB82`） | [`rmp/rmp_panel_simulator.py`](rmp/rmp_panel_simulator.py) |

> 本项目为个人学习/调试用途的**非官方**实现，与 WINWING（翼胜）官方无关。协议来自公开第三方逆向资料与本机实测（详见 [docs/调试文档_AGP.md](docs/调试文档_AGP.md)、[docs/调试文档_RMP.md](docs/调试文档_RMP.md)）。

---

## 快速开始

环境要求：Windows 10/11，Python 3.10+（需带 `tkinter`）。本项目只用 `ctypes` + `tkinter`，**无需 pip install**。

```powershell
# AGP 面板（不接设备可加 --demo 演示）
cd agp
python -B .\agp_panel_simulator.py

# RMP 面板（启动后自动连接）
cd rmp
python -B .\rmp_panel_simulator.py
```

若默认 `python` 缺少 `tkinter`（报 `ModuleNotFoundError: No module named 'tkinter'`），改用带 tk 的解释器，例如 `py -3.11 -B .\rmp_panel_simulator.py`。

详细操作见 **[docs/使用说明.md](docs/使用说明.md)**。

---

## 界面预览

### AGP（演示模式 `--demo`，未连接硬件）

![AGP 面板模拟与调试界面](docs/images/agp_ui.png)

顶部为起落架 / CHR / UTC 日期 / ET 四张状态卡与控制按钮；中间按实体面板布局绘制，绿色为实体或模拟生效状态、蓝色为电脑点击模拟；下方为输入事件日志。

### RMP（连接实体面板）

![RMP Console 界面](docs/images/rmp_ui.png)

左侧为面板本体（ACTIVE / STBY 六位显示窗、TRANSFER 键与 SEL 灯、14 个按键及箭头灯、双环旋钮、ON/OFF 开关）；右侧为指示灯控制、显示亮度、数码管显示、21 Button 位图、安全查询与原始输入帧六张卡片。

---

## 功能概览

### AGP（自动刹车和起降面板）
- **只读输入镜像**：实时读取 64 字节输入报告，显示 BRK FAN、AUTO BRK LO/MED/MAX、ANTISKID、起落架手柄 UP/DOWN 以及 CHR/RST/DATE 旋钮、UTC/ET 档位的位图变化；窗口绿色=实体状态，蓝色=电脑点击模拟状态。
- **指示灯输出**：16 个指示灯通道（0x03–0x12，含起落架 UNLK/绿灯、AUTO BRK LO/MED/MAX 灯、BRK FAN、TERRAIN 等），点击面板示意图或按钮下发 `0x02/0x49` 帧；可一键「熄灭测试灯 / 清屏」。
- **数码管输出**：CHR 四位、UTC/日期六位、ET 四位，共 14 位，使用 `0xF0` 数据帧 + 提交帧（seq 1–255 循环）。
- **软件时钟演示**：CHR 计时/暂停/复位，RST ±60 s，DATE 切换时间/日期视图并调整 UTC 偏移，ET RUN/STP/RST；首次操作时钟控件后才按每秒一次刷新数码管。
- **配套工具**：只读输入监视器（JSONL 采集）、离线解码、LED 自测、数码管自测、UTC/日期自测、HID 接口探测。

### RMP（无线电管理面板）
- **面板镜像**：21 个 Button 实时高亮、双编码器 `D0`/`D1` 计数与逐格增量、ON/OFF 钮子开关稳定档位（自动过滤约 90 ms 全 0 过渡态）、原始 24 字节帧日志与帧率。
- **指示灯 / 背光**：14 个指示灯（`0x03–0x10`：SEL、VHF1–3、LOAD、HF1–2、AM、NAV、VOR、ILS、GLS、MLS、ADF）逐盏/全亮全灭，3 路亮度（0–255），可选「按键→指示灯保持联动」。
- **数码管显示**：ACTIVE / STBY 两个六位窗口，`0xF0` 分块流（重置 → 写 40 字节帧缓冲 → 提交），支持 TRANSFER、清空、编码器→数码管联动（内环 ±25 kHz / 外环 ±1 MHz，作用于 STBY）。
- **安全查询**：心跳 / 硬件 / 固件 / 序列号 / 工作模式五类只读命令；不提供 `0x40–0x44` 保留（含重启）命令的扫描。

---

## 我们做了什么

完整过程与清单见 **[docs/工作记录_我们做了什么.md](docs/工作记录_我们做了什么.md)**，摘要如下：

1. **AGP 协议实测与工具链**（2026-12-29）：通过只读 HID 采集逐项标定 25 个输入位中的 9 个实体控件（BRK FAN、AUTO BRK LO/MED/MAX、ANTISKID、起落架 UP/DOWN），实测确认 LED `0x02/0x49` 帧与 14 位数码管 `0xF0` 帧格式，完成输入监视、离线解码、LED/数码管/UTC 日期自测脚本与双向 GUI 模拟器，现场目视确认 LO ON 灯、起落架 DOWN 三个绿灯、UTC 六位与 ET 四位显示。
2. **RMP 协议整理与上位机移植**（2026-12-30）：原压缩包内是 Tauri v2（Rust + HTML/JS）工程，无法直接以 Python 运行；按其 `lib.rs` 与协议规格逐项移植为单文件 Python/tkinter 版 `rmp_panel_simulator.py`，实现输入镜像、LED/亮度、数码管、查询与全部联动逻辑；实测中发现并修复 Windows HID 写帧长度问题（14 字节 `0x02` 帧须补零至 64 字节输出报告长度，否则 `WriteFile` 截断报 `64/14`），修复后连接、数码管写入与 LED 控制均正常。
3. **整理为可发布仓库**：两个工具合并到同一目录，删除运行日志、采集样本、缓存、IDE 配置、无关 C 头文件、被替代的 Tauri 源码与厂商 PDF 等非必要内容，补充 README、使用说明、两份调试文档、工作记录与参考资料说明。

---

## 目录结构

```
winwing-panel-debug/
├── README.md                     # 本文件
├── LICENSE                       # MIT
├── docs/
│   ├── 使用说明.md               # 两个工具的启动、界面与操作说明
│   ├── 调试文档_AGP.md           # AGP 输入/输出协议实测记录与工具说明
│   ├── 调试文档_RMP.md           # RMP 协议规格、实现说明与修复记录
│   ├── 工作记录_我们做了什么.md  # 工作过程、验证证据、待办
│   ├── 参考资料.md               # 厂商手册与协议来源（手册不随仓库分发）
│   ├── images/                   # 界面截图（agp_ui.png / rmp_ui.png）
│   └── reference/                # AGP 已实测输入/输出映射（JSON）
├── agp/                          # AGP 面板工具集
│   ├── agp_panel_simulator.py    # 主程序：双向 GUI 模拟与调试
│   ├── agp_input_monitor.py      # 只读输入采集 → JSONL
│   ├── agp_decode_log.py         # 离线解码 JSONL 按键事件
│   ├── agp_output_controller.py  # 受限输出控制器（LED / 数码管）
│   ├── agp_led_selftest.py       # LO 灯自测（默认仅预览）
│   ├── agp_display_selftest.py   # 数码管自测
│   ├── agp_utc_date_selftest.py  # UTC/日期六位自测
│   ├── agp_et_display_selftest.py# ET 四位自测
│   └── probe_winctrl_hid.py      # HID 接口/描述符只读探测
└── rmp/                          # RMP 面板工具
    ├── rmp_panel_simulator.py    # 主程序：HID 镜像与输出控制
    └── WINCTRL_32_RMP_1_HID_协议规格.md  # 实测逆向协议规格
```

---

## 安全与边界

- **USB 不能移动机械件**：窗口点击只会点亮指示灯或刷新数码管，不会让实体开关、旋钮或起落架手柄运动；AGP 启动与关闭时不主动发送任何输出。
- **RMP 启动行为**：连接成功后会用当前频率文本（默认 `118.000 / 121.500`）初始化一次数码管，与原 Tauri 上位机一致。
- **不盲扫保留命令**：RMP `0x02` 通道的 `0x40–0x44` 含重启类保留命令，误写会导致设备进入 BOOT 模式；本工具不提供区间扫描，查询仅限五类只读命令。
- **写帧长度**：两块面板输出报告均为 64 字节，短帧必须补零到 64 字节再 `WriteFile`。
- **未验证项**：AGP 的 TERR ON ND 与 CHR/RST 实物旋钮、部分 LED/背光，RMP 的编码器计数→频率换算等仍未完全确认，见各调试文档「待验证」。

---

## 协议与资料

- AGP 第三方逆向设计文档：<https://github.com/klemensurban/nocscienceat.WinWingAgp/blob/main/docs/AGP-Design-Document.md>
- RMP 协议参考：`landre-cerp/WwDevicesDotnet`（`Winctrl/Rmp32`，BSD-3-Clause）与 `klemensurban/nocscienceat.WinWingAgp`
- 微软 HID 报文发送说明：<https://learn.microsoft.com/windows-hardware/drivers/hid/sending-hid-reports>
- 厂商用户手册（RMP、AGP、SIMAPP Pro）见 [docs/参考资料.md](docs/参考资料.md)，**版权归厂商所有，不随本仓库分发**。

## License

代码以 [MIT](LICENSE) 许可发布。第三方协议资料与厂商手册的版权归各自作者所有。
