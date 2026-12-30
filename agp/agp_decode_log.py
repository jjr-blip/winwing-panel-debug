"""Decode button changes in a read-only WINWING AGP HID JSONL capture.

Input: JSONL produced by agp_input_monitor.py. This program reads a log file;
it does not open the HID device or send commands to the panel.

Button names follow the third-party AGP design document. IDs 0 through 6,
23, and 24 were also checked against this computer's BRK FAN, LO, MED,
MAX, ANTISKID, and gear lever input captures.
The remaining names are reference mappings until checked on this panel.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


BUTTON_NAMES = (
    "BRAKE_FAN_ON",
    "BRAKE_FAN_OFF",
    "AUTOBRK_LO",
    "AUTOBRK_MED",
    "AUTOBRK_MAX",
    "ANTISKID_ON",
    "ANTISKID_OFF",
    "RST_LEFT",
    "RST_PRESS",
    "RST_RIGHT",
    "CHR_LEFT",
    "CHR_PRESS",
    "CHR_RIGHT",
    "DATE_LEFT",
    "DATE_PRESS",
    "DATE_RIGHT",
    "UTC_GPS",
    "UTC_INT",
    "UTC_SET",
    "ET_RUN",
    "ET_STP",
    "ET_RST",
    "TERR_ON_ND",
    "GEAR_UP",
    "GEAR_DOWN",
)

LOCALLY_CHECKED_IDS = {0, 1, 2, 3, 4, 5, 6, 23, 24}


def describe_button(button_id: int) -> str:
    if button_id >= len(BUTTON_NAMES):
        return f"UNKNOWN_ID_{button_id} [未确认]"
    evidence = "已实测" if button_id in LOCALLY_CHECKED_IDS else "资料参考"
    return f"{BUTTON_NAMES[button_id]} (ID {button_id}, {evidence})"


def active_ids(bits: int) -> list[int]:
    return [button_id for button_id in range(96) if bits & (1 << button_id)]


def decode(log_path: Path) -> int:
    previous_bits: int | None = None
    reports = transitions = 0
    with log_path.open("r", encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                payload = bytes.fromhex(record["hex"])
                elapsed = float(record["elapsed_s"])
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError(f"{log_path}:{line_number}: invalid JSONL record: {exc}") from exc
            if len(payload) < 13:
                raise ValueError(f"{log_path}:{line_number}: HID report shorter than 13 bytes")
            if payload[0] != 0x01:
                raise ValueError(
                    f"{log_path}:{line_number}: unexpected report ID 0x{payload[0]:02X}"
                )

            # Button mask: report bytes 1..8 low64, 9..12 high32, little endian.
            bits = int.from_bytes(payload[1:13], "little")
            reports += 1
            if previous_bits is None:
                names = ", ".join(map(describe_button, active_ids(bits))) or "none"
                print(f"{elapsed:7.3f}s  baseline active: {names}")
                previous_bits = bits
                continue

            changed = bits ^ previous_bits
            for button_id in active_ids(changed):
                action = "PRESS  " if bits & (1 << button_id) else "RELEASE"
                print(f"{elapsed:7.3f}s  {action}  {describe_button(button_id)}")
                transitions += 1
            previous_bits = bits
    print(f"Reports examined={reports}; button transitions={transitions}")
    return transitions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="JSONL capture from agp_input_monitor.py")
    args = parser.parse_args()
    try:
        decode(args.log)
    except (OSError, ValueError) as exc:
        print(f"AGP decode error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
