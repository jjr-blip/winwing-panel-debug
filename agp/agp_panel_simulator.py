"""WINWING AGP standalone panel monitor and small clock simulator.

The app reads AGP HID input and shows button/lever states. It sends no HID
output on startup or shutdown. The only enabled hardware output button runs
the already verified, fixed AUTOBRK LO lamp on/off test when clicked.
"""

from __future__ import annotations

import argparse
import ctypes as C
from ctypes import wintypes as W
from datetime import datetime, timedelta, timezone
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import scrolledtext, ttk

from agp_decode_log import BUTTON_NAMES
from agp_input_monitor import (
    ERROR_IO_PENDING,
    FILE_FLAG_OVERLAPPED,
    FILE_SHARE_READ,
    FILE_SHARE_WRITE,
    GENERIC_READ,
    INVALID_HANDLE_VALUE,
    OPEN_EXISTING,
    OVERLAPPED,
    WAIT_OBJECT_0,
    WAIT_TIMEOUT,
    find_agp_interface,
    win32_functions,
)


VERIFIED_IDS = frozenset((0, 1, 2, 3, 4, 5, 6, 23, 24))
GROUPS = (
    ("面板与起落架", (0, 1, 2, 3, 4, 5, 6, 22, 23, 24)),
    ("CHR / 日期旋钮", tuple(range(7, 16))),
    ("UTC / ET 档位", tuple(range(16, 22))),
)
LABELS = {
    0: "BRK FAN 按下", 1: "BRK FAN 弹起",
    2: "AUTO BRK LO", 3: "AUTO BRK MED", 4: "AUTO BRK MAX",
    5: "ANTISKID ON", 6: "ANTISKID OFF",
    7: "RST 左转", 8: "RST 按下", 9: "RST 右转",
    10: "CHR 左转", 11: "CHR 按下", 12: "CHR 右转",
    13: "DATE 左转", 14: "DATE 按下", 15: "DATE 右转",
    16: "UTC GPS", 17: "UTC INT", 18: "UTC SET",
    19: "ET RUN", 20: "ET STP", 21: "ET RST",
    22: "TERR ON ND", 23: "LDG GEAR UP", 24: "LDG GEAR DOWN",
}
TEST_LED_NAMES = (
    "LDG_GEAR_UNLK_LEFT", "LDG_GEAR_UNLK_CENTER", "LDG_GEAR_UNLK_RIGHT",
    "LDG_GEAR_GREEN_LEFT", "LDG_GEAR_GREEN_CENTER", "LDG_GEAR_GREEN_RIGHT",
    "BRAKE_FAN_ON", "AUTOBRK_LO_ON", "AUTOBRK_MED_ON", "AUTOBRK_HI_ON",
    "TERRAIN_ON",
)


class AgpReader(threading.Thread):
    """Read AGP input on a worker thread; never write to the device."""

    def __init__(self, messages: queue.Queue, stopping: threading.Event):
        super().__init__(name="AGP HID input", daemon=True)
        self.messages = messages
        self.stopping = stopping

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                hid, setup, kernel = win32_functions()
                path, report_len = find_agp_interface(hid, setup, kernel)
                handle = kernel.CreateFileW(
                    path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                    None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None,
                )
                if handle == INVALID_HANDLE_VALUE:
                    raise OSError(C.get_last_error(), "无法打开 AGP HID 输入")
                event = kernel.CreateEventW(None, True, False, None)
                if not event:
                    kernel.CloseHandle(handle)
                    raise OSError(C.get_last_error(), "无法创建 HID 读取事件")
                self.messages.put(("status", True, f"已连接 WINWING AGP · 输入 {report_len} 字节"))
                try:
                    self._read_connected(kernel, handle, event, report_len)
                finally:
                    kernel.CloseHandle(event)
                    kernel.CloseHandle(handle)
            except Exception as exc:  # Show device errors and retry hotplug.
                self.messages.put(("status", False, f"未连接：{exc}"))
                self.stopping.wait(2.0)

    def _read_connected(self, kernel, handle, event, report_len: int) -> None:
        previous_bits: int | None = None
        while not self.stopping.is_set():
            if not kernel.ResetEvent(event):
                raise OSError(C.get_last_error(), "重置 HID 事件失败")
            ov = OVERLAPPED()
            ov.hEvent = event
            buffer = C.create_string_buffer(report_len)
            count = W.DWORD()
            ready = kernel.ReadFile(handle, buffer, report_len, C.byref(count), C.byref(ov))
            if not ready:
                error = C.get_last_error()
                if error != ERROR_IO_PENDING:
                    raise OSError(error, "读取 AGP HID 失败")
                wait = kernel.WaitForSingleObject(event, 250)
                while wait == WAIT_TIMEOUT and not self.stopping.is_set():
                    wait = kernel.WaitForSingleObject(event, 250)
                if self.stopping.is_set():
                    kernel.CancelIoEx(handle, C.byref(ov))
                    kernel.WaitForSingleObject(event, 0xFFFFFFFF)
                    return
                if wait != WAIT_OBJECT_0:
                    raise OSError(C.get_last_error(), "AGP HID 等待失败")
                if not kernel.GetOverlappedResult(
                    handle, C.byref(ov), C.byref(count), False
                ):
                    raise OSError(C.get_last_error(), "AGP HID 读取结束失败")
            payload = buffer.raw[: count.value]
            if len(payload) < 13 or payload[0] != 1:
                continue
            bits = int.from_bytes(payload[1:13], "little")
            if bits != previous_bits:
                self.messages.put(("input", bits, previous_bits))
                previous_bits = bits


