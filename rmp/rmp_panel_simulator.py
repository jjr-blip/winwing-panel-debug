"""WINCTRL 32 RMP 1.0 (VID 0x4098 / PID 0xBB85) HID mirror console - Python/tkinter 版。

移植自 rmp-console (Tauri v2 + Rust hidapi + 原生 JS/CSS)，协议依据同目录
《WINCTRL_32_RMP_1_HID_协议规格.md》：
  - Input  Report 0x01 (24B)  : 21 个 Button 位图 + 双编码器 D0/D1 计数
  - Output Report 0x02 (14B)  : 厂商命令通道（0x49 写 LED/亮度、0x00/01/02/03/18 查询）
  - Output Report 0xF0 (64B)  : 分块流，写 ACTIVE / STBY 两个六位数码管

仅使用 Python 标准库（ctypes + tkinter），不需要 hidapi 或其它第三方包。
运行：py -3.11 -B rmp_panel_simulator.py
"""

from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
import queue
import struct
import threading
import time
import tkinter as tk

# ---------------------------------------------------------------------------
# 常量与协议表
# ---------------------------------------------------------------------------

VID = 0x4098
PID_APP = 0xBB85
PID_BOOT = 0xBB82
PART_RMP = bytes((0x82, 0xBB, 0x00, 0x00))

BUTTON_NAMES = [
    "↔", "VHF1", "VHF2", "VHF3", "LOAD", "HF1", "HF2", "AM", "NAV",
    "VOR", "ILS", "GLS", "MLS", "ADF", "ENC-A CCW", "ENC-A CW",
    "ENC-B CCW", "ENC-B CW", "ENC PUSH", "ON/OFF A", "ON/OFF B",
]

LED_CODES = [0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A,
             0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x10]
LED_NAMES = ["SEL", "VHF1", "VHF2", "VHF3", "LOAD", "HF1", "HF2", "AM",
             "NAV", "VOR", "ILS", "GLS", "MLS", "ADF"]

# (LED 索引, Button 1-based 编号)：按下沿翻转对应箭头指示灯并保持
LED_BUTTON_PAIRS = [
    (1, 2), (2, 3), (3, 4), (4, 5), (5, 6), (6, 7),
    (7, 8), (8, 9), (9, 10), (10, 11), (11, 12), (12, 13), (13, 14),
]

GLYPHS = {
    "0": 0x3F, "1": 0x06, "2": 0x5B, "3": 0x4F, "4": 0x66, "5": 0x6D,
    "6": 0x7D, "7": 0x07, "8": 0x7F, "9": 0x6F, "-": 0x40, "_": 0x08,
    "A": 0x77, "B": 0x7C, "C": 0x39, "D": 0x5E, "E": 0x79, "F": 0x71,
    "H": 0x76, "L": 0x38, "N": 0x54, "O": 0x5C, "P": 0x73, "R": 0x50,
    "T": 0x78, "U": 0x3E, " ": 0x00,
}

QUERY_CMDS = {
    "heartbeat": (1, 0x00),
    "hw": (1, 0x01),
    "fw": (1, 0x02),
    "sn": (1, 0x03),
    "mode": (1, 0x18),
}

# ---------------------------------------------------------------------------
# Win32 HID（ctypes）
# ---------------------------------------------------------------------------

DIGCF_PRESENT = 0x02
DIGCF_DEVICEINTERFACE = 0x10
FILE_SHARE_READ = 0x01
FILE_SHARE_WRITE = 0x02
OPEN_EXISTING = 3
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_FLAG_OVERLAPPED = 0x40000000
ERROR_IO_PENDING = 997
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
INVALID_HANDLE_VALUE = C.c_void_p(-1).value


class GUID(C.Structure):
    _fields_ = [("Data1", W.DWORD), ("Data2", W.WORD),
                ("Data3", W.WORD), ("Data4", W.BYTE * 8)]


class SP_DEVICE_INTERFACE_DATA(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("InterfaceClassGuid", GUID),
                ("Flags", W.DWORD), ("Reserved", C.c_void_p)]


class HIDD_ATTRIBUTES(C.Structure):
    _fields_ = [("Size", W.ULONG), ("VendorID", W.USHORT),
                ("ProductID", W.USHORT), ("VersionNumber", W.USHORT)]


class HIDP_CAPS(C.Structure):
    _fields_ = [
        ("Usage", W.USHORT), ("UsagePage", W.USHORT),
        ("InputReportByteLength", W.USHORT),
        ("OutputReportByteLength", W.USHORT),
        ("FeatureReportByteLength", W.USHORT),
        ("Reserved", W.USHORT * 17),
        ("NumberLinkCollectionNodes", W.USHORT),
        ("NumberInputButtonCaps", W.USHORT),
        ("NumberInputValueCaps", W.USHORT),
        ("NumberInputDataIndices", W.USHORT),
        ("NumberOutputButtonCaps", W.USHORT),
        ("NumberOutputValueCaps", W.USHORT),
        ("NumberOutputDataIndices", W.USHORT),
        ("NumberFeatureButtonCaps", W.USHORT),
        ("NumberFeatureValueCaps", W.USHORT),
        ("NumberFeatureDataIndices", W.USHORT),
    ]


class OVERLAPPED(C.Structure):
    _fields_ = [("Internal", C.c_void_p), ("InternalHigh", C.c_void_p),
                ("Offset", W.DWORD), ("OffsetHigh", W.DWORD),
                ("hEvent", W.HANDLE)]


_WIN = None


def _win():
    global _WIN
    if _WIN is not None:
        return _WIN
    hid = C.WinDLL("hid.dll", use_last_error=True)
    setup = C.WinDLL("setupapi.dll", use_last_error=True)
    kernel = C.WinDLL("kernel32.dll", use_last_error=True)

    hid.HidD_GetHidGuid.argtypes = [C.POINTER(GUID)]
    hid.HidD_GetAttributes.argtypes = [C.c_void_p, C.POINTER(HIDD_ATTRIBUTES)]
    hid.HidD_GetAttributes.restype = W.BOOL
    hid.HidD_GetPreparsedData.argtypes = [C.c_void_p, C.POINTER(C.c_void_p)]
    hid.HidD_GetPreparsedData.restype = W.BOOL
    hid.HidD_FreePreparsedData.argtypes = [C.c_void_p]
    hid.HidD_FreePreparsedData.restype = W.BOOL
    hid.HidP_GetCaps.argtypes = [C.c_void_p, C.POINTER(HIDP_CAPS)]
    hid.HidP_GetCaps.restype = W.ULONG

    setup.SetupDiGetClassDevsW.argtypes = [C.POINTER(GUID), W.LPCWSTR, W.HWND, W.DWORD]
    setup.SetupDiGetClassDevsW.restype = C.c_void_p
    setup.SetupDiEnumDeviceInterfaces.argtypes = [
        C.c_void_p, C.c_void_p, C.POINTER(GUID), W.DWORD,
        C.POINTER(SP_DEVICE_INTERFACE_DATA)]
    setup.SetupDiEnumDeviceInterfaces.restype = W.BOOL
    setup.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        C.c_void_p, C.POINTER(SP_DEVICE_INTERFACE_DATA), C.c_void_p,
        W.DWORD, C.POINTER(W.DWORD), C.c_void_p]
    setup.SetupDiGetDeviceInterfaceDetailW.restype = W.BOOL
    setup.SetupDiDestroyDeviceInfoList.argtypes = [C.c_void_p]
    setup.SetupDiDestroyDeviceInfoList.restype = W.BOOL

    kernel.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p,
                                   W.DWORD, W.DWORD, W.HANDLE]
    kernel.CreateFileW.restype = C.c_void_p
    kernel.CloseHandle.argtypes = [C.c_void_p]
    kernel.CloseHandle.restype = W.BOOL
    kernel.CreateEventW.argtypes = [C.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR]
    kernel.CreateEventW.restype = C.c_void_p
    kernel.ResetEvent.argtypes = [C.c_void_p]
    kernel.ResetEvent.restype = W.BOOL
    kernel.ReadFile.argtypes = [C.c_void_p, C.c_void_p, W.DWORD,
                                C.POINTER(W.DWORD), C.POINTER(OVERLAPPED)]
    kernel.ReadFile.restype = W.BOOL
    kernel.WriteFile.argtypes = [C.c_void_p, C.c_void_p, W.DWORD,
                                 C.POINTER(W.DWORD), C.c_void_p]
    kernel.WriteFile.restype = W.BOOL
    kernel.WaitForSingleObject.argtypes = [C.c_void_p, W.DWORD]
    kernel.WaitForSingleObject.restype = W.DWORD
    kernel.GetOverlappedResult.argtypes = [C.c_void_p, C.POINTER(OVERLAPPED),
                                           C.POINTER(W.DWORD), W.BOOL]
    kernel.GetOverlappedResult.restype = W.BOOL
    kernel.CancelIoEx.argtypes = [C.c_void_p, C.POINTER(OVERLAPPED)]
    kernel.CancelIoEx.restype = W.BOOL
    _WIN = (hid, setup, kernel)
    return _WIN


