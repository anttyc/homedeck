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
import json
import os
import shutil
import struct
import time
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from strmdck.device import DeckDevice
from strmdck.devices.ulanzi_d200 import SmallWindowMode, UlanziD200Device
from strmdck.utils import compress_folder, random_string

HEADER = b'\x7c\x7c'
CMD_INPUT = 0x0101
KIND_DIAL = 0x02
DIAL_INDEX_BASE = 0x11
DIAL_COUNT = 3

SMALL_WINDOW_INDEX = 13
SMALL_WINDOW_SIZE = (458, 196)
GENERATED_ICONS_DIR = os.path.join('.cache', 'icons', '_generated')
BLANK_KEY_ICON = '_d200x_blank_key.png'
BLANK_WINDOW_ICON = '_d200x_blank_window.png'


# Brightness readout in the small window while a dial turns
READOUT_HOLD = 2.0         # seconds after the last turn before the clock comes back
READOUT_FRAME = 0.1        # at most 10 uploads/s; newer values replace older ones
READOUT_ICON = '_d200x_readout_{n}.png'
READOUT_FONT = os.path.join('assets', 'fonts', 'Roboto-SemiBold.ttf')


def render_readout(label: str, pct: int, path: str) -> None:
    """Draw '<label>' / '<pct> %' and a bar on a black 458x196 image."""
    from PIL import Image, ImageDraw, ImageFont

    def font(size):
        try:
            return ImageFont.truetype(READOUT_FONT, size)
        except OSError:
            return ImageFont.load_default(size=size)

    width, height = SMALL_WINDOW_SIZE
    img = Image.new('RGB', (width, height), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.text((24, 16), label[:28], fill=(170, 170, 170), font=font(30))
    draw.text((24, 52), f'{pct}%', fill=(255, 255, 255), font=font(84))
    bar_y = height - 34
    draw.rounded_rectangle((24, bar_y, width - 24, bar_y + 16), radius=8, fill=(50, 50, 50))
    if pct > 0:
        draw.rounded_rectangle((24, bar_y, 24 + round((width - 48) * pct / 100), bar_y + 16), radius=8, fill=(255, 196, 0))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img.save(path)


def _ensure_blank_icon(name: str, size) -> str:
    path = os.path.join(GENERATED_ICONS_DIR, name)
    if not os.path.exists(path):
        from PIL import Image
        os.makedirs(GENERATED_ICONS_DIR, exist_ok=True)
        Image.new('RGB', size, (0, 0, 0)).save(path)
    return name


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

    def __init__(self, hid_device, *, clock=time.monotonic, sleep=asyncio.sleep):
        super().__init__(hid_device)
        self._clock = clock
        self._sleep = sleep
        self._readout = None          # (label, pct) wanted on screen
        self._readout_until = 0.0
        self._readout_task = None
        self._readout_frame = 0

    # ---- brightness readout (local only, no HA traffic) ----
    @property
    def readout_active(self) -> bool:
        return self._readout_task is not None and not self._readout_task.done()

    def show_readout(self, label: str, pct: int) -> None:
        """Show '<label> <pct>%' in the small window now; the clock returns READOUT_HOLD s after the last call."""
        self._readout = (label, int(pct))
        self._readout_until = self._clock() + READOUT_HOLD
        if not self.readout_active:
            self._readout_task = asyncio.get_running_loop().create_task(self._readout_loop())

    def _send_window(self, icon: str, mode: SmallWindowMode) -> None:
        self.set_buttons({SMALL_WINDOW_INDEX: {'icon': icon, 'small_view_mode': mode.value}}, update_only=True)
        self.set_small_window_data({'mode': mode}, force=True)

    async def _readout_loop(self) -> None:
        shown = None
        while True:
            if self._readout != shown:
                shown = self._readout
                self._readout_frame = (self._readout_frame + 1) % 2
                name = READOUT_ICON.format(n=self._readout_frame)  # alternate names so the deck sees a new file
                render_readout(shown[0], shown[1], os.path.join(GENERATED_ICONS_DIR, name))
                self._send_window(name, SmallWindowMode.BACKGROUND)
                await self._sleep(READOUT_FRAME)
                continue

            remaining = self._readout_until - self._clock()
            if remaining <= 0:
                break
            await self._sleep(min(remaining, READOUT_FRAME))

        self._readout = None
        self._send_window(_ensure_blank_icon(BLANK_WINDOW_ICON, SMALL_WINDOW_SIZE), self._small_window_mode)

    def keep_alive(self):
        if self.readout_active:
            # Keep-alive carries the window mode; don't flip back to the clock mid-readout
            self.set_small_window_data({'mode': SmallWindowMode.BACKGROUND})
        else:
            super().keep_alive()

    def restore_small_window(self):
        if not self.readout_active:
            super().restore_small_window()

    def _parse_input(self, inp):
        report = bytes(inp)
        if is_dial_report(report):
            return parse_dial_report(report)

        return super()._parse_input(inp)

    def set_buttons(self, buttons, *, update_only=False):
        if not update_only:
            # The firmware keeps the old image of any key missing from a full-page
            # manifest, so send every key: unconfigured ones get a black tile.
            # The wide key 14 (small window) gets a black background; otherwise
            # the firmware draws the clock over its built-in Ulanzi logo.
            buttons = dict(buttons)
            for index in range(self.BUTTON_COUNT):
                if not buttons.get(index):
                    buttons[index] = {'icon': _ensure_blank_icon(BLANK_KEY_ICON, (self.ICON_WIDTH, self.ICON_HEIGHT))}
            buttons.setdefault(SMALL_WINDOW_INDEX, {'icon': _ensure_blank_icon(BLANK_WINDOW_ICON, SMALL_WINDOW_SIZE)})

        return super().set_buttons(buttons, update_only=update_only)

    def build_manifest(self, buttons) -> dict:
        manifest = {}
        for button_index, button in buttons.items():
            button_index = int(button_index)
            row, col = divmod(button_index, self.BUTTON_COLS)
            data = {'State': 0, 'ViewParam': [{}]}
            if button_index == SMALL_WINDOW_INDEX:
                data['SmallViewMode'] = (button or {}).get('small_view_mode', self._small_window_mode.value)
            if button:
                if 'name' in button and button_index != SMALL_WINDOW_INDEX:
                    data['ViewParam'][0]['Text'] = button['name']
                if 'icon' in button:
                    data['ViewParam'][0]['Icon'] = f'icons/{button["icon"]}'
            manifest[f'{col}_{row}'] = data
        return manifest

    def _prepare_zip(self, buttons) -> bool:
        # Same as the D200 version, but the manifest also carries the small
        # window's SmallViewMode.
        shutil.rmtree('.build', ignore_errors=True)
        page_path = os.path.join('.build', 'page')
        os.makedirs(os.path.join(page_path, 'icons'), exist_ok=True)

        for button in buttons.values():
            if button and 'icon' in button:
                shutil.copyfile(os.path.join(GENERATED_ICONS_DIR, button['icon']), os.path.join(page_path, 'icons', button['icon']))

        with open(os.path.join(page_path, 'manifest.json'), 'w') as fp:
            json.dump(self.build_manifest(buttons), fp, sort_keys=True, separators=(',', ':'), indent=2)

        # The deck mis-handles chunks whose byte at 1016 + n*1024 is 0x00 or 0x7c;
        # pad with a dummy file until no chunk boundary hits one (see strmdck).
        invalid_bytes = (b'\x00', b'\x7c')
        dummy_str = ''
        retries = 0
        while True:
            if retries:
                dummy_str += random_string(8 * retries)
                with open(os.path.join(page_path, 'dummy.txt'), 'w') as fp:
                    fp.write(dummy_str)
            compress_folder(page_path, '.build.zip', 1)
            size = os.path.getsize('.build.zip')
            with open('.build.zip', 'rb') as fp:
                valid = True
                for i in range(1016, size, 1024):
                    fp.seek(i)
                    if fp.read(1) in invalid_bytes:
                        valid = False
                        break
            if valid:
                break
            retries += 1
            time.sleep(0.01)

        shutil.move('.build.zip', os.path.join('.build', 'build.zip'))
        return True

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