class AgpOutputWorker(threading.Thread):
    """Serialize explicitly requested HID output away from Tk's UI thread."""

    def __init__(self, requests: queue.Queue, messages: queue.Queue,
                 stopping: threading.Event):
        super().__init__(name="AGP HID output", daemon=True)
        self.requests = requests
        self.messages = messages
        self.stopping = stopping

    def run(self) -> None:
        controller = None
        try:
            from agp_output_controller import AgpOutputController

            controller = AgpOutputController()
            while not self.stopping.is_set():
                try:
                    kind, payload = self.requests.get(timeout=0.25)
                except queue.Empty:
                    continue
                if kind == "stop":
                    break
                try:
                    if kind == "leds":
                        for name, on in payload.items():
                            controller.set_led(name, on)
                    elif kind == "display":
                        controller.set_display(**payload)
                    elif kind == "flash_lo":
                        try:
                            controller.set_led("AUTOBRK_LO_ON", True)
                            time.sleep(1.0)
                        finally:
                            controller.set_led("AUTOBRK_LO_ON", False)
                    elif kind == "clear":
                        for name in TEST_LED_NAMES:
                            controller.set_led(name, False)
                        controller.clear_display()
                    else:
                        raise ValueError(f"Unknown output request: {kind}")
                    self.messages.put(("output_ok", kind, payload))
                except Exception as exc:
                    self.messages.put(("output_error", kind, str(exc)))
        except Exception as exc:
            self.messages.put(("output_error", "init", str(exc)))
        finally:
            if controller is not None:
                try:
                    controller.close()
                except Exception as exc:
                    self.messages.put(("output_error", "close", str(exc)))


