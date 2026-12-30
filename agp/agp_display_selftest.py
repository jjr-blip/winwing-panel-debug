"""Preview or briefly test the WINWING AGP clock display.

Default invocation only prints the four fixed HID packets. ``--execute``
shows ``1234`` in the first four clock digits for one second, then sends an
all-blank display packet pair in ``finally``. This packet layout comes from
third-party reverse engineering and has not yet been validated on this AGP.
No arbitrary bytes, firmware commands, feature reports, or other panels are
supported by this script.
"""

from __future__ import annotations

import argparse
import ctypes as C
import sys
import time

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


# Public AGP reverse-engineering notes:
# https://github.com/klemensurban/nocscienceat.WinWingAgp/blob/main/docs/AGP-Design-Document.md
DATA_HEADER = bytes((
    0xF0, 0x00, 0x00, 0x35, 0x80, 0xBB, 0x00, 0x00,
    0x02, 0x01, 0x00, 0x00, 0xFF, 0xFF, 0x00, 0x00,
    0x00, 0x24, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
))
COMMIT_HEADER = bytes((
    0xF0, 0x00, 0x00, 0x11, 0x80, 0xBB, 0x00, 0x00,
    0x03, 0x01, 0x00, 0x00, 0xFF, 0xFF, 0x00, 0x00,
))

# Row order is A, B, C, D, E, F, G, dot/colon. Indexes are zero based
# offsets in the 64-byte HID report. Only fixed digits 1–4 are encoded.
ROW_OFFSETS = (25, 29, 33, 37, 41, 45, 49, 53)
DIGIT_SEGMENTS: dict[str, tuple[int, ...]] = {
    "1": (1, 2),
    "2": (0, 1, 3, 4, 6),
    "3": (0, 1, 2, 3, 6),
    "4": (1, 2, 5, 6),
}


def make_data_report(show_digits: bool) -> bytes:
    report = bytearray(EXPECTED_OUTPUT_LEN)
    report[: len(DATA_HEADER)] = DATA_HEADER
    if show_digits:
        for digit_index, character in enumerate("1234"):
            for segment_index in DIGIT_SEGMENTS[character]:
                report[ROW_OFFSETS[segment_index] + digit_index // 8] |= (
                    1 << (digit_index % 8)
                )
    return bytes(report)


def make_commit_report() -> bytes:
    report = bytearray(EXPECTED_OUTPUT_LEN)
    report[: len(COMMIT_HEADER)] = COMMIT_HEADER
    return bytes(report)


def run_test(path: str, kernel) -> None:
    configure_write(kernel)
    handle = kernel.CreateFileW(
        path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
        None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None,
    )
    if handle == INVALID_HANDLE_VALUE:
        raise OSError(C.get_last_error(), "Cannot open AGP output handle")
    try:
        try:
            bounded_write(kernel, handle, make_data_report(True))
            bounded_write(kernel, handle, make_commit_report())
            print("AGP display test packet pair sent; holding one second", flush=True)
            time.sleep(1.0)
        finally:
            # Clear the test content even after an interrupted or failed write.
            try:
                bounded_write(kernel, handle, make_data_report(False))
            finally:
                bounded_write(kernel, handle, make_commit_report())
            print("AGP display blank packet pair sent", flush=True)
    finally:
        kernel.CloseHandle(handle)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute", action="store_true",
        help="Send the fixed 1234/blank test; default only previews packets",
    )
    args = parser.parse_args()

    packets = (
        ("1234 data", make_data_report(True)),
        ("commit", make_commit_report()),
        ("blank data", make_data_report(False)),
        ("commit", make_commit_report()),
    )
    for label, packet in packets:
        print(f"{label} ({len(packet)} bytes): {packet.hex(' ')}")
    if not args.execute:
        print("Preview only. No device access or output was performed.")
        return 0

    try:
        hid, setup, kernel = win32_functions()
        path, _ = find_agp_interface(hid, setup, kernel)
        verify_agp(path, hid, kernel)
        run_test(path, kernel)
    except (OSError, RuntimeError, TimeoutError) as exc:
        print(f"AGP display test failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
