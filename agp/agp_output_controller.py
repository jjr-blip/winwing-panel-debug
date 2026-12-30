"""Opt-in HID output for one WINWING AGP panel.

Construction and import never access hardware. Only ``set_led`` and
``set_display`` open a validated AGP output handle and send reports. Reports
are restricted to the known indicator LEDs and the 14-digit clock display;
this module has no mechanism for moving a physical switch or gear lever.

The report format was reverse engineered by third parties. LED 14 and the
center six display positions were confirmed on the connected panel; other
positions and LED labels still require visual verification on the device.
"""

from __future__ import annotations

import ctypes as C
from types import MappingProxyType
import threading

from agp_display_selftest import COMMIT_HEADER, DATA_HEADER, ROW_OFFSETS
from agp_input_monitor import (
    FILE_FLAG_OVERLAPPED,
    FILE_SHARE_READ,
    FILE_SHARE_WRITE,
    INVALID_HANDLE_VALUE,
    OPEN_EXISTING,
    find_agp_interface,
    win32_functions,
)
from agp_led_selftest import (
    EXPECTED_OUTPUT_LEN,
    GENERIC_WRITE,
    bounded_write,
    configure_write,
    verify_agp,
)
from agp_utc_date_selftest import DIGIT_SEGMENTS


# Only fixed indicator LEDs 3..18. IDs 0..2 control brightness and are not
# exposed. The names follow the AGP design document and physical legends.
LED_IDS = MappingProxyType({
    "LDG_GEAR_UNLK_LEFT": 3,
    "LDG_GEAR_UNLK_CENTER": 4,
    "LDG_GEAR_UNLK_RIGHT": 5,
    "BRAKE_FAN_HOT": 6,
    "LDG_GEAR_GREEN_LEFT": 7,
    "LDG_GEAR_GREEN_CENTER": 8,
    "LDG_GEAR_GREEN_RIGHT": 9,
    "BRAKE_FAN_ON": 10,
    "AUTOBRK_DECEL_LO": 11,
    "AUTOBRK_DECEL_MED": 12,
    "AUTOBRK_DECEL_HI": 13,
    "AUTOBRK_LO_ON": 14,
    "AUTOBRK_MED_ON": 15,
    "AUTOBRK_HI_ON": 16,
    "TERRAIN_ON": 17,
    "LDG_GEAR_LEVER_RED": 18,
})
SUPPORTED_LED_NAMES = tuple(LED_IDS)

# A single process-wide lock prevents concurrent GUI workers/controllers
# interleaving the two F0 reports or HID writes to the same physical panel.
_IO_LOCK = threading.RLock()
_next_display_sequence = 1


def make_led_report(name: str, on: bool) -> bytes:
    """Build a fixed 64-byte indicator report; performs no device access."""
    if name not in LED_IDS:
        raise ValueError(f"Unknown AGP LED name: {name!r}")
    if not isinstance(on, bool):
        raise TypeError("AGP LED on must be bool")
    led_id = LED_IDS[name]
    value = (255 if led_id == 18 else 1) if on else 0
    packet = bytes((
        0x02, 0x80, 0xBB, 0x00, 0x00, 0x03, 0x49,
        led_id, value, 0, 0, 0, 0, 0,
    ))
    return packet.ljust(EXPECTED_OUTPUT_LEN, b"\0")


def _parse_group(value: str, width: int, colon_after: tuple[int, ...]) -> tuple[str, tuple[int, ...]]:
    """Return fixed-width digits/spaces and colon positions within a group."""
    if not isinstance(value, str):
        raise TypeError("AGP display group must be str")
    digits: list[str] = []
    colons: list[int] = []
    for character in value:
        if character == ":":
            previous = len(digits) - 1
            if previous not in colon_after or previous in colons:
                raise ValueError(f"Colon in invalid display position: {value!r}")
            colons.append(previous)
        elif character in "0123456789 ":
            digits.append(character)
        else:
            raise ValueError(f"Unsupported AGP display character: {character!r}")
    if len(digits) > width:
        raise ValueError(f"AGP display group exceeds {width} digits: {value!r}")
    return "".join(digits).ljust(width), tuple(colons)


