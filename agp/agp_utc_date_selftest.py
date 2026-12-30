"""Preview or briefly show UTC time and date on the WINWING AGP display.

This is a bounded hardware test based on a third-party AGP report description.
By default it only previews packets. With --execute it shows UTC HHMMSS in
the center six display digits, then UTC MMDDYY, then sends a blank frame.
It does not use the simulator, firmware commands, or arbitrary HID payloads.
"""

from __future__ import annotations

import argparse
import ctypes as C
from datetime import datetime, timezone
import sys
import time

from agp_display_selftest import DATA_HEADER, ROW_OFFSETS, make_commit_report
from agp_led_selftest import (
    EXPECTED_OUTPUT_LEN,
    GENERIC_WRITE,
    bounded_write,
    configure_write,
    verify_agp,
)
from agp_input_monitor import (
    FILE_FLAG_OVERLAPPED,
    FILE_SHARE_READ,
    FILE_SHARE_WRITE,
    INVALID_HANDLE_VALUE,
    OPEN_EXISTING,
    find_agp_interface,
    win32_functions,
)


# Segment order A, B, C, D, E, F, G. This encoding remains unverified on the
# current device even though the LED output protocol was separately verified.
DIGIT_SEGMENTS: dict[str, tuple[int, ...]] = {
    "0": (0, 1, 2, 3, 4, 5),
    "1": (1, 2),
    "2": (0, 1, 3, 4, 6),
    "3": (0, 1, 2, 3, 6),
    "4": (1, 2, 5, 6),
    "5": (0, 2, 3, 5, 6),
    "6": (0, 2, 3, 4, 5, 6),
    "7": (0, 1, 2),
    "8": (0, 1, 2, 3, 4, 5, 6),
    "9": (0, 1, 2, 3, 5, 6),
}


def make_center_report(six_digits: str | None) -> bytes:
    """Encode the center six digits (indices 4..9) of the 14-digit display."""
    if six_digits is not None and (len(six_digits) != 6 or not six_digits.isascii() or not six_digits.isdigit()):
        raise ValueError("Center display content must be exactly six ASCII digits")
    report = bytearray(EXPECTED_OUTPUT_LEN)
    report[: len(DATA_HEADER)] = DATA_HEADER
    if six_digits is not None:
        for position, character in enumerate(six_digits, start=4):
            for segment in DIGIT_SEGMENTS[character]:
                offset = ROW_OFFSETS[segment] + position // 8
                report[offset] |= 1 << (position % 8)
    return bytes(report)


def send_display_pair(kernel, handle, report: bytes) -> None:
    bounded_write(kernel, handle, report)
    bounded_write(kernel, handle, make_commit_report())


def run_test(path: str, kernel, hold_seconds: float, utc_now: datetime) -> None:
    configure_write(kernel)
    handle = kernel.CreateFileW(
        path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
        None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None,
    )
    if handle == INVALID_HANDLE_VALUE:
        raise OSError(C.get_last_error(), "Cannot open AGP HID output handle")
    try:
        try:
            time_digits = utc_now.strftime("%H%M%S")
            date_digits = utc_now.strftime("%m%d%y")
            send_display_pair(kernel, handle, make_center_report(time_digits))
            print(f"UTC time displayed: {time_digits} for {hold_seconds:g}s", flush=True)
            time.sleep(hold_seconds)
            send_display_pair(kernel, handle, make_center_report(date_digits))
            print(f"UTC date displayed (MMDDYY): {date_digits} for {hold_seconds:g}s", flush=True)
            time.sleep(hold_seconds)
        finally:
            # Restore the standalone test state. If the first blank packet
            # fails, still attempt the commit packet before closing the handle.
            try:
                bounded_write(kernel, handle, make_center_report(None))
            finally:
                bounded_write(kernel, handle, make_commit_report())
            print("AGP display blank packet pair sent", flush=True)
    finally:
        kernel.CloseHandle(handle)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Write UTC time, date, then blank the AGP display")
    parser.add_argument("--hold-seconds", type=float, default=5.0, help="Seconds per display, 1 to 10 (default: 5)")
    args = parser.parse_args()
    if not 1.0 <= args.hold_seconds <= 10.0:
        parser.error("--hold-seconds must be between 1 and 10")

    utc_now = datetime.now(timezone.utc)
    time_digits = utc_now.strftime("%H%M%S")
    date_digits = utc_now.strftime("%m%d%y")
    print(f"AGP center display: UTC time {time_digits}, then UTC date {date_digits} (MMDDYY)")
    for label, report in (
        ("time data", make_center_report(time_digits)),
        ("date data", make_center_report(date_digits)),
        ("blank data", make_center_report(None)),
        ("commit", make_commit_report()),
    ):
        print(f"{label} ({len(report)} bytes): {report.hex(' ')}")
    if not args.execute:
        print("Preview only. No device access or output was performed.")
        return 0

    try:
        hid, setup, kernel = win32_functions()
        path, _ = find_agp_interface(hid, setup, kernel)
        verify_agp(path, hid, kernel)
        run_test(path, kernel, args.hold_seconds, utc_now)
    except (OSError, RuntimeError, TimeoutError) as exc:
        print(f"AGP UTC/date test failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
