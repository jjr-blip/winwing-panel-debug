"""Fixed, opt-in AGP AUTOBRK LO lamp test for one connected device.

Default invocation only prints the proposed HID report. ``--execute`` sends
one LED-on report, waits one second, and always attempts an LED-off report in
``finally``. This is an unverified third-party protocol, not a firmware tool.
The script never sends feature reports or arbitrary caller-provided bytes.
"""

from __future__ import annotations

import argparse
import ctypes as C
from ctypes import wintypes as W
import sys
import time

from agp_input_monitor import (
    FILE_FLAG_OVERLAPPED,
    FILE_SHARE_READ,
    FILE_SHARE_WRITE,
    HIDD_ATTRIBUTES,
    INVALID_HANDLE_VALUE,
    OPEN_EXISTING,
    OVERLAPPED,
    PID,
    VID,
    find_agp_interface,
    win32_functions,
)


EXPECTED_PRODUCT = "WINWING AGP"
EXPECTED_OUTPUT_LEN = 64
LED_ID = 14  # AUTOBRK_LO_ON in the third-party AGP design document.
GENERIC_WRITE = 0x40000000
ERROR_IO_PENDING = 997
ERROR_OPERATION_ABORTED = 995
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
WRITE_TIMEOUT_MS = 1000
CANCEL_WAIT_MS = 2000

# Keep any timed-out overlapped I/O storage alive until the process exits.
_pending_buffers: list[tuple[object, ...]] = []


def make_led_report(value: int) -> bytes:
    if value not in (0, 1):
        raise ValueError("Only off=0 or on=1 is permitted")
    payload = bytes((
        0x02, 0x80, 0xBB, 0x00, 0x00, 0x03, 0x49,
        LED_ID, value, 0, 0, 0, 0, 0,
    ))
    return payload.ljust(EXPECTED_OUTPUT_LEN, b"\0")


def verify_agp(path: str, hid, kernel) -> None:
    hid.HidD_GetProductString.argtypes = [C.c_void_p, C.c_void_p, W.ULONG]
    hid.HidD_GetProductString.restype = W.BOOL
    handle = kernel.CreateFileW(
        path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None
    )
    if handle == INVALID_HANDLE_VALUE:
        raise OSError(C.get_last_error(), "Cannot open AGP metadata handle")
    try:
        attrs = HIDD_ATTRIBUTES()
        attrs.Size = C.sizeof(attrs)
        if not hid.HidD_GetAttributes(handle, C.byref(attrs)):
            raise OSError(C.get_last_error(), "Cannot read AGP VID/PID")
        if (attrs.VendorID, attrs.ProductID) != (VID, PID):
            raise RuntimeError("Connected HID does not match VID_4098/PID_BB80")

        product = C.create_unicode_buffer(256)
        if not hid.HidD_GetProductString(
            handle, product, C.sizeof(product)
        ):
            raise OSError(C.get_last_error(), "Cannot read AGP product string")
        if product.value.strip().casefold() != EXPECTED_PRODUCT.casefold():
            raise RuntimeError(f"Unexpected HID product: {product.value!r}")

        preparsed = C.c_void_p()
        if not hid.HidD_GetPreparsedData(handle, C.byref(preparsed)):
            raise OSError(C.get_last_error(), "Cannot read AGP HID descriptor")
        try:
            caps = C.create_string_buffer(256)
            status = hid.HidP_GetCaps(preparsed, caps)
            if status != 0x00110000:
                raise RuntimeError(f"HidP_GetCaps returned 0x{status:08X}")
            output_len = C.c_ushort.from_buffer_copy(caps.raw[6:8]).value
            if output_len != EXPECTED_OUTPUT_LEN:
                raise RuntimeError(
                    f"Unexpected AGP output report length: {output_len}"
                )
        finally:
            hid.HidD_FreePreparsedData(preparsed)
    finally:
        kernel.CloseHandle(handle)


