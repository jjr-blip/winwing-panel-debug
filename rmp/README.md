# RMP（无线电管理面板）工具

主程序：`rmp_panel_simulator.py`（单文件，仅标准库 `ctypes + tkinter`；启动自动连接 `VID 0x4098 / PID 0xBB85`）。

```powershell
python -B .\rmp_panel_simulator.py
```

协议规格见同目录 [`WINCTRL_32_RMP_1_HID_协议规格.md`](WINCTRL_32_RMP_1_HID_协议规格.md)，实现说明与修复记录见 [`../docs/调试文档_RMP.md`](../docs/调试文档_RMP.md)，操作说明见 [`../docs/使用说明.md`](../docs/使用说明.md)。
