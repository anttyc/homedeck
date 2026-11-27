"""Ulanzi D200X support: the D200's 14 keys plus 3 rotary dials.

The D200X shares VID/PID (2207:0019) and the whole key/image protocol with
the D200; its firmware even reports DeviceType "D200". The only difference is
extra input reports for the dials (see docs/d200x-protocol.md):

    7c 7c 01 01 <len u32 LE> | state=01 index=11..13 kind=02 value

    value 03 = one detent clockwise      02 = one detent counter-clockwise
          01 = press (sent on release)   00 = release (follows 01 at once)
          05 = turned while pressed (no direction information)
"""
from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from strmdck.device import DeckDevice
from strmdck.devices.ulanzi_d200 import UlanziD200Device

HEADER = b'\x7c\x7c'
CMD_INPUT = 0x0101
KIND_DIAL = 0x02
DIAL_INDEX_BASE = 0x11
DIAL_COUNT = 3


class DialEvent(Enum):
    ROTATE_LEFT = 'rotate_left'
    ROTATE_RIGHT = 'rotate_right'
    PRESS = 'press'
    PRESSED_ROTATE = 'pressed_rotate'


_DIAL_VALUES = {
    0x02: DialEvent.ROTATE_LEFT,
    0x03: DialEvent.ROTATE_RIGHT,
    0x01: DialEvent.PRESS,
    0x05: DialEvent.PRESSED_ROTATE,
}


@dataclass(frozen=True)
class DialAction:
    dial: int  # 1-based, 1 = leftmost
    event: DialEvent

    @property
    def delta(self) -> int:
        """+1 / -1 for rotation, 0 for anything else."""
        if self.event == DialEvent.ROTATE_RIGHT:
            return 1
        if self.event == DialEvent.ROTATE_LEFT:
            return -1
        return 0


def is_dial_report(report: bytes) -> bool:
    return (
        len(report) >= 12
        and report[:2] == HEADER
        and struct.unpack('>H', report[2:4])[0] == CMD_INPUT
        and report[10] == KIND_DIAL
        and DIAL_INDEX_BASE <= report[9] < DIAL_INDEX_BASE + DIAL_COUNT
    )


def parse_dial_report(report: bytes) -> Optional[DialAction]:
    """Return a DialAction for a dial report, None for releases/unknown values or non-dial reports."""
    report = bytes(report)
    if not is_dial_report(report):
        return None

    event = _DIAL_VALUES.get(report[11])
    if event is None:
        # 0x00 = release, always sent right after 0x01; nothing to report.
        return None

    return DialAction(dial=report[9] - DIAL_INDEX_BASE + 1, event=event)


class UlanziD200XDevice(UlanziD200Device):
    DECK_NAME = 'Ulanzi Creative Deck D200X'
    DIAL_COUNT = DIAL_COUNT

    def _parse_input(self, inp):
        report = bytes(inp)
        if is_dial_report(report):
            return parse_dial_report(report)

        return super()._parse_input(inp)

    async def read_packet(self, length=1024):
        # Fast dial spins send a report every ~30-40 ms. Drain everything that
        # is queued each poll so detents don't pile up behind the 50 ms sleep.
        while self._hid_device:
            got_any = False
            while self._hid_device:
                inp = self._hid_device.read(length)
                if not inp:
                    break
                got_any = True
                command = self._parse_input(inp)
                if command is not None:
                    yield command

            if not got_any:
                await asyncio.sleep(DeckDevice.POLLING_RATE)
            else:
                await asyncio.sleep(0)