def find_rmp_interface():
    """返回 (path, pid, mode, input_report_len, output_report_len)；优先 APP(0xBB85)，其次 BOOT(0xBB82)。"""
    hid, setup, kernel = _win()
    guid = GUID()
    hid.HidD_GetHidGuid(C.byref(guid))
    info = setup.SetupDiGetClassDevsW(
        C.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    if info == INVALID_HANDLE_VALUE:
        raise OSError(C.get_last_error(), "无法枚举 HID 接口")
    found = {}
    try:
        index = 0
        while True:
            data = SP_DEVICE_INTERFACE_DATA()
            data.cbSize = C.sizeof(data)
            if not setup.SetupDiEnumDeviceInterfaces(
                    info, None, C.byref(guid), index, C.byref(data)):
                if C.get_last_error() == 259:
                    break
                raise OSError(C.get_last_error(), "枚举 HID 接口失败")
            index += 1
            required = W.DWORD()
            setup.SetupDiGetDeviceInterfaceDetailW(
                info, C.byref(data), None, 0, C.byref(required), None)
            if required.value < 8:
                continue
            detail = C.create_string_buffer(required.value)
            C.cast(detail, C.POINTER(W.DWORD)).contents.value = 8
            if not setup.SetupDiGetDeviceInterfaceDetailW(
                    info, C.byref(data), detail, required.value,
                    C.byref(required), None):
                continue
            path = C.wstring_at(C.addressof(detail) + 4).split("\0", 1)[0]
            low = path.lower()
            if not low.startswith("\\\\?\\hid#"):
                continue
            pid = None
            if f"vid_{VID:04x}&pid_{PID_APP:04x}" in low:
                pid, mode = PID_APP, "APP"
            elif f"vid_{VID:04x}&pid_{PID_BOOT:04x}" in low:
                pid, mode = PID_BOOT, "BOOT"
            if pid is None or pid in found:
                continue
            meta = kernel.CreateFileW(path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                      None, OPEN_EXISTING, 0, None)
            if meta == INVALID_HANDLE_VALUE:
                continue
            try:
                attrs = HIDD_ATTRIBUTES()
                attrs.Size = C.sizeof(attrs)
                if not hid.HidD_GetAttributes(meta, C.byref(attrs)):
                    continue
                if attrs.VendorID != VID or attrs.ProductID != pid:
                    continue
                in_len = 64
                out_len = 64
                pp = C.c_void_p()
                if hid.HidD_GetPreparsedData(meta, C.byref(pp)):
                    try:
                        caps = HIDP_CAPS()
                        if hid.HidP_GetCaps(pp, C.byref(caps)):
                            if caps.InputReportByteLength:
                                in_len = caps.InputReportByteLength
                            if caps.OutputReportByteLength:
                                out_len = caps.OutputReportByteLength
                    finally:
                        hid.HidD_FreePreparsedData(pp)
                found[pid] = (path, pid, mode, in_len, out_len)
            finally:
                kernel.CloseHandle(meta)
    finally:
        setup.SetupDiDestroyDeviceInfoList(info)
    if PID_APP in found:
        return found[PID_APP]
    if PID_BOOT in found:
        return found[PID_BOOT]
    raise OSError(0, "未找到 WINCTRL 32 RMP（VID 0x4098 / PID 0xBB85）。请确认 USB 已连接。")


class RmpHid:
    """一个 HID 设备：读句柄（overlapped）供读取线程使用，写句柄同步写。

    Windows HID 的 WriteFile 要求缓冲区长度等于设备输出报告长度
    （本设备为 64 字节，因 0xF0 报告为 64 字节），短帧必须补零到该长度。
    """

    def __init__(self, path: str, in_len: int, out_len: int):
        _, _, kernel = _win()
        self.in_len = max(64, in_len)
        self.out_len = max(64, out_len)
        self.rhandle = kernel.CreateFileW(
            path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
            None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
        if self.rhandle == INVALID_HANDLE_VALUE:
            raise OSError(C.get_last_error(), "无法打开 HID 读取句柄")
        self.whandle = kernel.CreateFileW(
            path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
            None, OPEN_EXISTING, 0, None)
        if self.whandle == INVALID_HANDLE_VALUE:
            err = C.get_last_error()
            kernel.CloseHandle(self.rhandle)
            raise OSError(err, "无法打开 HID 写入句柄")
        self.event = kernel.CreateEventW(None, True, False, None)
        self._lock = threading.Lock()
        self._closed = False

    def read(self, timeout_ms: int = 200):
        _, _, kernel = _win()
        kernel.ResetEvent(self.event)
        ov = OVERLAPPED()
        ov.hEvent = self.event
        buf = C.create_string_buffer(self.in_len)
        cnt = W.DWORD()
        ok = kernel.ReadFile(self.rhandle, buf, self.in_len, C.byref(cnt), C.byref(ov))
        if not ok:
            err = C.get_last_error()
            if err != ERROR_IO_PENDING:
                raise OSError(err, "HID 读取失败")
            wait = kernel.WaitForSingleObject(self.event, timeout_ms)
            if wait == WAIT_TIMEOUT:
                kernel.CancelIoEx(self.rhandle, C.byref(ov))
                kernel.WaitForSingleObject(self.event, 0xFFFFFFFF)
                kernel.GetOverlappedResult(self.rhandle, C.byref(ov), C.byref(cnt), False)
                return None
            if wait != WAIT_OBJECT_0:
                raise OSError(C.get_last_error(), "HID 等待失败")
            if not kernel.GetOverlappedResult(self.rhandle, C.byref(ov), C.byref(cnt), False):
                raise OSError(C.get_last_error(), "HID 读取结束失败")
        return buf.raw[:cnt.value]

    def write(self, data: bytes) -> None:
        _, _, kernel = _win()
        data = bytes(data)
        if len(data) > self.out_len:
            raise OSError(0, f"HID 写入帧过长: {len(data)} > {self.out_len}")
        if len(data) < self.out_len:
            data = data + b"\x00" * (self.out_len - len(data))
        with self._lock:
            if self._closed or self.whandle == INVALID_HANDLE_VALUE:
                raise OSError(0, "HID 写入句柄已关闭")
            buf = C.create_string_buffer(data, len(data))
            n = W.DWORD()
            if not kernel.WriteFile(self.whandle, buf, len(data), C.byref(n), None):
                raise OSError(C.get_last_error(), "HID 写入失败")
            if n.value != len(data):
                raise OSError(0, f"HID 写入长度不足: {n.value}/{len(data)}")

    def close(self) -> None:
        _, _, kernel = _win()
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for h in (self.whandle, self.rhandle, self.event):
                if h and h != INVALID_HANDLE_VALUE:
                    kernel.CloseHandle(h)
            self.whandle = INVALID_HANDLE_VALUE
            self.rhandle = INVALID_HANDLE_VALUE
            self.event = None


# ---------------------------------------------------------------------------
# 协议编码
# ---------------------------------------------------------------------------

def wctrl_frame(length: int, cmd: int, payload: bytes = b"") -> bytes:
    f = bytearray(14)
    f[0] = 0x02
    f[1:5] = PART_RMP
    f[5] = length
    f[6] = cmd
    for i, b in enumerate(payload[:7]):
        f[7 + i] = b
    return bytes(f)


def set_led_frame(code: int, value: int) -> bytes:
    return wctrl_frame(3, 0x49, bytes((code, value, 0x00)))


def glyph(ch: str) -> int:
    return GLYPHS.get(ch.upper(), 0x00)


def text_to_glyphs(text: str, digits: int = 6) -> bytes:
    out: list[int] = []
    for ch in text:
        if ch == "." and out and (out[-1] & 0x80) == 0:
            out[-1] |= 0x80
        else:
            out.append(glyph(ch))
    if len(out) > digits:
        out = out[-digits:]
    return bytes([0] * (digits - len(out)) + out)


def stream_message(cmd: int, ts: int, data: bytes) -> bytes:
    m = bytearray(PART_RMP)
    m.append(cmd)
    m.extend((0x01, 0x00, 0x00))
    m.extend(struct.pack("<I", ts & 0xFFFFFFFF))
    m.append(0x00)
    m.extend(struct.pack("<H", len(data)))
    m.extend((0x00, 0x00))
    m.extend(data)
    return bytes(m)


def display_report(seq: int, chunk: bytes) -> bytes:
    n = min(len(chunk), 60)
    pkt = bytearray(64)
    pkt[0] = 0xF0
    pkt[1] = (seq >> 8) & 0xFF
    pkt[2] = seq & 0xFF
    pkt[3] = n
    pkt[4:4 + n] = chunk[:n]
    return bytes(pkt)


def display_reset_packet() -> bytes:
    pkt = bytearray(64)
    pkt[0] = 0xF0
    pkt[1] = 0x02
    return bytes(pkt)


def freq_to_khz(text: str):
    try:
        v = float(text.strip())
    except (ValueError, AttributeError):
        return None
    if v != v or v < 0.0 or v > 999.0:
        return None
    return int(round(v * 1000.0))


def khz_to_freq(k: int) -> str:
    return f"{k / 1000.0:.3f}"


def fmt_delta(v: int) -> str:
    if v > 0:
        return f"+{v}"
    if v < 0:
        return str(v)
    return "±0"


# ---------------------------------------------------------------------------
# 配色
# ---------------------------------------------------------------------------

BG = "#0b0f14"
PANEL = "#121820"
CARD = "#151c25"
BORDER = "#263241"
TEXT = "#dbe4ee"
DIM = "#7d8b9c"
AMBER = "#ffbe63"
GREEN = "#3ddc84"
RED = "#ff6b6b"
BLUE = "#5aa9ff"
KEY_BG = "#1b2430"
KEY_BG_PRESSED = "#24402f"
LAMP_OFF = "#2a3441"
LAMP_ON = "#3ddc84"


# ---------------------------------------------------------------------------
# 主应用
# ---------------------------------------------------------------------------

class RmpApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("RMP Console — WINCTRL 32 RMP 1.0 (Python)")
        root.configure(bg=BG)
        root.geometry("1300x880")
        root.minsize(1200, 820)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        # 运行时状态（对应 Rust Runtime + PanelSnapshot）
        self.hid: RmpHid | None = None
        self.connected = False
        self.mode = "DISCONNECTED"
        self.pid = 0
        self.running = False
        self.mirror_leds = True
        self.display_link = False
        self.buttons = [False] * 21
        self.prev_buttons = [False] * 21
        self.d0 = 0
        self.d1 = 0
        self.d0_delta = 0
        self.d1_delta = 0
        self.on_off = "—"
        self.on_off_ui = ""
        self.leds = [False] * 14
        self.brightness = [0, 0, 0]
        self.last_frame = ""
        self.frame_count = 0
        self.fps = 0.0
        self.error: str | None = None
        self.disp_active = "118.000"
        self.disp_standby = "121.500"
        self.disp_sent_active = ""
        self.disp_sent_standby = ""
        self.disp_seq = 0
        self.stby_khz = 121500

        self._fps_t = time.monotonic()
        self._fps_n = 0
        self._last_good = time.monotonic()
        self._last_render = 0.0
        self._dirty = True
        self._frame_history: list[str] = []
        self._last_hex = ""
        self._resp_q: queue.Queue = queue.Queue()
        self._ui_q: queue.Queue = queue.Queue()
        self._stopping = threading.Event()
        self._reader: threading.Thread | None = None

        self._build_toolbar()
        self._build_main()
        self._build_statusbar()
        self._render()
        self.root.after(30, self._pump)
        self.root.after(200, self._auto_connect)

    # ---------------- UI 构建 ----------------

    def _build_toolbar(self):
        bar = tk.Frame(self.root, bg=PANEL, height=48)
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)

        left = tk.Frame(bar, bg=PANEL)
        left.pack(side="left", padx=14)
        tk.Label(left, text="WINCTRL", bg=AMBER, fg="#11161c", font=("Segoe UI", 9, "bold"),
                 padx=6, pady=1).pack(side="left", pady=12)
        tk.Label(left, text=" 32 RMP 1.0", bg=PANEL, fg=TEXT,
                 font=("Segoe UI", 12, "bold")).pack(side="left")
        tk.Label(left, text="HID Mirror Console", bg=PANEL, fg=DIM,
                 font=("Segoe UI", 10)).pack(side="left", padx=(8, 0))

        right = tk.Frame(bar, bg=PANEL)
        right.pack(side="right", padx=14)
        self.conn_dot = tk.Canvas(right, width=14, height=14, bg=PANEL, highlightthickness=0)
        self.conn_dot.pack(side="left", pady=17)
        self.conn_text = tk.Label(right, text="未连接", bg=PANEL, fg=TEXT, font=("Segoe UI", 10))
        self.conn_text.pack(side="left", padx=(4, 10))
        self.mode_label = tk.Label(right, text="DISCONNECTED", bg="#1c2a3a", fg=BLUE,
                                   font=("Consolas", 9, "bold"), padx=6, pady=1)
        self.mode_label.pack(side="left", padx=(0, 10))
        self.pid_label = tk.Label(right, text="", bg=PANEL, fg=DIM, font=("Consolas", 9))
        self.pid_label.pack(side="left", padx=(0, 10))
        self.fps_label = tk.Label(right, text="", bg=PANEL, fg=DIM, font=("Consolas", 9))
        self.fps_label.pack(side="left", padx=(0, 12))
        self.btn_connect = tk.Button(
            right, text="连接设备", command=self.connect, bg="#2b6cb0", fg="white",
            activebackground="#3b82f6", activeforeground="white", relief="flat",
            font=("Segoe UI", 9, "bold"), padx=12, pady=4, cursor="hand2")
        self.btn_connect.pack(side="left")
        self.btn_disconnect = tk.Button(
            right, text="断开", command=self.disconnect, bg="#3a2430", fg=TEXT,
            activebackground="#5a2d3f", activeforeground=TEXT, relief="flat",
            font=("Segoe UI", 9, "bold"), padx=12, pady=4, cursor="hand2")

    def _build_main(self):
        self.err_banner = tk.Label(self.root, text="", bg="#4a1d1d", fg="#ffb4b4",
                                   font=("Segoe UI", 9), anchor="w", padx=12, pady=4)

        self._set_error(None)

        main = tk.Frame(self.root, bg=BG)
        self.main_frame = main
        main.pack(fill="both", expand=True, padx=10, pady=(8, 4))

        left = tk.Frame(main, bg=BG)
        left.pack(side="left", fill="both", expand=True)

        self._build_panel(left)
        self._build_side(main)

    def _build_panel(self, parent):
        shell = tk.Frame(parent, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        shell.pack(fill="both", expand=True)

        head = tk.Frame(shell, bg=PANEL)
        head.pack(fill="x", padx=12, pady=(8, 2))
        tk.Label(head, text="RADIO MAGNETIC PICKER", bg=PANEL, fg=TEXT,
                 font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Label(head, text="USB HID · VID 0x4098 · PID 0xBB85 · REPORT 0x01 / 0x02",
                 bg=PANEL, fg=DIM, font=("Consolas", 8)).pack(side="right")

        rmp = tk.Frame(shell, bg=PANEL)
        rmp.pack(fill="both", expand=True, padx=14, pady=8)

        # 显示窗
        top = tk.Frame(rmp, bg=PANEL)
        top.pack(fill="x", pady=(4, 10))
        top.grid_columnconfigure(0, weight=1)
        top.grid_columnconfigure(2, weight=1)

        act_col = tk.Frame(top, bg=PANEL)
        act_col.grid(row=0, column=0, sticky="e", padx=(0, 8))
        tk.Label(act_col, text="ACTIVE", bg=PANEL, fg=DIM,
                 font=("Consolas", 8)).pack(anchor="w")
        self.disp_active_lbl = tk.Label(
            act_col, text="118.000", bg="#04070b", fg=AMBER,
            font=("Consolas", 26, "bold"), width=9, pady=4,
            highlightbackground=BORDER, highlightthickness=1)
        self.disp_active_lbl.pack()

        mid = tk.Frame(top, bg=PANEL)
        mid.grid(row=0, column=1, padx=6)
        self.sel_lamp = tk.Canvas(mid, width=14, height=14, bg=PANEL, highlightthickness=0)
        self.sel_lamp.pack(pady=(8, 4))
        self._sel_dot = self.sel_lamp.create_oval(2, 2, 12, 12, fill=LAMP_OFF, outline="")
        tk.Button(mid, text="↔", command=lambda: None, bg=KEY_BG, fg=TEXT,
                  activebackground="#2a3644", activeforeground=TEXT, relief="flat",
                  font=("Segoe UI", 18, "bold"), width=3, pady=2,
                  cursor="hand2").pack()

        stby_col = tk.Frame(top, bg=PANEL)
        stby_col.grid(row=0, column=2, sticky="w", padx=(8, 0))
        tk.Label(stby_col, text="STBY/CRS", bg=PANEL, fg=DIM,
                 font=("Consolas", 8)).pack(anchor="w")
        self.disp_stby_lbl = tk.Label(
            stby_col, text="121.500", bg="#04070b", fg=AMBER,
            font=("Consolas", 26, "bold"), width=9, pady=4,
            highlightbackground=BORDER, highlightthickness=1)
        self.disp_stby_lbl.pack()

        # 中部：左侧按键区 + 右侧旋钮/开关
        mid_area = tk.Frame(rmp, bg=PANEL)
        mid_area.pack(fill="both", expand=True)

        keys = tk.Frame(mid_area, bg=PANEL)
        keys.pack(side="left", fill="both", expand=True)
        for c in range(6):
            keys.grid_columnconfigure(c, weight=1, uniform="k")

        self.key_widgets: dict[int, dict] = {}

        def make_key(parent, col, row, btn_no, text, led_idx=None, span=1, rowspan=1, command=None):
            frame = tk.Frame(parent, bg=KEY_BG, highlightbackground=BORDER,
                             highlightthickness=1, width=68, height=54)
            frame.grid(row=row, column=col, columnspan=span, rowspan=rowspan,
                       padx=3, pady=3, sticky="nsew")
            frame.grid_propagate(False)
            lamp = tk.Canvas(frame, width=18, height=10, bg=KEY_BG, highlightthickness=0)
            lamp.create_polygon(1, 9, 9, 1, 17, 9, fill=LAMP_OFF, outline="")
            lamp.pack(pady=(5, 0))
            lbl = tk.Label(frame, text=text, bg=KEY_BG, fg=TEXT,
                           font=("Segoe UI", 8, "bold"))
            lbl.pack()
            if command is not None:
                for w in (frame, lamp, lbl):
                    w.bind("<Button-1>", lambda _e, c=command: c())
                    w.configure(cursor="hand2")
            self.key_widgets[btn_no] = {
                "frame": frame, "lamp": lamp, "label": lbl, "led_idx": led_idx,
            }
            return frame

        make_key(keys, 0, 0, 2, "VHF1", 1)
        make_key(keys, 1, 0, 3, "VHF2", 2)
        make_key(keys, 2, 0, 4, "VHF3", 3)
        make_key(keys, 3, 0, 5, "LOAD", 4)
        tk.Frame(keys, bg=PANEL).grid(row=0, column=4, sticky="nsew")
        tk.Frame(keys, bg=PANEL).grid(row=0, column=5, sticky="nsew")

        make_key(keys, 0, 1, 6, "HF1", 5)
        hole = tk.Frame(keys, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        hole.grid(row=1, column=1, padx=3, pady=3, sticky="nsew")
        tk.Label(hole, text="·", bg=PANEL, fg="#2a3441").pack(expand=True)
        make_key(keys, 2, 1, 7, "HF2", 6)
        make_key(keys, 3, 1, 8, "AM", 7)
        tk.Frame(keys, bg=PANEL).grid(row=1, column=4, sticky="nsew")
        tk.Frame(keys, bg=PANEL).grid(row=1, column=5, sticky="nsew")

        div = tk.Frame(keys, bg=PANEL)
        div.grid(row=2, column=0, columnspan=6, sticky="ew", pady=4)
        tk.Label(div, text="────────  STBY NAV  ────────", bg=PANEL, fg=DIM,
                 font=("Consolas", 8)).pack()

        make_key(keys, 0, 3, 9, "NAV", 8)
        guard = tk.Frame(keys, bg="#0e141b", highlightbackground=BORDER, highlightthickness=1,
                         height=14)
        guard.grid(row=4, column=0, padx=3, pady=(0, 3), sticky="ew")
        make_key(keys, 1, 3, 10, "VOR", 9)
        make_key(keys, 2, 3, 11, "ILS", 10)
        make_key(keys, 3, 3, 12, "GLS", 11)
        make_key(keys, 4, 3, 13, "MLS", 12)
        make_key(keys, 5, 3, 14, "ADF", 13)

        # 右侧：双环旋钮 + ON/OFF 开关
        ctl = tk.Frame(mid_area, bg=PANEL)
        ctl.pack(side="left", padx=(12, 0))

        self.knob = tk.Canvas(ctl, width=170, height=170, bg=PANEL, highlightthickness=0)
        self.knob.pack(side="left")
        self.knob.create_oval(14, 14, 156, 156, fill="#1c2531", outline=BORDER, width=2)
        self.knob.create_oval(38, 38, 132, 132, fill="#232e3c", outline=BORDER, width=2)
        self.knob.create_oval(66, 66, 104, 104, fill="#2d3a4a", outline=BORDER, width=1)
        self.knob_upper_ticks = self.knob.create_line(85, 85, 85, 22, fill=AMBER, width=3,
                                                      capstyle="round", tags="upper")
        self.knob_lower_ticks = self.knob.create_line(85, 85, 85, 46, fill=BLUE, width=3,
                                                      capstyle="round", tags="lower")
        self.knob_d1_deg = 0
        self.knob_d0_deg = 0

        tg = tk.Frame(ctl, bg=PANEL)
        tg.pack(side="left", padx=(8, 0))
        tk.Label(tg, text="ON", bg=PANEL, fg=DIM, font=("Consolas", 8, "bold")).pack()
        self.toggle_canvas = tk.Canvas(tg, width=54, height=86, bg=PANEL,
                                       highlightthickness=0, cursor="hand2")
        self.toggle_canvas.pack()
        self.toggle_canvas.create_rectangle(20, 12, 34, 74, fill="#2a3644", outline=BORDER)
        self.toggle_canvas.create_oval(19, 6, 35, 20, fill="#3a4a5e", outline=BORDER)
        self.toggle_lever = self.toggle_canvas.create_line(27, 48, 27, 14, fill=AMBER,
                                                           width=7, capstyle="round")
        self.toggle_canvas.bind("<Button-1>", lambda _e: self._click_power())
        tk.Label(tg, text="OFF", bg=PANEL, fg=DIM, font=("Consolas", 8, "bold")).pack()

        # 底部状态条
        foot = tk.Frame(shell, bg="#0e141b", highlightbackground=BORDER, highlightthickness=1)
        foot.pack(fill="x", padx=12, pady=(0, 10))
        tk.Label(foot, text="A 外环 MHz    B 内环 kHz", bg="#0e141b", fg=DIM,
                 font=("Segoe UI", 8)).pack(side="left", padx=8, pady=5)
        self.d0_label = tk.Label(foot, text="D0 — ±0", bg="#0e141b", fg=TEXT,
                                 font=("Consolas", 9))
        self.d0_label.pack(side="left", padx=10)
        self.d1_label = tk.Label(foot, text="D1 — ±0", bg="#0e141b", fg=TEXT,
                                 font=("Consolas", 9))
        self.d1_label.pack(side="left", padx=10)
        self.power_label = tk.Label(foot, text="—", bg="#0e141b", fg=TEXT,
                                    font=("Segoe UI", 9))
        self.power_label.pack(side="right", padx=10)

    def _card(self, parent, title, hint=""):
        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="x", padx=2, pady=5)
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x", padx=10, pady=(7, 2))
        tk.Label(head, text=title, bg=CARD, fg=TEXT,
                 font=("Segoe UI", 9, "bold")).pack(side="left")
        if hint:
            self._last_hint = tk.Label(head, text=hint, bg=CARD, fg=DIM,
                                       font=("Consolas", 8))
            self._last_hint.pack(side="right")
        else:
            self._last_hint = None
        body = tk.Frame(card, bg=CARD)
        body.pack(fill="x", padx=10, pady=(2, 8))
        return body

    def _build_side(self, parent):
        holder = tk.Frame(parent, bg=BG, width=390)
        holder.pack(side="left", fill="y", padx=(10, 0))
        holder.pack_propagate(False)

        canvas = tk.Canvas(holder, bg=BG, highlightthickness=0, width=380)
        vsb = tk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        inner = tk.Frame(canvas, bg=BG)
        win = canvas.create_window((0, 0), window=inner, anchor="nw", width=372)

        def _on_conf(_e):
            canvas.configure(scrollregion=canvas.bbox("all"))

        inner.bind("<Configure>", _on_conf)

        def _wheel(e):
            canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")

        def _enter(_e):
            canvas.bind_all("<MouseWheel>", _wheel)

        def _leave(_e):
            canvas.unbind_all("<MouseWheel>")

        canvas.bind("<Enter>", _enter)
        canvas.bind("<Leave>", _leave)

        # ---- 指示灯控制 ----
        body = self._card(inner, "指示灯控制 · Report 0x02 / 0x49", "点击可点亮/熄灭")
        grid = tk.Frame(body, bg=CARD)
        grid.pack(fill="x")
        self.led_buttons: list[tk.Button] = []
        for i, code in enumerate(LED_CODES):
            b = tk.Button(grid, text=LED_NAMES[i], width=7, relief="flat",
                          font=("Consolas", 8, "bold"), bg=KEY_BG, fg=TEXT,
                          activebackground="#2a3644", activeforeground=TEXT,
                          command=lambda c=code: self._toggle_led(c), cursor="hand2")
            b.grid(row=i // 7, column=i % 7, padx=2, pady=2, sticky="ew")
            self.led_buttons.append(b)
        for c in range(7):
            grid.grid_columnconfigure(c, weight=1)

        row = tk.Frame(body, bg=CARD)
        row.pack(fill="x", pady=(6, 0))
        tk.Button(row, text="全部点亮", command=lambda: self._set_all_leds(True),
                  bg="#243447", fg=TEXT, relief="flat", font=("Segoe UI", 8),
                  padx=8, pady=2, cursor="hand2").pack(side="left")
        tk.Button(row, text="全部熄灭", command=lambda: self._set_all_leds(False),
                  bg="#243447", fg=TEXT, relief="flat", font=("Segoe UI", 8),
                  padx=8, pady=2, cursor="hand2").pack(side="left", padx=6)
        self.var_mirror = tk.BooleanVar(value=True)
        tk.Checkbutton(row, text="按键→指示灯保持联动", variable=self.var_mirror,
                       command=self._toggle_mirror, bg=CARD, fg=TEXT, selectcolor="#1b2430",
                       activebackground=CARD, activeforeground=TEXT, highlightthickness=0,
                       font=("Segoe UI", 8)).pack(side="left", padx=(4, 0))

        # ---- 显示亮度 ----
        body = self._card(inner, "显示亮度", "0x00 / 0x01 / 0x02")
        self.bright_scales: list[tk.Scale] = []
        self.bright_vals: list[tk.Label] = []
        for ch, name in enumerate(("按键背光", "显示背光", "LED 亮度")):
            r = tk.Frame(body, bg=CARD)
            r.pack(fill="x", pady=1)
            tk.Label(r, text=f"CH{ch}", bg=CARD, fg=DIM,
                     font=("Consolas", 8), width=5, anchor="w").pack(side="left")
            sc = tk.Scale(r, from_=0, to=255, orient="horizontal", showvalue=False,
                          bg=CARD, fg=TEXT, troughcolor="#0b1117", highlightthickness=0,
                          bd=0, sliderrelief="flat", length=200)
            sc.pack(side="left", padx=4)
            sc.bind("<ButtonRelease-1>", lambda _e, c=ch, s=sc: self._set_brightness(c, int(s.get())))
            val = tk.Label(r, text="00", bg=CARD, fg=DIM, font=("Consolas", 8), width=4)
            val.pack(side="left")
            self.bright_scales.append(sc)
            self.bright_vals.append(val)

        # ---- 数码管显示 ----
        body = self._card(inner, "数码管显示", "Report 0xF0 · 分块流")
        form = tk.Frame(body, bg=CARD)
        form.pack(fill="x")
        tk.Label(form, text="ACTIVE", bg=CARD, fg=DIM, font=("Consolas", 8)).grid(
            row=0, column=0, sticky="w", pady=2)
        self.ent_active = tk.Entry(form, bg="#0b1117", fg=TEXT, insertbackground=TEXT,
                                   relief="flat", highlightbackground=BORDER,
                                   highlightcolor=AMBER, highlightthickness=1,
                                   font=("Consolas", 10), width=12)
        self.ent_active.insert(0, "118.000")
        self.ent_active.grid(row=0, column=1, padx=(8, 0), pady=2, sticky="ew")
        tk.Label(form, text="STBY/CRS", bg=CARD, fg=DIM, font=("Consolas", 8)).grid(
            row=1, column=0, sticky="w", pady=2)
        self.ent_stby = tk.Entry(form, bg="#0b1117", fg=TEXT, insertbackground=TEXT,
                                 relief="flat", highlightbackground=BORDER,
                                 highlightcolor=AMBER, highlightthickness=1,
                                 font=("Consolas", 10), width=12)
        self.ent_stby.insert(0, "121.500")
        self.ent_stby.grid(row=1, column=1, padx=(8, 0), pady=2, sticky="ew")
        form.grid_columnconfigure(1, weight=1)

        row = tk.Frame(body, bg=CARD)
        row.pack(fill="x", pady=(6, 2))
        tk.Button(row, text="发送到数码管", command=self._send_display,
                  bg="#2b6cb0", fg="white", activebackground="#3b82f6",
                  activeforeground="white", relief="flat",
                  font=("Segoe UI", 8, "bold"), padx=8, pady=2,
                  cursor="hand2").pack(side="left")
        tk.Button(row, text="TRANSFER", command=self._transfer_display,
                  bg="#243447", fg=TEXT, relief="flat", font=("Segoe UI", 8),
                  padx=8, pady=2, cursor="hand2").pack(side="left", padx=4)
        tk.Button(row, text="清空", command=self._clear_display,
                  bg="#243447", fg=TEXT, relief="flat", font=("Segoe UI", 8),
                  padx=8, pady=2, cursor="hand2").pack(side="left")
        self.var_link = tk.BooleanVar(value=False)
        tk.Checkbutton(row, text="编码器→数码管联动", variable=self.var_link,
                       command=self._toggle_link, bg=CARD, fg=TEXT, selectcolor="#1b2430",
                       activebackground=CARD, activeforeground=TEXT, highlightthickness=0,
                       font=("Segoe UI", 8)).pack(side="left", padx=(4, 0))
        self.disp_echo = tk.Label(body, text="—", bg=CARD, fg=DIM,
                                  font=("Consolas", 8), anchor="w")
        self.disp_echo.pack(fill="x", pady=(2, 0))

        # ---- 21 Button 位图 ----
        body = self._card(inner, "21 Button 位图", "Report 0x01 · b1–b3")
        bits = tk.Frame(body, bg=CARD)
        bits.pack(fill="x")
        self.bit_labels: list[tk.Label] = []
        for i, name in enumerate(BUTTON_NAMES):
            short = name[:5] if len(name) > 6 else name
            lbl = tk.Label(bits, text=f"{i + 1} {short}", bg=KEY_BG, fg=DIM,
                           font=("Consolas", 7), width=9, pady=1)
            lbl.grid(row=i // 7, column=i % 7, padx=1, pady=1, sticky="ew")
            self.bit_labels.append(lbl)
        for c in range(7):
            bits.grid_columnconfigure(c, weight=1)

        # ---- 安全查询 ----
        body = self._card(inner, "安全查询", "仅查询类命令")
        qrow = tk.Frame(body, bg=CARD)
        qrow.pack(fill="x")
        for text, key in (("硬件信息", "hw"), ("固件信息", "fw"), ("序列号", "sn"),
                          ("工作模式", "mode"), ("心跳", "heartbeat")):
            tk.Button(qrow, text=text, command=lambda k=key: self._do_query(k),
                      bg="#243447", fg=TEXT, relief="flat", font=("Segoe UI", 8),
                      padx=6, pady=2, cursor="hand2").pack(side="left", padx=2)
        self.query_out = tk.Label(body, text="—", bg="#0b1117", fg=TEXT,
                                  font=("Consolas", 8), anchor="w", justify="left",
                                  wraplength=340, padx=6, pady=4)
        self.query_out.pack(fill="x", pady=(6, 0))

        # ---- 原始输入帧 ----
        body = self._card(inner, "原始输入帧", "0 帧")
        self.frame_count_label = self._last_hint
        self.frame_log = tk.Label(body, text="", bg="#0b1117", fg=TEXT,
                                  font=("Consolas", 8), anchor="w", justify="left",
                                  padx=6, pady=4)
        self.frame_log.pack(fill="x")

    def _build_statusbar(self):
        bar = tk.Frame(self.root, bg=PANEL, height=26)
        bar.pack(fill="x", side="bottom")
        bar.pack_propagate(False)
        self.status_label = tk.Label(bar, text="就绪", bg=PANEL, fg=DIM,
                                     font=("Segoe UI", 8), anchor="w")
        self.status_label.pack(side="left", padx=12)

    # ---------------- 日志 ----------------

    def _log(self, msg: str):
        self.status_label.configure(text=f"{time.strftime('%H:%M:%S')}  {msg}")

    def _set_error(self, msg: str | None):
        self.error = msg
        if msg:
            self.err_banner.configure(text=msg)
            if not self.err_banner.winfo_manager():
                self.err_banner.pack(fill="x", side="top", before=self.main_frame)
        else:
            self.err_banner.pack_forget()

    # ---------------- 连接 / 断开 ----------------

    def _auto_connect(self):
        self.connect()

    def connect(self):
        if self.running:
            self._log("已处于连接状态")
            return
        try:
            path, pid, mode, in_len, out_len = find_rmp_interface()
            hid = RmpHid(path, in_len, out_len)
        except Exception as exc:
            self._set_error(f"连接失败：{exc}")
            self._log(f"连接失败：{exc}")
            return

        self._stopping.clear()
        self.hid = hid
        self.pid = pid
        self.mode = mode
        self.connected = True
        self.running = True
        self.prev_buttons = [False] * 21
        self.buttons = [False] * 21
        self.frame_count = 0
        self.last_frame = ""
        self.d0 = 0
        self.d1 = 0
        self.d0_delta = 0
        self.d1_delta = 0
        self.on_off = "—"
        self.on_off_ui = ""
        self.disp_sent_active = ""
        self.disp_sent_standby = ""
        self.disp_seq = 0
        self.stby_khz = freq_to_khz(self.disp_standby) or 121500
        self._fps_t = time.monotonic()
        self._fps_n = 0
        self._last_good = time.monotonic()
        self._last_hex = ""
        self._frame_history.clear()
        self._set_error(None)

        # 连接后用当前频率文本先初始化一次数码管
        if self.disp_active or self.disp_standby:
            if self._display_show(self.disp_active, self.disp_standby):
                self.disp_sent_active = self.disp_active
                self.disp_sent_standby = self.disp_standby

        self._reader = threading.Thread(target=self._reader_loop, args=(hid,),
                                        name="RMP HID reader", daemon=True)
        self._reader.start()
        self._log(f"已连接 PID 0x{pid:04X} ({mode})")
        self._dirty = True
        self._render()

    def disconnect(self):
        self._stopping.set()
        self.running = False
        self.connected = False
        self.mode = "DISCONNECTED"
        self.fps = 0.0
        if self.hid is not None:
            try:
                self.hid.close()
            except Exception:
                pass
            self.hid = None
        self._log("已断开")
        self._dirty = True
        self._render()

    def _reader_loop(self, hid: RmpHid):
        while not self._stopping.is_set():
            try:
                data = hid.read(200)
            except Exception as exc:
                if not self._stopping.is_set():
                    self._ui_q.put(("lost", str(exc)))
                return
            if self._stopping.is_set():
                return
            if not data:
                if time.monotonic() - self._last_good > 3.0:
                    self._ui_q.put(("lost", "设备已断开，请重新连接 USB 后点击「连接设备」"))
                    return
                continue
            if data[0] == 0x01:
                self._last_good = time.monotonic()
                self._ui_q.put(("frame", data))
            elif data[0] == 0x02:
                self._resp_q.put(data)

    # ---------------- 消息泵与帧处理 ----------------

    def _pump(self):
        try:
            for _ in range(400):
                try:
                    kind, payload = self._ui_q.get_nowait()
                except queue.Empty:
                    break
                if kind == "frame":
                    if self.running:
                        self._handle_frame(payload)
                elif kind == "lost":
                    self._handle_lost(payload)
        except Exception as exc:  # 防止异常打断 after 循环
            self._log(f"内部错误：{exc}")

        now = time.monotonic()
        if self._dirty or now - self._last_render >= 0.1:
            self._render()
        self.root.after(30, self._pump)

    def _handle_lost(self, msg: str):
        if not self.running:
            return
        self.running = False
        self.connected = False
        self.mode = "DISCONNECTED"
        self.fps = 0.0
        self._set_error(msg)
        if self.hid is not None:
            try:
                self.hid.close()
            except Exception:
                pass
            self.hid = None
        self._log(msg)
        self._dirty = True

    def _handle_frame(self, raw: bytes):
        if len(raw) < 14:
            return
        buttons = [bool((raw[1 + i // 8] >> (i % 8)) & 1) for i in range(21)]
        d0 = raw[10] | (raw[11] << 8)
        d1 = raw[12] | (raw[13] << 8)
        prev = self.prev_buttons

        if self.frame_count > 0:
            delta0 = d0 - self.d0
            delta1 = d1 - self.d1
        else:
            delta0 = 0
            delta1 = 0
        changed = (buttons != prev) or delta0 != 0 or delta1 != 0

        self.frame_count += 1
        self.last_frame = " ".join(f"{b:02X}" for b in raw[:24])
        self.buttons = buttons
        self.d0 = d0
        self.d1 = d1
        self.d0_delta = delta0
        self.d1_delta = delta1

        # ON/OFF 钮子开关：过滤 ~90ms 全 0 过渡态
        if buttons[19] or buttons[20]:
            real = "OFF (B)" if buttons[20] else "ON (A)"
            self.on_off = real
            self.on_off_ui = real
        elif not buttons[19] and not buttons[20] and self.on_off_ui:
            self.on_off = self.on_off_ui

        try:
            need_display = False
            if self.display_link:
                transfer_edge = ((buttons[0] and not prev[0])
                                 or (buttons[18] and not prev[18]))
                if transfer_edge:
                    self.disp_active, self.disp_standby = self.disp_standby, self.disp_active
                    self.stby_khz = freq_to_khz(self.disp_standby) or self.stby_khz
                    need_display = True

            if self.display_link:
                lower_cw = int(buttons[15] and not prev[15]) - int(buttons[14] and not prev[14])
                upper_cw = int(buttons[17] and not prev[17]) - int(buttons[16] and not prev[16])
                if lower_cw or upper_cw:
                    self.stby_khz += lower_cw * 25 + upper_cw * 1000
                    self.disp_standby = khz_to_freq(self.stby_khz)
                    need_display = True

            if need_display:
                active, standby = self.disp_active, self.disp_standby
                if self._display_show(active, standby):
                    self.disp_sent_active = active
                    self.disp_sent_standby = standby

            # LED 镜像联动（按下保持）
            if self.mirror_leds and self.hid is not None:
                for led_idx, btn_no in LED_BUTTON_PAIRS:
                    pressed = buttons[btn_no - 1]
                    if pressed and not prev[btn_no - 1]:
                        new_val = not self.leds[led_idx]
                        if self._write_led(LED_CODES[led_idx], 0x01 if new_val else 0x00):
                            self.leds[led_idx] = new_val
        except Exception as exc:
            self._set_error(f"写入失败：{exc}")

        self.prev_buttons = buttons
        self._last_good = time.monotonic()

        self._fps_n += 1
        dt = time.monotonic() - self._fps_t
        if dt >= 1.0:
            self.fps = self._fps_n / dt
            self._fps_n = 0
            self._fps_t = time.monotonic()

        if changed:
            self._dirty = True

    # ---------------- 输出操作 ----------------

    def _require_hid(self) -> RmpHid | None:
        if self.hid is None or not self.running:
            self._set_error("设备未连接")
            return None
        return self.hid

    def _write_led(self, code: int, value: int) -> bool:
        hid = self.hid
        if hid is None:
            return False
        try:
            hid.write(set_led_frame(code, value))
            return True
        except Exception as exc:
            self._set_error(f"LED 写入失败：{exc}")
            return False

    def _display_show(self, active: str, standby: str) -> bool:
        hid = self.hid
        if hid is None:
            return False
        fb = bytearray(40)
        fb[4:10] = text_to_glyphs(standby, 6)
        fb[10:16] = text_to_glyphs(active, 6)
        try:
            hid.write(display_reset_packet())
            self.disp_seq = 0
            ts = int(time.time() * 1000) & 0xFFFFFFFF
            stream = (stream_message(0x02, ts, bytes(fb))
                      + stream_message(0x03, ts, b""))
            first = min(len(stream), 56)
            seq = self._next_seq()
            hid.write(display_report(seq, stream[:first]))
            if len(stream) > first:
                seq = self._next_seq()
                hid.write(display_report(seq, stream[first:]))
            return True
        except Exception as exc:
            self._set_error(f"数码管写入失败：{exc}")
            return False

    def _next_seq(self) -> int:
        self.disp_seq = 1 if self.disp_seq >= 255 else self.disp_seq + 1
        return self.disp_seq

    def _toggle_led(self, code: int):
        idx = LED_CODES.index(code)
        on = not self.leds[idx]
        if self._write_led(code, 0x01 if on else 0x00):
            self.leds[idx] = on
            self._log(f"LED 0x{code:02X} ({LED_NAMES[idx]}) = {'亮' if on else '灭'}")
            self._dirty = True

    def _set_all_leds(self, on: bool):
        if self._require_hid() is None:
            return
        ok = True
        for code in LED_CODES:
            ok = self._write_led(code, 0x01 if on else 0x00) and ok
        if ok:
            self.leds = [on] * 14
            self._log("全部指示灯已点亮" if on else "全部指示灯已熄灭")
            self._dirty = True

    def _toggle_mirror(self):
        self.mirror_leds = bool(self.var_mirror.get())
        self._log(f"按键→指示灯联动：{'开启' if self.mirror_leds else '关闭'}")

    def _set_brightness(self, ch: int, value: int):
        if self._require_hid() is None:
            return
        value = max(0, min(255, value))
        if self._write_led(ch, value):
            self.brightness[ch] = value
            self._log(f"亮度通道 0x{ch:02X} = 0x{value:02X}")
            self._dirty = True

    def _send_display(self):
        if self._require_hid() is None:
            return
        active = self.ent_active.get().strip()
        standby = self.ent_stby.get().strip()
        if self._display_show(active, standby):
            self.disp_active = active
            self.disp_standby = standby
            self.disp_sent_active = active
            self.disp_sent_standby = standby
            k = freq_to_khz(standby)
            if k is not None:
                self.stby_khz = k
            self._log(f"已写入数码管 ACTIVE={active} STBY={standby}")
            self._dirty = True

    def _transfer_display(self):
        if self._require_hid() is None:
            return
        old_active, old_standby = self.disp_active, self.disp_standby
        self.disp_active, self.disp_standby = old_standby, old_active
        self.stby_khz = freq_to_khz(self.disp_standby) or self.stby_khz
        if self._display_show(self.disp_active, self.disp_standby):
            self.disp_sent_active = self.disp_active
            self.disp_sent_standby = self.disp_standby
            self._log("已 TRANSFER：ACTIVE / STBY 互换")
            self._dirty = True

    def _clear_display(self):
        self.ent_active.delete(0, "end")
        self.ent_stby.delete(0, "end")
        if self._require_hid() is None:
            return
        if self._display_show("", ""):
            self.disp_active = ""
            self.disp_standby = ""
            self.disp_sent_active = ""
            self.disp_sent_standby = ""
            self._log("数码管已清空")
            self._dirty = True

    def _toggle_link(self):
        self.display_link = bool(self.var_link.get())
        self._log(f"编码器→数码管联动：{'开启' if self.display_link else '关闭'}")

    def _click_power(self):
        on = not self.on_off.startswith("OFF")
        label = "ON (A)" if on else "OFF (B)"
        self.on_off_ui = label
        self.on_off = label
        self._log(f"ON/OFF 开关 = {label}")
        self._dirty = True

    def _do_query(self, cmd: str):
        if self._require_hid() is None:
            return
        length, code = QUERY_CMDS[cmd]
        try:
            self.hid.write(wctrl_frame(length, code, b""))
        except Exception as exc:
            self._set_error(f"查询发送失败：{exc}")
            return
        deadline = time.monotonic() + 0.35
        resp = None
        while time.monotonic() < deadline:
            try:
                resp = self._resp_q.get(timeout=0.02)
                break
            except queue.Empty:
                pass
        text = " ".join(f"{b:02X}" for b in resp) if resp else "（无回包）"
        self.query_out.configure(text=f"> {cmd}\n{text}")
        self._log(f"查询 {cmd} 完成")

    # ---------------- 渲染 ----------------

    def _render(self):
        self._last_render = time.monotonic()
        self._dirty = False

        # 工具栏
        color = GREEN if self.connected else "#4a5563"
        if self.connected and self.mode == "BOOT":
            color = AMBER
        self.conn_dot.delete("all")
        self.conn_dot.create_oval(2, 2, 12, 12, fill=color, outline="")
        self.conn_text.configure(text="已连接" if self.connected else "未连接")
        if self.connected:
            self.mode_label.configure(text=self.mode)
            if not self.mode_label.winfo_manager():
                self.mode_label.pack(side="left", padx=(0, 10))
        else:
            self.mode_label.pack_forget()
        self.pid_label.configure(text=f"PID 0x{self.pid:X}" if self.pid else "")
        self.fps_label.configure(text=f"{self.fps:.0f} Hz" if self.fps else "")
        if self.connected:
            if self.btn_connect.winfo_manager():
                self.btn_connect.pack_forget()
            if not self.btn_disconnect.winfo_manager():
                self.btn_disconnect.pack(side="left")
        else:
            if self.btn_disconnect.winfo_manager():
                self.btn_disconnect.pack_forget()
            if not self.btn_connect.winfo_manager():
                self.btn_connect.pack(side="left")

        # 数码管窗口
        act = self.disp_sent_active or (
            str(self.d0).zfill(3) if self.connected else "118.000")
        stby = self.disp_sent_standby or (
            str(self.d1).zfill(3) if self.connected else "121.500")
        self.disp_active_lbl.configure(text=act)
        self.disp_stby_lbl.configure(text=stby)

        focus = self.root.focus_get()
        if focus not in (self.ent_active, self.ent_stby):
            if self.ent_active.get() != self.disp_active:
                self.ent_active.delete(0, "end")
                self.ent_active.insert(0, self.disp_active)
            if self.ent_stby.get() != self.disp_standby:
                self.ent_stby.delete(0, "end")
                self.ent_stby.insert(0, self.disp_standby)

        if self.disp_sent_active or self.disp_sent_standby:
            self.disp_echo.configure(
                text=f"已写入 ACTIVE={self.disp_sent_active or '(空)'} · "
                     f"STBY={self.disp_sent_standby or '(空)'}")
        else:
            self.disp_echo.configure(text="—")

        # 底部
        if self.connected:
            self.d0_label.configure(text=f"D0 {self.d0} {fmt_delta(self.d0_delta)}")
            self.d1_label.configure(text=f"D1 {self.d1} {fmt_delta(self.d1_delta)}")
        else:
            self.d0_label.configure(text="D0 — ±0")
            self.d1_label.configure(text="D1 — ±0")
        self.power_label.configure(
            text=self.on_off if self.connected else (self.on_off_ui or "—"))

        # 按键高亮 / 指示灯
        for btn_no, w in self.key_widgets.items():
            pressed = self.buttons[btn_no - 1] if self.connected else False
            bg = KEY_BG_PRESSED if pressed else KEY_BG
            w["frame"].configure(bg=bg)
            w["lamp"].configure(bg=bg)
            w["label"].configure(bg=bg)
            led_idx = w["led_idx"]
            lit = bool(led_idx is not None and self.leds[led_idx])
            w["lamp"].itemconfigure(1, fill=LAMP_ON if lit else LAMP_OFF)

        # SEL 灯
        self.sel_lamp.itemconfigure(self._sel_dot, fill=LAMP_ON if self.leds[0] else LAMP_OFF)

        # 旋钮指针
        upper_deg = (self.d1 * 4) % 360 if self.connected else 0
        lower_deg = (self.d0 * 8) % 360 if self.connected else 0
        if upper_deg != self.knob_d1_deg:
            self.knob_d1_deg = upper_deg
            self._rotate_knob_line(self.knob_upper_ticks, 85, 85, 63, upper_deg)
        if lower_deg != self.knob_d0_deg:
            self.knob_d0_deg = lower_deg
            self._rotate_knob_line(self.knob_lower_ticks, 85, 85, 39, lower_deg)

        # ON/OFF 开关拨杆
        is_off = self.on_off.startswith("OFF")
        self.toggle_canvas.coords(self.toggle_lever, 27, 48, 27, 68 if is_off else 16)

        # 指示灯按钮
        for i, b in enumerate(self.led_buttons):
            if self.leds[i]:
                b.configure(bg=AMBER, fg="#11161c", activebackground="#ffd08a")
            else:
                b.configure(bg=KEY_BG, fg=TEXT, activebackground="#2a3644")

        # 亮度
        for ch, sc in enumerate(self.bright_scales):
            v = self.brightness[ch]
            if int(float(sc.get())) != v:
                sc.set(v)
            self.bright_vals[ch].configure(text=f"{v:02X}")

        # 位图
        for i, lbl in enumerate(self.bit_labels):
            on = self.buttons[i] if self.connected else False
            if on:
                lbl.configure(bg=AMBER, fg="#11161c")
            else:
                lbl.configure(bg=KEY_BG, fg=DIM)

        # 原始帧日志（仅变化帧，最多 10 条）
        if self.last_frame and self.last_frame != self._last_hex:
            self._last_hex = self.last_frame
            self._frame_history.insert(0, self.last_frame)
            del self._frame_history[10:]
            self.frame_log.configure(text="\n".join(self._frame_history))
        self.frame_count_label.configure(text=f"{self.frame_count} 帧")

        self.var_mirror.set(self.mirror_leds)
        self.var_link.set(self.display_link)

    def _rotate_knob_line(self, item, cx, cy, radius, deg):
        import math
        rad = math.radians(deg - 90)
        x = cx + radius * math.cos(rad)
        y = cy + radius * math.sin(rad)
        self.knob.coords(item, cx, cy, x, y)

    # ---------------- 关闭 ----------------

    def _on_close(self):
        self._stopping.set()
        if self.hid is not None:
            try:
                self.hid.close()
            except Exception:
                pass
            self.hid = None
        self.root.destroy()


def main():
    root = tk.Tk()
    RmpApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
