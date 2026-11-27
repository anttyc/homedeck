"""Keyboard-driven stand-in for a D200X, for developing HA logic with no deck attached.

Run with DECK_MODEL=fake. In a terminal each key press is read immediately:

    keys 1-14   1 2 3 4 5 6 7 8 9 0 q w e r     (tap)
                ! @ # $ % ^ & * ( ) Q W E R     (hold, released after 0.8 s)
    dial 1      a = left   s = right   d = press
    dial 2      f = left   g = right   h = press
    dial 3      j = left   k = right   l = press
    ?           print this help

When stdin is not a terminal (e.g. piped), every character of every line is
handled the same way, so scripted sessions work too.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import sys
import threading
from typing import Dict, Optional, Tuple, Union

from strmdck.device import ButtonAction, DeckDevice

from .ulanzi_d200x import DialAction, DialEvent

TAP_KEYS = '1234567890qwer'
HOLD_KEYS = '!@#$%^&*()QWER'
DIAL_KEYS = {
    'a': (1, DialEvent.ROTATE_LEFT), 's': (1, DialEvent.ROTATE_RIGHT), 'd': (1, DialEvent.PRESS),
    'f': (2, DialEvent.ROTATE_LEFT), 'g': (2, DialEvent.ROTATE_RIGHT), 'h': (2, DialEvent.PRESS),
    'j': (3, DialEvent.ROTATE_LEFT), 'k': (3, DialEvent.ROTATE_RIGHT), 'l': (3, DialEvent.PRESS),
}
HOLD_SECONDS = 0.8
SMALL_WINDOW_INDEX = 13
SMALL_WINDOW_STATE = 1  # CLOCK


def map_key(char: str) -> Optional[Tuple[str, Union[int, DialAction]]]:
    """Map one keyboard character to ('tap'|'hold', key_index) or ('dial', DialAction)."""
    if char in TAP_KEYS:
        return 'tap', TAP_KEYS.index(char)
    if char in HOLD_KEYS:
        return 'hold', HOLD_KEYS.index(char)
    if char in DIAL_KEYS:
        dial, event = DIAL_KEYS[char]
        return 'dial', DialAction(dial=dial, event=event)
    return None


def _button(index: int, pressed: bool) -> ButtonAction:
    state = SMALL_WINDOW_STATE if index == SMALL_WINDOW_INDEX else 1
    return ButtonAction(index=index, pressed=pressed, state=state)


class FakeDeckDevice(DeckDevice):
    DECK_NAME = 'Fake D200X (keyboard)'
    BUTTON_COUNT = 13
    BUTTON_ROWS = 3
    BUTTON_COLS = 5
    DIAL_COUNT = 3
    ICON_WIDTH = 196
    ICON_HEIGHT = 196

    def __init__(self, stream=None, verbose: bool = True):
        super().__init__(hid_device=None)
        self._stream = stream if stream is not None else sys.stdin
        self._verbose = verbose
        self._queue: Optional[asyncio.Queue] = None
        self._closed = False
        self._labels: Dict[int, str] = {}

    def _log(self, *args):
        if self._verbose:
            print('[fake deck]', *args, flush=True)

    # ---- output side: just log what a real deck would show ----
    def keep_alive(self):
        pass

    def set_brightness(self, brightness: int, force=False):
        if force or brightness != self._brightness:
            self._brightness = brightness
            self._log('brightness', brightness)

    def set_label_style(self, label_style, force=False):
        self._label_style = label_style

    def set_small_window_data(self, data, force=False):
        self._small_window_data = data

    def show_readout(self, label: str, pct: int):
        self._log('readout', f'{label} {pct}%')

    def set_small_window_mode(self, mode):
        self._log('small window mode', mode)

    def restore_small_window(self):
        pass

    def set_buttons(self, buttons: Dict[int, Dict], *, update_only=False):
        for index, button in buttons.items():
            self._labels[int(index)] = (button or {}).get('name') or ''
        labels = ' | '.join(f'{i + 1}:{self._labels.get(i) or "-"}' for i in range(self.BUTTON_COUNT))
        self._log('update' if update_only else 'page', labels)

    def _parse_input(self, inp):
        return None

    def close(self):
        self._closed = True

    # ---- input side: keyboard -> ButtonAction / DialAction ----
    async def handle_char(self, char: str):
        mapped = map_key(char)
        if char == '?':
            print(__doc__, flush=True)
            return
        if not mapped:
            return

        kind, value = mapped
        if kind == 'dial':
            self._log('dial', value.dial, value.event.value)
            await self._queue.put(value)
        else:
            self._log(kind, 'key', value + 1)
            await self._queue.put(_button(value, True))
            await asyncio.sleep(HOLD_SECONDS if kind == 'hold' else 0.05)
            await self._queue.put(_button(value, False))

    def _start_reader(self, loop: asyncio.AbstractEventLoop):
        stream = self._stream

        def submit(char) -> bool:
            # Wait for each key to finish (incl. hold delay) so events stay in order
            if self._closed or loop.is_closed():
                return False
            try:
                asyncio.run_coroutine_threadsafe(self.handle_char(char), loop).result()
            except (RuntimeError, concurrent.futures.CancelledError):
                return False  # event loop shut down
            return True

        def reader():
            is_tty = hasattr(stream, 'isatty') and stream.isatty()
            if is_tty:
                import termios
                import tty
                fd = stream.fileno()
                old = termios.tcgetattr(fd)
                try:
                    tty.setcbreak(fd)
                    while not self._closed:
                        char = stream.read(1)
                        if not char:
                            break
                        if not submit(char):
                            break
                finally:
                    termios.tcsetattr(fd, termios.TCSADRAIN, old)
            else:
                for line in stream:
                    if not all(submit(char) for char in line):
                        break

        threading.Thread(target=reader, name='fake-deck-keyboard', daemon=True).start()

    async def read_packet(self, length=1024):
        if self._queue is None:
            self._queue = asyncio.Queue()
            self._log('ready, press ? for help')
            self._start_reader(asyncio.get_running_loop())

        while not self._closed:
            yield await self._queue.get()