class AgpPanelApp:
    def __init__(self, root: tk.Tk, demo: bool):
        self.root = root
        self.demo = demo
        self.messages: queue.Queue = queue.Queue()
        self.output_requests: queue.Queue = queue.Queue()
        self.output_worker_started = False
        self.stopping = threading.Event()
        self.connected = False
        self.bits = 0
        self.sim_bits = 0
        self.sim_autobrake: int | None = None
        self.seen_first_report = False
        self.chrono_elapsed = 0.0
        self.chrono_started: float | None = None
        self.et_elapsed = 0.0
        self.et_started: float | None = None
        self.date_view = False
        self.utc_offset = timedelta(0)
        self.display_output_enabled = False
        self.display_pending = False
        self.display_dirty = False
        self.last_display_second: int | None = None
        self.display_confirmed_once = False
        self.confirmed_lamps: dict[str, bool] = {}
        self.terrain_selected = False
        self.runtime_log = Path(__file__).with_name("agp_gui_runtime.log")

        root.title("WINWING AGP 面板模拟与调试")
        root.geometry("1280x940")
        root.minsize(1100, 780)
        root.configure(bg="#eef2f6")
        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self._raise_temporarily)
        if demo:
            self.status_var.set("演示模式：未访问硬件；灯光按钮不可用")
            self._apply_bits((1 << 1) | (1 << 6) | (1 << 16) | (1 << 19) | (1 << 24), None)
            self._log("已进入演示模式。模拟 CHR 按钮只改变窗口内的时钟。")
        else:
            AgpReader(self.messages, self.stopping).start()
        self._tick()

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=14)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="WINWING AGP 面板模拟与调试", font=("Microsoft YaHei UI", 20, "bold")).pack(anchor="w")
        self.status_var = tk.StringVar(value="正在查找 AGP USB HID …")
        ttk.Label(outer, textvariable=self.status_var, font=("Microsoft YaHei UI", 11)).pack(anchor="w", pady=(3, 10))

        summary = ttk.Frame(outer)
        summary.pack(fill="x", pady=(0, 8))
        for column in range(4):
            summary.columnconfigure(column, weight=1)
        self.gear_var = tk.StringVar(value="未读取")
        self.chrono_var = tk.StringVar(value="00:00")
        self.utc_var = tk.StringVar(value="--:--:--")
        self.et_var = tk.StringVar(value="00:00")
        cards = (("LDG GEAR", self.gear_var), ("CHR 仿真", self.chrono_var),
                 ("UTC / 日期", self.utc_var), ("ET 仿真", self.et_var))
        for i, (title, variable) in enumerate(cards):
            frame = ttk.LabelFrame(summary, text=title, padding=12)
            frame.grid(row=0, column=i, sticky="nsew", padx=(0, 8 if i < 3 else 0))
            ttk.Label(frame, textvariable=variable, font=("Consolas", 19, "bold")).pack(anchor="center")

        controls = ttk.LabelFrame(outer, text="AGP 实机输出 · 机械按钮和手柄不会由 USB 移动", padding=10)
        controls.pack(fill="x", pady=(0, 8))
        ttk.Button(controls, text="CHR 开始 / 暂停", command=self._toggle_chrono).pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="CHR 复位", command=self._reset_chrono).pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="UTC / 日期", command=self._toggle_date).pack(side="left", padx=(0, 8))
        self.lamp_button = ttk.Button(controls, text="实机 LO ON 灯闪 1 秒", command=self._start_lamp_test)
        self.lamp_button.pack(side="left", padx=(0, 8))
        self.lamp_button.state(["disabled"])
        self.reset_output_button = ttk.Button(controls, text="熄灭测试灯 / 清屏", command=self._clear_outputs)
        self.reset_output_button.pack(side="left", padx=(0, 8))
        self.reset_output_button.state(["disabled"])
        self.output_status_var = tk.StringVar(value="输出：等待点击；其他灯位按公开协议试验")
        self.output_status_label = ttk.Label(controls, textvariable=self.output_status_var, foreground="#955100")
        self.output_status_label.pack(side="right")

        panel_frame = ttk.LabelFrame(outer, text="AGP 面板示意 · 点击控制灯光和数码管", padding=7)
        panel_frame.pack(fill="x", pady=(0, 8))
        self.panel = tk.Canvas(
            panel_frame, width=1050, height=540, bg="#dae1e9",
            highlightthickness=0,
        )
        self.panel.pack(fill="x")
        self.panel_buttons: dict[int, int] = {}
        self._draw_panel()

        log_frame = ttk.LabelFrame(outer, text="输入事件", padding=7)
        log_frame.pack(fill="both", expand=True)
        self.event_log = scrolledtext.ScrolledText(
            log_frame, height=9, state="disabled", font=("Consolas", 10), wrap="word"
        )
        self.event_log.pack(fill="both", expand=True)
        ttk.Label(
            outer,
            text="绿色=实体 HID；蓝色=电脑模拟；青色=两者。点击会写面板灯或数码管；USB 无法移动机械手柄和开关。",
            foreground="#475569", font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", pady=(7, 0))

    def _raise_temporarily(self) -> None:
        """Place a newly opened interactive window above existing windows briefly."""
        try:
            self.root.attributes("-topmost", True)
            self.root.lift()
            self.root.focus_force()
            self.root.after(1400, lambda: self.root.attributes("-topmost", False))
        except tk.TclError:
            pass

    def _draw_panel(self) -> None:
        c = self.panel
        self.led_visuals: dict[str, tuple[int, str, str]] = {}
        c.create_rectangle(0, 0, 1050, 540, fill="#dbe3ed", outline="")
        c.create_rectangle(230, 16, 1035, 523, fill="#222b36", outline="#697887", width=3)
        c.create_rectangle(244, 30, 1021, 509, fill="#283340", outline="#8a98a6", width=1)
        for x, y in ((249, 34), (1016, 34), (249, 504), (1016, 504)):
            c.create_oval(x - 5, y - 5, x + 5, y + 5, fill="#9aa6ae", outline="#171e26")

        def caption(x: int, y: int, value: str, size: int = 13) -> None:
            c.create_text(x, y, text=value, fill="#e4eaf0", font=("Microsoft YaHei UI", size, "bold"))

        def control(button_id: int, x1: int, y1: int, x2: int, y2: int,
                    title: str, small: bool = False) -> None:
            tag = f"ctl_{button_id}"
            box = c.create_rectangle(
                x1, y1, x2, y2, fill="#3b4653", outline="#a9b4bd",
                width=2, tags=(tag,),
            )
            c.create_text(
                (x1 + x2) / 2, (y1 + y2) / 2, text=title,
                fill="white", font=("Microsoft YaHei UI", 8 if small else 10, "bold"),
                tags=(tag,),
            )
            self.panel_buttons[button_id] = box
            c.tag_bind(tag, "<Button-1>", lambda _event, key=button_id: self._simulate_control(key))
            c.tag_bind(tag, "<Enter>", lambda _event: c.configure(cursor="hand2"))
            c.tag_bind(tag, "<Leave>", lambda _event: c.configure(cursor=""))

        # Separate gear lever unit, matching the manual's detachable assembly.
        c.create_rectangle(22, 178, 205, 511, fill="#323d49", outline="#84919d", width=3)
        caption(113, 202, "LDG GEAR", 13)
        control(23, 43, 222, 184, 263, "UP ↑")
        control(24, 43, 450, 184, 491, "DOWN ↓")
        c.create_rectangle(70, 276, 157, 438, fill="#17212c", outline="#687786", width=2)
        self.gear_handle = c.create_rectangle(88, 345, 139, 392, fill="#bcc7cf", outline="#ebf2f5", width=2, tags=("gear_lever",))
        self.gear_knob = c.create_oval(102, 355, 125, 378, fill="#e2e8ee", outline="#6c7982", tags=("gear_lever",))
        c.tag_bind("gear_lever", "<Button-1>", lambda _event: self._simulate_control(
            24 if self.sim_bits & (1 << 23) else 23
        ))
        c.tag_bind("gear_lever", "<Enter>", lambda _event: c.configure(cursor="hand2"))
        c.tag_bind("gear_lever", "<Leave>", lambda _event: c.configure(cursor=""))
        self.panel_gear_real = c.create_text(114, 288, text="实机：未读取", fill="#74e2a8", font=("Microsoft YaHei UI", 9))
        self.panel_gear_sim = c.create_text(114, 525, text="模拟：未设置", fill="#2856a2", font=("Microsoft YaHei UI", 9))

        caption(450, 55, "LDG GEAR", 14)
        for x, title, side in ((314, "L", "LEFT"), (419, "N", "CENTER"), (524, "R", "RIGHT")):
            c.create_rectangle(x, 76, x + 86, 147, fill="#19232d", outline="#85949f", width=2)
            c.create_text(x + 43, 88, text=title, fill="#b8c6d1", font=("Consolas", 9))
            unlk = c.create_oval(x + 15, 106, x + 29, 120, fill="#47383a", outline="#a47373")
            self.led_visuals[f"LDG_GEAR_UNLK_{side}"] = (unlk, "#f15b65", "#47383a")
            c.create_text(x + 55, 113, text="UNLK", fill="#b68c8c", font=("Consolas", 8))
            green = c.create_polygon(x + 34, 128, x + 52, 128, x + 43, 139, fill="#345547", outline="#87b89b")
            self.led_visuals[f"LDG_GEAR_GREEN_{side}"] = (green, "#34ef91", "#345547")
        c.create_text(450, 158, text="上方指示灯输出待验证", fill="#aab6bf", font=("Microsoft YaHei UI", 8))

        caption(859, 56, "BRK FAN", 13)
        c.create_rectangle(770, 73, 954, 156, fill="#1b2530", outline="#82909e", width=2)
        c.create_text(859, 90, text="HOT / ON", fill="#c9d4dc", font=("Consolas", 10))
        fan_hot = c.create_oval(823, 82, 834, 93, fill="#4a352c", outline="#9a644d")
        fan_on = c.create_oval(889, 82, 900, 93, fill="#345547", outline="#87b89b")
        self.led_visuals["BRAKE_FAN_HOT"] = (fan_hot, "#ff903f", "#4a352c")
        self.led_visuals["BRAKE_FAN_ON"] = (fan_on, "#34ef91", "#345547")
        control(0, 782, 105, 860, 145, "按下")
        control(1, 864, 105, 942, 145, "弹起")

        caption(457, 184, "AUTO BRK", 14)
        for button_id, x, title in ((2, 296, "LO"), (3, 402, "MED"), (4, 508, "MAX")):
            control(button_id, x, 204, x + 94, 265, title)
            led_suffix = "LO" if button_id == 2 else "MED" if button_id == 3 else "HI"
            on_dot = c.create_oval(x + 14, 209, x + 26, 221, fill="#345547", outline="#87b89b", tags=(f"ctl_{button_id}",))
            decel_dot = c.create_oval(x + 69, 209, x + 81, 221, fill="#53432d", outline="#a88a4f", tags=(f"ctl_{button_id}",))
            self.led_visuals[f"AUTOBRK_{led_suffix}_ON"] = (on_dot, "#34ef91", "#345547")
            self.led_visuals[f"AUTOBRK_DECEL_{led_suffix}"] = (decel_dot, "#ffc65c", "#53432d")
            c.create_text(x + 47, 275, text="ON / DECEL", fill="#9eacb7", font=("Consolas", 8))

        caption(861, 184, "ANTISKID / NW STRG", 10)
        c.create_rectangle(770, 202, 954, 268, fill="#1b2530", outline="#82909e", width=2)
        control(5, 782, 216, 860, 257, "ON")
        control(6, 864, 216, 942, 257, "OFF")

        c.create_rectangle(271, 293, 686, 505, fill="#1a2630", outline="#83929e", width=3)
        caption(478, 307, "CHRONO / UTC / ET", 11)
        for y, title in ((330, "CHR"), (377, "UTC"), (424, "ET")):
            c.create_text(381, y + 17, text=title, fill="#b7c5cf", font=("Consolas", 10))
            c.create_rectangle(399, y, 573, y + 34, fill="#101b21", outline="#6d8b82", width=2)
        self.panel_chr_text = c.create_text(487, 347, text="00:00", fill="#b6f0ce", font=("Consolas", 19, "bold"))
        self.panel_utc_text = c.create_text(487, 394, text="--:--:--", fill="#b6f0ce", font=("Consolas", 17, "bold"))
        self.panel_et_text = c.create_text(487, 441, text="00:00", fill="#b6f0ce", font=("Consolas", 19, "bold"))

        for cx, cy, title, ids in ((331, 348, "RST", (7, 8, 9)),
                                   (632, 348, "CHR", (10, 11, 12)),
                                   (331, 440, "DATE", (13, 14, 15))):
            c.create_text(cx, cy - 32, text=title, fill="#e3e9ec", font=("Consolas", 10))
            control(ids[0], cx - 49, cy - 13, cx - 28, cy + 13, "◀", True)
            control(ids[1], cx - 25, cy - 18, cx + 25, cy + 18, "按", True)
            control(ids[2], cx + 28, cy - 13, cx + 49, cy + 13, "▶", True)

        c.create_text(402, 478, text="UTC", fill="#dce6ec", font=("Consolas", 10))
        for button_id, x, title in ((16, 423, "GPS"), (17, 470, "INT"), (18, 517, "SET")):
            control(button_id, x, 463, x + 44, 492, title, True)
        c.create_text(618, 457, text="ET", fill="#dce6ec", font=("Consolas", 10))
        for button_id, x, title in ((19, 573, "RUN"), (20, 608, "STP"), (21, 643, "RST")):
            control(button_id, x, 469, x + 32, 498, title, True)

        caption(861, 346, "TERR ON ND", 12)
        control(22, 788, 369, 936, 436, "TERR ON ND")
        terrain_dot = c.create_oval(911, 376, 925, 390, fill="#345547", outline="#87b89b", tags=("ctl_22",))
        self.led_visuals["TERRAIN_ON"] = (terrain_dot, "#34ef91", "#345547")
        c.create_text(861, 467, text="绿色 实机  /  蓝色 模拟", fill="#b6c9d8", font=("Microsoft YaHei UI", 9))
        self._refresh_panel()
        self._refresh_output_lamps()

    def _refresh_output_lamps(self) -> None:
        for name, (item, on_color, off_color) in self.led_visuals.items():
            self.panel.itemconfigure(item, fill=on_color if self.confirmed_lamps.get(name, False) else off_color)

    def _refresh_panel(self) -> None:
        for button_id, item in self.panel_buttons.items():
            real = bool(self.bits & (1 << button_id))
            simulated = bool(self.sim_bits & (1 << button_id))
            fill = "#207b83" if real and simulated else "#19814e" if real else "#255caf" if simulated else "#3b4653"
            self.panel.itemconfigure(item, fill=fill)
        real_gear = "UP" if self.bits & (1 << 23) else "DOWN" if self.bits & (1 << 24) else "未读取"
        sim_gear = "UP" if self.sim_bits & (1 << 23) else "DOWN" if self.sim_bits & (1 << 24) else "未设置"
        self.panel.itemconfigure(self.panel_gear_real, text=f"实机：{real_gear}")
        self.panel.itemconfigure(self.panel_gear_sim, text=f"模拟：{sim_gear}")
        # The lever drawing follows physical HID only; clicks cannot move hardware.
        y1 = 296 if real_gear == "UP" else 385 if real_gear == "DOWN" else 345
        self.panel.coords(self.gear_handle, 88, y1, 139, y1 + 47)
        self.panel.coords(self.gear_knob, 102, y1 + 10, 125, y1 + 33)

    def _enqueue_output(self, kind: str, payload, quiet: bool = False) -> bool:
        if self.demo:
            if not quiet:
                self._log("演示模式：已更新窗口，未访问实体面板。")
            return False
        if not self.connected:
            self.output_status_var.set("输出失败：AGP 未连接")
            self.output_status_label.configure(foreground="#a61b29")
            self._log("AGP 未连接，无法发送输出。")
            return False
        if not self.output_worker_started:
            self.output_worker_started = True
            AgpOutputWorker(self.output_requests, self.messages, self.stopping).start()
        self.output_requests.put((kind, payload))
        self.output_status_var.set("输出：正在发送 …")
        self.output_status_label.configure(foreground="#955100")
        if not quiet:
            self._log(f"发送面板输出请求：{kind} {payload}")
        return True

    def _queue_leds(self, states: dict[str, bool]) -> None:
        self._enqueue_output("leds", states)

    def _display_payload(self) -> dict[str, str]:
        now = time.monotonic()
        chrono_seconds = self.chrono_elapsed + (
            now - self.chrono_started if self.chrono_started is not None else 0
        )
        et_seconds = self.et_elapsed + (
            now - self.et_started if self.et_started is not None else 0
        )
        chrono_whole = int(chrono_seconds)
        chrono = f"{(chrono_whole // 60) % 100:02d}:{chrono_whole % 60:02d}"
        utc_now = self._current_utc()
        utc = utc_now.strftime("%m:%d:%y") if self.date_view else utc_now.strftime("%H:%M:%S")
        et_whole = int(et_seconds)
        et = f"{(et_whole // 3600) % 100:02d}:{(et_whole // 60) % 60:02d}"
        return {"chrono": chrono, "utc": utc, "et": et}

    def _request_display(self) -> None:
        if not self.display_output_enabled:
            return
        if self.display_pending:
            self.display_dirty = True
            return
        self.display_pending = True
        if not self._enqueue_output("display", self._display_payload(), quiet=True):
            self.display_pending = False

    def _enable_display_output(self) -> None:
        self.display_output_enabled = True
        self.last_display_second = int(time.time())
        self._request_display()

    def _drive_output_for_control(self, button_id: int, source: str) -> None:
        if button_id in (2, 3, 4):
            selected = {2: "AUTOBRK_LO_ON", 3: "AUTOBRK_MED_ON", 4: "AUTOBRK_HI_ON"}[button_id]
            self._queue_leds({name: name == selected for name in (
                "AUTOBRK_LO_ON", "AUTOBRK_MED_ON", "AUTOBRK_HI_ON"
            )})
        elif button_id in (23, 24):
            up = button_id == 23
            states = {}
            for side in ("LEFT", "CENTER", "RIGHT"):
                states[f"LDG_GEAR_UNLK_{side}"] = up
                states[f"LDG_GEAR_GREEN_{side}"] = not up
            self._queue_leds(states)
            self._log("起落架指示灯为演示状态；USB 不会移动机械手柄。")
        elif button_id in (0, 1):
            self._queue_leds({"BRAKE_FAN_ON": button_id == 0})
        elif button_id == 22:
            if source == "hid":
                self.terrain_selected = not self.terrain_selected
                if self.terrain_selected:
                    self.sim_bits |= 1 << 22
                else:
                    self.sim_bits &= ~(1 << 22)
                self._refresh_panel()
            else:
                self.terrain_selected = bool(self.sim_bits & (1 << 22))
            self._queue_leds({"TERRAIN_ON": self.terrain_selected})
        elif 7 <= button_id <= 21:
            self._enable_display_output()

    def _simulate_control(self, button_id: int) -> None:
        exclusive_groups = ((0, 1), (2, 3, 4), (5, 6), (16, 17, 18),
                            (19, 20, 21), (23, 24))
        group = next((items for items in exclusive_groups if button_id in items), None)
        if group:
            for item in group:
                self.sim_bits &= ~(1 << item)
            self.sim_bits |= 1 << button_id
        elif button_id == 22:
            self.sim_bits ^= 1 << button_id
        else:
            self.sim_bits |= 1 << button_id
            self.root.after(250, lambda key=button_id: self._clear_sim_pulse(key))
        self._refresh_panel()
        self._log(f"电脑点击 {LABELS[button_id]}；机械开关/手柄不会移动")
        if 7 <= button_id <= 21:
            self._handle_clock_control(button_id, "gui")
        self._drive_output_for_control(button_id, "gui")

    def _clear_sim_pulse(self, button_id: int) -> None:
        self.sim_bits &= ~(1 << button_id)
        self._refresh_panel()

    def _log(self, message: str) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        try:
            with self.runtime_log.open("a", encoding="utf-8") as stream:
                stream.write(f"{datetime.now().isoformat(timespec='milliseconds')} {message}\n")
        except OSError:
            pass
        self.event_log.configure(state="normal")
        self.event_log.insert("end", f"[{now}] {message}\n")
        if int(self.event_log.index("end-1c").split(".")[0]) > 350:
            self.event_log.delete("1.0", "51.0")
        self.event_log.see("end")
        self.event_log.configure(state="disabled")

    def _pump_messages(self) -> None:
        try:
            while True:
                kind, *parts = self.messages.get_nowait()
                if kind == "status":
                    self.connected, label = parts
                    self.status_var.set(label)
                    self.lamp_button.state(["!disabled"] if self.connected else ["disabled"])
                    self.reset_output_button.state(["!disabled"] if self.connected else ["disabled"])
                    if not self.connected:
                        self._clear_input()
                    self._log(label)
                elif kind == "input":
                    self._apply_bits(parts[0], parts[1])
                elif kind == "output_ok":
                    action, payload = parts
                    self.output_status_var.set(f"输出成功：{action}")
                    self.output_status_label.configure(foreground="#157347")
                    if action == "leds":
                        self.confirmed_lamps.update(payload)
                        self._refresh_output_lamps()
                        self._log(f"面板灯光写入成功：{payload}")
                    elif action == "flash_lo":
                        self.confirmed_lamps["AUTOBRK_LO_ON"] = False
                        self._refresh_output_lamps()
                        self.lamp_button.state(["!disabled"] if self.connected else ["disabled"])
                        self._log("LO ON 灯已点亮 1 秒并发送熄灭。")
                    elif action == "display":
                        self.display_pending = False
                        if not self.display_confirmed_once:
                            self.display_confirmed_once = True
                            self._log(f"数码管首次写入成功：{payload}")
                        if self.display_dirty:
                            self.display_dirty = False
                            self._request_display()
                    elif action == "clear":
                        self.display_pending = False
                        self.display_dirty = False
                        self.confirmed_lamps.update({name: False for name in TEST_LED_NAMES})
                        self._refresh_output_lamps()
                        self._log("测试灯已发送熄灭，数码管已发送清屏。")
                elif kind == "output_error":
                    action, message = parts
                    self.output_status_var.set(f"输出失败：{message}")
                    self.output_status_label.configure(foreground="#a61b29")
                    self._log(f"面板输出错误 [{action}]：{message}")
                    if action in ("display", "init"):
                        self.display_pending = False
                        self.display_dirty = False
                        self.display_output_enabled = False
                    if action == "init":
                        self.output_worker_started = False
                    if action == "flash_lo":
                        self.lamp_button.state(["!disabled"] if self.connected else ["disabled"])
        except queue.Empty:
            pass

    def _clear_input(self) -> None:
        self.seen_first_report = False
        self.bits = 0
        self.display_output_enabled = False
        self.gear_var.set("未连接")
        self._refresh_panel()

    def _apply_bits(self, bits: int, previous: int | None) -> None:
        self.bits = bits
        self._refresh_panel()
        if bits & (1 << 23):
            self.gear_var.set("UP ↑")
        elif bits & (1 << 24):
            self.gear_var.set("DOWN ↓")
        else:
            self.gear_var.set("中间 / 未定义")
        if previous is None:
            self.seen_first_report = True
            self._log(f"已取得 HID 输入基线 0x{bits:024X}；绿色为当前有效状态。")
            return
        self._log(f"HID 输入变化 0x{previous:024X} → 0x{bits:024X}")
        changed = (bits ^ previous) & ((1 << len(BUTTON_NAMES)) - 1)
        for button_id in range(len(BUTTON_NAMES)):
            if not changed & (1 << button_id):
                continue
            pressed = bool(bits & (1 << button_id))
            suffix = "实测" if button_id in VERIFIED_IDS else "参考映射"
            self._log(f"{'按下/进入' if pressed else '松开/离开'} {LABELS[button_id]} ({suffix})")
            if pressed:
                if 7 <= button_id <= 21:
                    self._handle_clock_control(button_id, "hid")
                self._drive_output_for_control(button_id, "hid")

    def _toggle_chrono(self, log: bool = True) -> None:
        now = time.monotonic()
        if self.chrono_started is None:
            self.chrono_started = now
            state = "开始"
        else:
            self.chrono_elapsed += now - self.chrono_started
            self.chrono_started = None
            state = "暂停"
        if log:
            self._log(f"软件 CHR {state}")
            self._enable_display_output()

    def _reset_chrono(self, log: bool = True) -> None:
        self.chrono_elapsed = 0.0
        if self.chrono_started is not None:
            self.chrono_started = time.monotonic()
        if log:
            self._log("软件 CHR 复位")
            self._enable_display_output()

    def _toggle_date(self, log: bool = True) -> None:
        self.date_view = not self.date_view
        if log:
            self._log("软件 UTC / 日期显示切换")
            self._enable_display_output()

    def _start_et(self) -> None:
        if self.et_started is None:
            self.et_started = time.monotonic()

    def _stop_et(self) -> None:
        if self.et_started is not None:
            self.et_elapsed += time.monotonic() - self.et_started
            self.et_started = None

    def _reset_et(self) -> None:
        self.et_elapsed = 0.0
        self.et_started = None

    def _current_utc(self) -> datetime:
        return datetime.now(timezone.utc) + self.utc_offset

    def _adjust_chrono(self, delta_seconds: int, title: str) -> None:
        now = time.monotonic()
        current = self.chrono_elapsed + (
            now - self.chrono_started if self.chrono_started is not None else 0
        )
        self.chrono_elapsed = max(0.0, current + delta_seconds)
        if self.chrono_started is not None:
            self.chrono_started = now
        self._log(f"{title}：CHR 调整 {delta_seconds:+d} 秒，当前 {self._mmss(self.chrono_elapsed)}")

    def _adjust_utc(self, direction: int, title: str) -> None:
        if self.date_view:
            self.utc_offset += timedelta(days=direction)
            unit = "天"
            shown = self._current_utc().strftime("%Y-%m-%d")
        else:
            self.utc_offset += timedelta(minutes=direction)
            unit = "分钟"
            shown = self._current_utc().strftime("%H:%M:%S")
        self._log(f"{title}：UTC/日期调整 {direction:+d} {unit}，软件值 {shown}")

    def _handle_clock_control(self, button_id: int, source: str) -> None:
        """Apply one GUI or rising-edge HID clock/selector action."""
        origin = "实体" if source == "hid" else "电脑"
        if button_id == 7:
            self._adjust_chrono(-60, f"{origin} RST 左转")
        elif button_id == 8:
            self._reset_chrono(log=False)
            self._log(f"{origin} RST 按下：CHR 复位为 00:00")
        elif button_id == 9:
            self._adjust_chrono(60, f"{origin} RST 右转")
        elif button_id == 10:
            self._adjust_chrono(-1, f"{origin} CHR 左转")
        elif button_id == 11:
            self._toggle_chrono(log=False)
            self._log(f"{origin} CHR 按下：{'开始' if self.chrono_started is not None else '暂停'}")
        elif button_id == 12:
            self._adjust_chrono(1, f"{origin} CHR 右转")
        elif button_id == 13:
            self._adjust_utc(-1, f"{origin} DATE 左转")
        elif button_id == 14:
            self._toggle_date(log=False)
            self._log(f"{origin} DATE 按下：切换到{'日期' if self.date_view else 'UTC 时间'}")
        elif button_id == 15:
            self._adjust_utc(1, f"{origin} DATE 右转")
        elif button_id in (16, 17, 18):
            if source == "hid":
                for key in (16, 17, 18):
                    self.sim_bits &= ~(1 << key)
                self._refresh_panel()
            mode = {16: "GPS", 17: "INT", 18: "SET"}[button_id]
            self._log(f"{origin} UTC 档位：{mode}；数字仍取软件 UTC 时间")
        elif button_id == 19:
            self._start_et()
            self._log(f"{origin} ET 档位：RUN")
        elif button_id == 20:
            self._stop_et()
            self._log(f"{origin} ET 档位：STP")
        elif button_id == 21:
            self._reset_et()
            self._log(f"{origin} ET 档位：RST，计时清零")

    @staticmethod
    def _mmss(seconds: float) -> str:
        whole = int(seconds)
        return f"{whole // 60:02d}:{whole % 60:02d}"

    @staticmethod
    def _hhmmss(seconds: float) -> str:
        whole = int(seconds)
        return f"{whole // 3600:02d}:{(whole // 60) % 60:02d}:{whole % 60:02d}"

    def _tick(self) -> None:
        if self.stopping.is_set():
            return
        self._pump_messages()
        now = time.monotonic()
        chrono = self.chrono_elapsed + (now - self.chrono_started if self.chrono_started is not None else 0)
        et = self.et_elapsed + (now - self.et_started if self.et_started is not None else 0)
        self.chrono_var.set(self._mmss(chrono))
        self.et_var.set(self._hhmmss(et))
        utc = self._current_utc()
        utc_bits = self.sim_bits if self.sim_bits & ((1 << 16) | (1 << 17) | (1 << 18)) else self.bits
        mode = "GPS" if utc_bits & (1 << 16) else "INT" if utc_bits & (1 << 17) else "SET" if utc_bits & (1 << 18) else "--"
        clock_text = utc.strftime("%Y-%m-%d") if self.date_view else utc.strftime("%H:%M:%S")
        self.utc_var.set(f"{clock_text} {mode}")
        self.panel.itemconfigure(self.panel_chr_text, text=self.chrono_var.get())
        self.panel.itemconfigure(self.panel_utc_text, text=clock_text)
        self.panel.itemconfigure(self.panel_et_text, text=self.et_var.get())
        second = int(time.time())
        if self.display_output_enabled and second != self.last_display_second:
            self.last_display_second = second
            self._request_display()
        self.root.after(100, self._tick)

    def _start_lamp_test(self) -> None:
        if not self.connected or self.demo:
            self._log("未连接 AGP，不能发送灯光测试。")
            return
        self.lamp_button.state(["disabled"])
        if not self._enqueue_output("flash_lo", {}):
            self.lamp_button.state(["!disabled"] if self.connected else ["disabled"])

    def _clear_outputs(self) -> None:
        self.display_output_enabled = False
        self.display_dirty = False
        self._enqueue_output("clear", {})

    def close(self) -> None:
        self.stopping.set()
        self.output_requests.put(("stop", {}))
        self.root.destroy()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Open GUI without touching HID hardware")
    args = parser.parse_args()
    root = tk.Tk()
    AgpPanelApp(root, args.demo)
    root.mainloop()


if __name__ == "__main__":
    main()