def configure_write(kernel) -> None:
    kernel.WriteFile.argtypes = [
        C.c_void_p, C.c_void_p, W.DWORD,
        C.POINTER(W.DWORD), C.POINTER(OVERLAPPED),
    ]
    kernel.WriteFile.restype = W.BOOL


def bounded_write(kernel, handle, report: bytes) -> None:
    """Send one fixed-size output report with overlapped I/O and a deadline."""
    if len(report) != EXPECTED_OUTPUT_LEN:
        raise ValueError("AGP output report must be 64 bytes")
    event = kernel.CreateEventW(None, True, False, None)
    if not event:
        raise OSError(C.get_last_error(), "Cannot create HID write event")
    ov = OVERLAPPED()
    ov.hEvent = event
    buffer = C.create_string_buffer(report, len(report))
    count = W.DWORD()
    try:
        ready = kernel.WriteFile(
            handle, buffer, len(report), C.byref(count), C.byref(ov)
        )
        if not ready:
            error = C.get_last_error()
            if error != ERROR_IO_PENDING:
                raise OSError(error, "AGP HID WriteFile failed")
            wait = kernel.WaitForSingleObject(event, WRITE_TIMEOUT_MS)
            if wait == WAIT_TIMEOUT:
                kernel.CancelIoEx(handle, C.byref(ov))
                canceled = kernel.WaitForSingleObject(event, CANCEL_WAIT_MS)
                if canceled != WAIT_OBJECT_0:
                    _pending_buffers.append((buffer, ov, event, handle))
                    raise TimeoutError("AGP HID write did not complete or cancel")
                # Complete the cancellation before the buffer can be released.
                kernel.GetOverlappedResult(
                    handle, C.byref(ov), C.byref(count), False
                )
                raise TimeoutError("AGP HID write timed out and was canceled")
            if wait != WAIT_OBJECT_0:
                raise OSError(C.get_last_error(), "AGP HID write wait failed")
            if not kernel.GetOverlappedResult(
                handle, C.byref(ov), C.byref(count), False
            ):
                error = C.get_last_error()
                if error == ERROR_OPERATION_ABORTED:
                    raise TimeoutError("AGP HID write was canceled")
                raise OSError(error, "AGP HID write completion failed")
        if count.value != EXPECTED_OUTPUT_LEN:
            raise RuntimeError(f"Short AGP output write: {count.value} bytes")
    finally:
        if not any(item[2] == event for item in _pending_buffers):
            kernel.CloseHandle(event)


def run_test(path: str, kernel) -> None:
    configure_write(kernel)
    handle = kernel.CreateFileW(
        path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
        None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None,
    )
    if handle == INVALID_HANDLE_VALUE:
        raise OSError(C.get_last_error(), "Cannot open AGP HID output handle")
    try:
        try:
            bounded_write(kernel, handle, make_led_report(1))
            print("AUTOBRK LO ON report sent; waiting one second", flush=True)
            time.sleep(1.0)
        finally:
            # Even if the on write or sleep fails, send a single off report.
            bounded_write(kernel, handle, make_led_report(0))
            print("AUTOBRK LO OFF report sent", flush=True)
    finally:
        kernel.CloseHandle(handle)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute", action="store_true",
        help="Actually send the fixed LED 14 on/off test (default: preview only)",
    )
    args = parser.parse_args()
    on_report = make_led_report(1)
    off_report = make_led_report(0)
    print(f"Target: {EXPECTED_PRODUCT} VID_{VID:04X}&PID_{PID:04X}")
    print(f"LED: AUTOBRK_LO_ON (ID {LED_ID}), 1 second on, then off")
    print(f"ON packet (64 bytes):  {on_report.hex(' ')}")
    print(f"OFF packet (64 bytes): {off_report.hex(' ')}")
    if not args.execute:
        print("Preview only. No device access or output was performed.")
        return 0
    try:
        hid, setup, kernel = win32_functions()
        path, _ = find_agp_interface(hid, setup, kernel)
        verify_agp(path, hid, kernel)
        run_test(path, kernel)
    except (OSError, RuntimeError, TimeoutError) as exc:
        print(f"AGP LED test failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
