# AGP（自动刹车和起降面板）工具集

主程序：`agp_panel_simulator.py`（只读镜像实体 HID + 窗口点击下发指示灯/数码管；`--demo` 不访问硬件）。

```powershell
python -B .\agp_panel_simulator.py
python -B .\agp_panel_simulator.py --demo
```

配套脚本：`agp_input_monitor.py`（只读采集）、`agp_decode_log.py`（离线解码）、`agp_output_controller.py`（受限输出）、`agp_led_selftest.py` / `agp_display_selftest.py` / `agp_utc_date_selftest.py` / `agp_et_display_selftest.py`（自测，默认仅预览）、`probe_winctrl_hid.py`（只读探测）。

协议与验证记录见 [`../docs/调试文档_AGP.md`](../docs/调试文档_AGP.md)，操作说明见 [`../docs/使用说明.md`](../docs/使用说明.md)。
