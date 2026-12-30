"""Read-only HID input monitor for the WINWING AGP (VID 4098, PID BB80).

Opens one HID input handle, saves the first report and later reports whose
non-ignored bytes change, and exits after the requested duration. Each saved
record retains the complete report. It never opens a write handle or sends
output/feature reports to the device.
"""

from __future__ import annotations

import argparse
import ctypes as C
from ctypes import wintypes as W
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time


VID = 0x4098
PID = 0xBB80
DIGCF_PRESENT = 0x02
DIGCF_DEVICEINTERFACE = 0x10
FILE_SHARE_READ = 0x01
FILE_SHARE_WRITE = 0x02
OPEN_EXISTING = 3
GENERIC_READ = 0x80000000
FILE_FLAG_OVERLAPPED = 0x40000000
ERROR_IO_PENDING = 997
ERROR_OPERATION_ABORTED = 995
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
INVALID_HANDLE_VALUE = C.c_void_p(-1).value


class GUID(C.Structure):
    _fields_ = [
        ("Data1", W.DWORD),
        ("Data2", W.WORD),
        ("Data3", W.WORD),
        ("Data4", W.BYTE * 8),
    ]


class SP_DEVICE_INTERFACE_DATA(C.Structure):
    _fields_ = [
        ("cbSize", W.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", W.DWORD),
        ("Reserved", C.c_void_p),
    ]


class HIDD_ATTRIBUTES(C.Structure):
    _fields_ = [
        ("Size", W.ULONG),
        ("VendorID", W.USHORT),
        ("ProductID", W.USHORT),
        ("VersionNumber", W.USHORT),
    ]


class OVERLAPPED(C.Structure):
    _fields_ = [
        ("Internal", C.c_void_p),
        ("InternalHigh", C.c_void_p),
        ("Offset", W.DWORD),
        ("OffsetHigh", W.DWORD),
        ("hEvent", W.HANDLE),
    ]


def win32_functions():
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
    hid.HidP_GetCaps.argtypes = [C.c_void_p, C.c_void_p]
    hid.HidP_GetCaps.restype = W.ULONG

    setup.SetupDiGetClassDevsW.argtypes = [
        C.POINTER(GUID), W.LPCWSTR, W.HWND, W.DWORD
    ]
    setup.SetupDiGetClassDevsW.restype = C.c_void_p
    setup.SetupDiEnumDeviceInterfaces.argtypes = [
        C.c_void_p, C.c_void_p, C.POINTER(GUID), W.DWORD,
        C.POINTER(SP_DEVICE_INTERFACE_DATA),
    ]
    setup.SetupDiEnumDeviceInterfaces.restype = W.BOOL
    setup.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        C.c_void_p, C.POINTER(SP_DEVICE_INTERFACE_DATA), C.c_void_p,
        W.DWORD, C.POINTER(W.DWORD), C.c_void_p,
    ]
    setup.SetupDiGetDeviceInterfaceDetailW.restype = W.BOOL
    setup.SetupDiDestroyDeviceInfoList.argtypes = [C.c_void_p]
    setup.SetupDiDestroyDeviceInfoList.restype = W.BOOL

    kernel.CreateFileW.argtypes = [
        W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE,
    ]
    kernel.CreateFileW.restype = C.c_void_p
    kernel.CloseHandle.argtypes = [C.c_void_p]
    kernel.CloseHandle.restype = W.BOOL
    kernel.CreateEventW.argtypes = [C.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR]
    kernel.CreateEventW.restype = C.c_void_p
    kernel.ResetEvent.argtypes = [C.c_void_p]
    kernel.ResetEvent.restype = W.BOOL
    kernel.ReadFile.argtypes = [
        C.c_void_p, C.c_void_p, W.DWORD, C.POINTER(W.DWORD),
        C.POINTER(OVERLAPPED),
    ]
    kernel.ReadFile.restype = W.BOOL
    kernel.WaitForSingleObject.argtypes = [C.c_void_p, W.DWORD]
    kernel.WaitForSingleObject.restype = W.DWORD
    kernel.GetOverlappedResult.argtypes = [
        C.c_void_p, C.POINTER(OVERLAPPED), C.POINTER(W.DWORD), W.BOOL,
    ]
    kernel.GetOverlappedResult.restype = W.BOOL
    kernel.CancelIoEx.argtypes = [C.c_void_p, C.POINTER(OVERLAPPED)]
    kernel.CancelIoEx.restype = W.BOOL
    return hid, setup, kernel


