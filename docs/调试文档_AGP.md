# 调试文档 — WINWING AGP（自动刹车和起降面板）

日期：2026-12-29（2026-12-30 整理）
设备：`WINWING AGP`，USB HID `VID_4098 / PID_BB80`，USB 设备版本字段 `bcdDevice = 0x0105`（不等同于已确认的固件版本）。
Windows 识别为 `HID-compliant game controller`；输入、输出报告长度均为 **64 字节**；输入 Report ID 为 `0x01`。

> 协议来源：公开第三方逆向文档 [nocscienceat.WinWingAgp AGP-Design-Document](https://github.com/klemensurban/nocscienceat.WinWingAgp/blob/main/docs/AGP-Design-Document.md) 与本机实测。本文中「已实测」指在本机面板上操作/输出并目视或日志确认；其余为资料参考。

---

## 1. 输入报告（Report ID `0x01`，64 字节）

位编号规则：`buttonId N` 对应小端报告字节 `1..12` 中的第 `N` 位（`bit = N % 8`，`byte = 1 + N // 8`）；字节 0 为 Report ID。窗口与解码工具按 96 位读取。

### 1.1 已实测控件

静置基线（BRK FAN 弹起、ANTISKID 在 OFF 档）偏移 1 的起始值为 `0x42`；切换这些保持式控件会改变该值。

| 控件 | 偏移 | 按住/动作时相对静置状态 | 松开后 | 证据 |
|---|---:|---|---|---|
| AUTO BRK LO | 1 | `0x42 → 0x46`，掩码 `0x04` | 回到 `0x42` | `agp_lo_hold_capture.txt` 与后续静置读取 |
| AUTO BRK MED | 1 | `0x42 → 0x4A`，掩码 `0x08` | 回到 `0x42` | `agp_med_hold_capture.txt` 与后续静置读取 |
| AUTO BRK MAX | 1 | `0x42 → 0x52`，掩码 `0x10` | 回到 `0x42` | `agp_max_full_20261229.jsonl` |
| BRK FAN 按下 / 弹起 | 1 | 按下时 `0x41`（ID 0），弹起后 `0x42`（ID 1） | 状态保持到下一次按键 | `agp_fan_antiskid_retry_20261229.jsonl`、`agp_brk_fan_released_20261229.jsonl` |
| ANTISKID 两档 | 1 | `0x41 → 0x21`（OFF 掩码 `0x40` 换为 ON 掩码 `0x20`） | 切回恢复 `0x41` | `agp_fan_antiskid_retry_20261229.jsonl` |
| 起落架手柄 UP | 3 | `0x09 → 0x89`，掩码 `0x80`（ID 23） | 回到 `0x09` | `agp_gear_retry_20261229.jsonl` 与回到 DOWN 后采集 |
| 起落架手柄 DOWN | 4 | DOWN 时 `0x01`（ID 24），移到 UP 时 `0x00` | 回到 `0x01` | `agp_gear_retry_20261229.jsonl`、`agp_gear_return_down_20261229.jsonl` |

对应的机器可读映射见 [`reference/agp_verified_input_map.json`](reference/agp_verified_input_map.json)。

### 1.2 资料参考的完整按钮表（25 个）

`0 BRK_FAN_ON`、`1 BRK_FAN_OFF`、`2 AUTO_BRK_LO`、`3 AUTO_BRK_MED`、`4 AUTO_BRK_MAX`、`5 ANTISKID_ON`、`6 ANTISKID_OFF`、`7 RST_LEFT`、`8 RST_PRESS`、`9 RST_RIGHT`、`10 CHR_LEFT`、`11 CHR_PRESS`、`12 CHR_RIGHT`、`13 DATE_LEFT`、`14 DATE_PRESS`、`15 DATE_RIGHT`、`16 UTC_GPS`、`17 UTC_INT`、`18 UTC_SET`、`19 ET_RUN`、`20 ET_STP`、`21 ET_RST`、`22 TERR_ON_ND`、`23 GEAR_UP`、`24 GEAR_DOWN`。

其中 ID 0–6、23、24 已在本机核对（见 1.1）；ID 7–22 为资料映射，未逐项实测，GUI 与解码器对其标注「资料参考」。另在实体 DATE 左/右转时于 GUI 运行日志中读到 HID 脉冲，现场确认 DATE 右转使窗口与中间数码管同步变化。

### 1.3 背景数据

静置时偏移 17–20 存在周期变化，属于采集中的背景数据；输入监视器默认不以此类偏移触发记录，但每条记录保留完整 64 字节。

---

## 2. 输出报告

两块面板输出均为 64 字节固定长度，写入必须补零到 64 字节（Windows `WriteFile` 要求缓冲区等于输出报告长度）。

### 2.1 指示灯 / 亮度（Report ID `0x02`，命令 `0x49`）

```
02 80 BB 00 00 03 49 <led_id> <value> 00 00 00 00 00  （补零至 64 字节）
```

- 子部件地址 `0x0000BB80`（小端 `80 BB 00 00`）。
- `led_id` `0x03–0x12` 为指示灯，`value = 0x01` 亮 / `0x00` 灭；`led_id 0x00–0x02` 为亮度通道（`value` 0–255）。
- 特例：`LDG_GEAR_LEVER_RED`（ID 18）点亮值为 `0xFF`。

| ID | 名称 | ID | 名称 |
|---|---|---|---|
| 3 | LDG_GEAR_UNLK_LEFT | 11 | AUTOBRK_DECEL_LO |
| 4 | LDG_GEAR_UNLK_CENTER | 12 | AUTOBRK_DECEL_MED |
| 5 | LDG_GEAR_UNLK_RIGHT | 13 | AUTOBRK_DECEL_HI |
| 6 | BRAKE_FAN_HOT | 14 | AUTOBRK_LO_ON |
| 7 | LDG_GEAR_GREEN_LEFT | 15 | AUTOBRK_MED_ON |
| 8 | LDG_GEAR_GREEN_CENTER | 16 | AUTOBRK_HI_ON |
| 9 | LDG_GEAR_GREEN_RIGHT | 17 | TERRAIN_ON |
| 10 | BRAKE_FAN_ON | 18 | LDG_GEAR_LEVER_RED |

已实测/目视确认：ID 14（LO ON 灯）点亮 1 秒后熄灭，HID 输入仍正常；起落架 DOWN 时 L/N/R 三个绿灯（ID 7/8/9）。其余灯位与背光待逐项目视确认。机器可读记录见 [`reference/agp_verified_output_map.json`](reference/agp_verified_output_map.json)。

### 2.2 数码管显示（Report ID `0xF0`，数据帧 + 提交帧）

- **数据帧**（64 字节，`F0 00 <seq> 35 ...`）：`seq` 为 1–255 循环序号，`0x24`（36）字节数据区按 8 行 × 14 位矩阵存放 14 个数码管的 a–g 段与小数点/冒号。
- **提交帧**（64 字节，`F0 00 <seq> 11 ...`）：与数据帧使用同一 `seq`，把帧缓冲刷到显示。

位布局：行偏移 `ROW_OFFSETS = (25, 29, 33, 37, 41, 45, 49, 53)` 依次为 A、B、C、D、E、F、G、dot/colon 八个段平面，每个平面 14 位（位 0–13），位号 `position` 落在 `ROW_OFFSETS[segment] + position // 8` 的 `1 << (position % 8)`。

14 位分组（左→右）：

| 位置 | 0–3 | 4–9 | 10–13 |
|---|---|---|---|
| 功能 | CHR 四位（冒号允许在第 1 位后） | UTC / 日期六位（冒号允许在第 1、3 位后） | ET 四位（冒号允许在第 1 位后） |

冒号使用第 8 段平面（`ROW_OFFSETS[7]`）。段码（数字 0–9）与七段编码在 `agp_output_controller.py` 的 `DIGIT_SEGMENTS` 与 `agp_utc_date_selftest.py` 中定义。

已目视确认：中间 UTC/日期六位、下方 ET 四位可由独立脚本正确显示；点击 GUI CHR 后顶部 CHR 四位出现并计时。

---

## 3. 工具与验证

| 文件 | 作用 |
|---|---|
| `agp_panel_simulator.py` | 双向 GUI：只读输入镜像 + 点击模拟与受限输出；`--demo` 不访问硬件 |
| `agp_input_monitor.py` | 只读输入监视器，变化写入 JSONL；`--seconds`、`--log`、`--ignore-offsets` |
| `agp_decode_log.py` | 离线解码 JSONL 的按键事件（标注已实测/资料参考） |
| `agp_output_controller.py` | 受限输出控制器：`set_led` / `set_display` / `clear_display`，进程级锁防并发交错；直接运行只预览报文 |
| `agp_led_selftest.py` | LO 灯自测：默认预览，`--execute` 才发送亮 1 秒与熄灭报文 |
| `agp_display_selftest.py` / `agp_utc_date_selftest.py` / `agp_et_display_selftest.py` | 数码管各区域自测（默认预览） |
| `probe_winctrl_hid.py` | 枚举接口、读取描述符与单次输入，不写设备 |

GUI 运行日志 `agp_gui_runtime.log` 记录连接、输入变化、输出请求与写入结果（仅表示 USB 写入完成）。

---

## 4. 已验证 / 待验证

**已验证（输入）**：BRK FAN 按下/弹起、AUTO BRK LO/MED/MAX、ANTISKID 两档、起落架 UP/DOWN；实体 DATE 左/右转 HID 脉冲。
**已验证（输出）**：AUTO BRK LO ON 灯；起落架 DOWN 三个绿灯；UTC/日期六位与 ET 四位；GUI CHR 顶部数字区。
**待验证**：TERR ON ND 与 CHR、RST 等时钟控件的实物输入逐项采样；其余 LED、背光；全部 GUI/实体时钟控件组合的连续刷新与数码管目视确认。

---

## 5. 与 A320.IOS 的关系

当前 A320.IOS 项目未实现 USB HID 输入层，`Services/HmiSim/**/*.cs` 被项目文件排除编译。`sim_tp.h` 中的起落架 `ldg_up/down` 是 IOS 发往综合台架的命令，`ldg_up/down_limit` 是台架反馈，不能直接当作 AGP 手柄输入。本仓库工具是独立调试程序，未接入 A320.IOS 或 UDP 台架；接入前应先完成 AGP 控件逐项采样，再明确业务映射。