def make_display_reports(
    chrono: str = "", utc: str = "", et: str = "", sequence: int = 1,
) -> tuple[bytes, bytes]:
    """Encode CHR4 + UTC6 + ET4 as a 64-byte F0 data/commit pair.

    Examples: ``chrono='12:34'``, ``utc='12:34:56'`` or ``'12:29:26'``
    for a date, and ``et='01:23'``. Plain unpunctuated digits also work.
    Empty groups are blank. A colon uses the eighth segment plane.
    """
    if type(sequence) is not int or not 1 <= sequence <= 255:
        raise ValueError("AGP F0 sequence must be an integer from 1 to 255")
    groups = (
        _parse_group(chrono, 4, (1,)),
        _parse_group(utc, 6, (1, 3)),
        _parse_group(et, 4, (1,)),
    )
    report = bytearray(EXPECTED_OUTPUT_LEN)
    report[: len(DATA_HEADER)] = DATA_HEADER
    report[2] = sequence
    start = 0
    for characters, colons in groups:
        for position, character in enumerate(characters, start=start):
            if character != " ":
                for segment in DIGIT_SEGMENTS[character]:
                    report[ROW_OFFSETS[segment] + position // 8] |= 1 << (position % 8)
        for position_in_group in colons:
            position = start + position_in_group
            report[ROW_OFFSETS[7] + position // 8] |= 1 << (position % 8)
        start += len(characters)
    commit = bytearray(EXPECTED_OUTPUT_LEN)
    commit[: len(COMMIT_HEADER)] = COMMIT_HEADER
    commit[2] = sequence
    return bytes(report), bytes(commit)


def next_sequence(current: int) -> int:
    """Advance the F0 sequence within 1..255, never 0 or 256+."""
    if type(current) is not int or not 1 <= current <= 255:
        raise ValueError("AGP F0 sequence must be an integer from 1 to 255")
    return 1 if current == 255 else current + 1


class AgpOutputController:
    """Validated, serialized AGP output. No I/O occurs at construction."""

    def __init__(self) -> None:
        self._kernel = None
        self._handle = None

    def _ensure_open_unlocked(self) -> None:
        if self._handle is not None:
            return
        hid, setup, kernel = win32_functions()
        path, _ = find_agp_interface(hid, setup, kernel)
        verify_agp(path, hid, kernel)
        configure_write(kernel)
        handle = kernel.CreateFileW(
            path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
            None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None,
        )
        if handle == INVALID_HANDLE_VALUE or not handle:
            raise OSError(C.get_last_error(), "Cannot open AGP HID output handle")
        self._kernel = kernel
        self._handle = handle

    def _close_unlocked(self) -> None:
        handle, kernel = self._handle, self._kernel
        self._handle = None
        self._kernel = None
        if handle is not None and kernel is not None:
            kernel.CloseHandle(handle)

    def set_led(self, name: str, on: bool) -> None:
        """Explicitly set one named indicator LED, with a bounded HID write."""
        report = make_led_report(name, on)
        with _IO_LOCK:
            self._ensure_open_unlocked()
            try:
                bounded_write(self._kernel, self._handle, report)
            except Exception:
                self._close_unlocked()
                raise

    def set_display(self, chrono: str = "", utc: str = "", et: str = "") -> None:
        """Explicitly replace all 14 display digits in one serialized pair."""
        global _next_display_sequence
        with _IO_LOCK:
            data, commit = make_display_reports(
                chrono, utc, et, sequence=_next_display_sequence,
            )
            self._ensure_open_unlocked()
            try:
                bounded_write(self._kernel, self._handle, data)
                bounded_write(self._kernel, self._handle, commit)
            except Exception:
                self._close_unlocked()
                raise
            _next_display_sequence = next_sequence(_next_display_sequence)

    def clear_display(self) -> None:
        """Explicitly blank all 14 display digits."""
        self.set_display()

    def close(self) -> None:
        """Release the output handle; does not send any report."""
        with _IO_LOCK:
            self._close_unlocked()

    def __enter__(self) -> AgpOutputController:
        return self

    def __exit__(self, _exc_type, _exc, _traceback) -> None:
        self.close()


if __name__ == "__main__":
    # Pure packet preview; never opens or writes the device.
    data, commit = make_display_reports("12:34", "12:34:56", "01:23")
    print(f"Supported LEDs: {', '.join(SUPPORTED_LED_NAMES)}")
    print(f"Display data ({len(data)} bytes): {data.hex(' ')}")
    print(f"Display commit ({len(commit)} bytes): {commit.hex(' ')}")
    print("Preview only. No device access or output was performed.")