def find_agp_interface(hid, setup, kernel) -> tuple[str, int]:
    guid = GUID()
    hid.HidD_GetHidGuid(C.byref(guid))
    info = setup.SetupDiGetClassDevsW(
        C.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if info == INVALID_HANDLE_VALUE:
        raise OSError(C.get_last_error(), "Cannot list HID interfaces")
    try:
        index = 0
        while True:
            data = SP_DEVICE_INTERFACE_DATA()
            data.cbSize = C.sizeof(data)
            if not setup.SetupDiEnumDeviceInterfaces(
                info, None, C.byref(guid), index, C.byref(data)
            ):
                error = C.get_last_error()
                if error == 259:
                    break
                raise OSError(error, "Cannot enumerate HID interface")
            index += 1
            required = W.DWORD()
            setup.SetupDiGetDeviceInterfaceDetailW(
                info, C.byref(data), None, 0, C.byref(required), None
            )
            if required.value < 8:
                continue
            detail = C.create_string_buffer(required.value)
            C.cast(detail, C.POINTER(W.DWORD)).contents.value = 8
            if not setup.SetupDiGetDeviceInterfaceDetailW(
                info, C.byref(data), detail, required.value,
                C.byref(required), None,
            ):
                continue
            path = C.wstring_at(C.addressof(detail) + 4).split("\0", 1)[0]
            if not path.lower().startswith("\\\\?\\hid#"):
                continue
            if f"vid_{VID:04x}&pid_{PID:04x}" not in path.lower():
                continue

            meta = kernel.CreateFileW(
                path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE,
                None, OPEN_EXISTING, 0, None,
            )
            if meta == INVALID_HANDLE_VALUE:
                continue
            try:
                attrs = HIDD_ATTRIBUTES()
                attrs.Size = C.sizeof(attrs)
                if not hid.HidD_GetAttributes(meta, C.byref(attrs)):
                    continue
                if (attrs.VendorID, attrs.ProductID) != (VID, PID):
                    continue
                preparsed = C.c_void_p()
                if not hid.HidD_GetPreparsedData(meta, C.byref(preparsed)):
                    continue
                try:
                    caps = C.create_string_buffer(256)
                    status = hid.HidP_GetCaps(preparsed, caps)
                    if status != 0x00110000:
                        continue
                    input_len = C.c_ushort.from_buffer_copy(caps.raw[4:6]).value
                    if input_len:
                        return path, input_len
                finally:
                    hid.HidD_FreePreparsedData(preparsed)
            finally:
                kernel.CloseHandle(meta)
    finally:
        setup.SetupDiDestroyDeviceInfoList(info)
    raise RuntimeError("Connected WINWING AGP HID input interface not found")


def monitor(
    path: str, report_len: int, seconds: float, log_path: Path,
    ignored_offsets: set[int], kernel,
):
    handle = kernel.CreateFileW(
        path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
        None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None,
    )
    if handle == INVALID_HANDLE_VALUE:
        raise OSError(C.get_last_error(), "Cannot open AGP HID input for reading")
    event = kernel.CreateEventW(None, True, False, None)
    if not event:
        kernel.CloseHandle(handle)
        raise OSError(C.get_last_error(), "Cannot create read event")

    total = changes = 0
    previous: bytes | None = None
    started = time.monotonic()
    deadline = started + seconds
    try:
        with log_path.open("x", encoding="utf-8") as log:
            print(f"AGP input open; report length={report_len}; monitoring {seconds:g}s")
            print(f"Ignoring changes at offsets: {sorted(ignored_offsets)}")
            print(f"Change log: {log_path}", flush=True)
            while time.monotonic() < deadline:
                if not kernel.ResetEvent(event):
                    raise OSError(C.get_last_error(), "Cannot reset read event")
                ov = OVERLAPPED()
                ov.hEvent = event
                buffer = C.create_string_buffer(report_len)
                count = W.DWORD()
                ready = kernel.ReadFile(
                    handle, buffer, report_len, C.byref(count), C.byref(ov)
                )
                if not ready:
                    error = C.get_last_error()
                    if error != ERROR_IO_PENDING:
                        raise OSError(error, "AGP HID input read failed")
                    remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
                    wait = kernel.WaitForSingleObject(event, min(1000, remaining_ms))
                    if wait == WAIT_TIMEOUT:
                        kernel.CancelIoEx(handle, C.byref(ov))
                        kernel.WaitForSingleObject(event, 1000)
                        continue
                    if wait != WAIT_OBJECT_0:
                        raise OSError(C.get_last_error(), "AGP read event failed")
                    if not kernel.GetOverlappedResult(
                        handle, C.byref(ov), C.byref(count), False
                    ):
                        error = C.get_last_error()
                        if error == ERROR_OPERATION_ABORTED:
                            continue
                        raise OSError(error, "AGP input read completion failed")
                payload = buffer.raw[: count.value]
                if not payload:
                    continue
                total += 1
                if payload == previous:
                    continue
                all_changed_offsets = (
                    [] if previous is None else [
                        i for i, (a, b) in enumerate(zip(previous, payload)) if a != b
                    ]
                )
                previous = payload
                changed_offsets = [
                    i for i in all_changed_offsets if i not in ignored_offsets
                ]
                if total > 1 and not changed_offsets:
                    continue
                changes += 1
                elapsed = round(time.monotonic() - started, 3)
                record = {
                    "time_utc": datetime.now(timezone.utc).isoformat(),
                    "elapsed_s": elapsed,
                    "report_id": payload[0],
                    "bytes": len(payload),
                    "hex": payload.hex(" "),
                    "changed_offsets": changed_offsets,
                    "ignored_changed_offsets": [
                        i for i in all_changed_offsets if i in ignored_offsets
                    ],
                }
                log.write(json.dumps(record, ensure_ascii=False) + "\n")
                log.flush()
                print(
                    f"{elapsed:7.3f}s  change #{changes}  "
                    f"offsets={changed_offsets}  first8={payload[:8].hex(' ')}",
                    flush=True,
                )
    except KeyboardInterrupt:
        print("Stopped by Ctrl+C", file=sys.stderr)
    finally:
        kernel.CloseHandle(event)
        kernel.CloseHandle(handle)
        print(f"Reports read={total}; recorded changes={changes}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--seconds", type=float, default=30,
        help="Capture duration in seconds (default: 30; maximum: 600)",
    )
    parser.add_argument(
        "--log", type=Path,
        help="New JSONL log path (must not already exist)",
    )
    parser.add_argument(
        "--ignore-offsets", default="17,18,19,20",
        help="Comma-separated zero-based offsets whose changes do not trigger a log entry (default: 17,18,19,20)",
    )
    args = parser.parse_args()
    if not 0 < args.seconds <= 600:
        parser.error("--seconds must be greater than 0 and at most 600")
    try:
        ignored_offsets = {
            int(token.strip(), 0)
            for token in args.ignore_offsets.split(",") if token.strip()
        }
    except ValueError:
        parser.error("--ignore-offsets must contain comma-separated integers")
    log_path = args.log or Path(__file__).with_name(
        "agp_input_changes_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".jsonl"
    )
    try:
        hid, setup, kernel = win32_functions()
        path, input_len = find_agp_interface(hid, setup, kernel)
        if any(offset < 0 or offset >= input_len for offset in ignored_offsets):
            parser.error(f"--ignore-offsets values must be in 0..{input_len - 1}")
        monitor(path, input_len, args.seconds, log_path, ignored_offsets, kernel)
    except (OSError, RuntimeError) as exc:
        print(f"AGP monitor error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
