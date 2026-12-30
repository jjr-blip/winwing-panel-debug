"""Preview or briefly show 12:34 in the WINWING AGP ET display.

The ET group occupies digits 10..13 in the 14-digit HID output layout.
By default this script only previews the packets. With --execute it sends
one fixed display data/commit pair, waits eight seconds, then blanks the
display with another data/commit pair in finally. No arbitrary HID payloads
or firmware commands are accepted.
"""

from __future__ import annotations

import argparse
import ctypes as C
import sys
import time

from agp_display_selftest import DATA_HEADER, ROW_OFFSETS, make_commit_report
from agp_utc_date_selftest import DIGIT_SEGMENTS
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


ET_DIGITS = "1234"
ET_START_INDEX = 10
ET_COLON_AFTER_INDEX = 11


def make_et_report(show_digits: bool) -> bytes:
    """Encode fixed ET 12:34 at zero-based digit indices 10..13."""
    report = bytearray(EXPECTED_OUTPUT_LEN)
    report[: len(DATA_HEADER)] = DATA_HEADER
    if show_digits:
        for digit_index, character in enumerate(ET_DIGITS, start=ET_START_INDEX):
            for segment in DIGIT_SEGMENTS[character]:
                offset = ROW_OFFSETS[segment] + digit_index // 8
                report[offset] |= 1 << (digit_index % 8)
        # The reverse-engineered layout uses row 7 as the colon/dot plane.
        # Set the separator after ET's two hour digits. The numbers remain
        # readable if this separator maps differently on this firmware.
        colon_offset = ROW_OFFSETS[7] + ET_COLON_AFTER_INDEX // 8
        report[colon_offset] |= 1 << (ET_COLON_AFTER_INDEX % 8)
    return bytes(report)


def send_pair(kernel, handle, data_report: bytes) -> None:
    bounded_write(kernel, handle, data_report)
    bounded_write(kernel, handle, make_commit_report())


def run_test(path: str, kernel, hold_seconds: float) -> None:
    configure_write(kernel)
    handle = kernel.CreateFileW(
        path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
        None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None,
    )
    if handle == INVALID_HANDLE_VALUE:
        raise OSError(C.get_last_error(), "Cannot open AGP HID output handle")
    try:
        try:
            send_pair(kernel, handle, make_et_report(True))
            print(f"AGP ET 12:34 report sent; holding {hold_seconds:g}s", flush=True)
            time.sleep(hold_seconds)
        finally:
            # Try the commit even if writing the blank frame fails.
            try:
                bounded_write(kernel, handle, make_et_report(False))
            finally:
                bounded_write(kernel, handle, make_commit_report())
            print("AGP display blank packet pair sent", flush=True)
    finally:
        kernel.CloseHandle(handle)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute", action="store_true",
        help="Show fixed ET 12:34 on the device; default previews only",
    )
    parser.add_argument(
        "--hold-seconds", type=float, default=8.0,
        help="Display duration, 1 to 15 seconds (default: 8)",
    )
    args = parser.parse_args()
    if not 1.0 <= args.hold_seconds <= 15.0:
        parser.error("--hold-seconds must be between 1 and 15")

    for label, report in (
        ("ET 12:34 data", make_et_report(True)),
        ("blank data", make_et_report(False)),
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
        run_test(path, kernel, args.hold_seconds)
    except (OSError, RuntimeError, TimeoutError) as exc:
        print(f"AGP ET display test failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
