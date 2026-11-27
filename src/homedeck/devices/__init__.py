"""Device selection.

DECK_MODEL (env) or `HomeDeck(model=...)` picks the driver:

* ``d200``  (default) - strmdck's auto_connect, unchanged original behaviour
* ``d200x`` - D200 driver plus dial events, opened on HID interface 0
* ``fake``  - keyboard-driven stand-in, no hardware needed
"""
from __future__ import annotations

import os
from typing import Optional

import hid
from strmdck.device import DeckDevice
from strmdck.device_manager import auto_connect

from .ulanzi_d200x import DialAction, DialEvent, UlanziD200XDevice

MODELS = ('d200', 'd200x', 'fake')

__all__ = ['DialAction', 'DialEvent', 'UlanziD200XDevice', 'connect_device', 'get_model', 'MODELS']


def get_model(model: Optional[str] = None) -> str:
    model = (model or os.getenv('DECK_MODEL') or 'd200').strip().lower()
    if model not in MODELS:
        raise ValueError(f'Unknown DECK_MODEL {model!r}, expected one of {MODELS}')
    return model


def _open_d200x() -> Optional[DeckDevice]:
    vid, pid = UlanziD200XDevice.USB_VENDOR_ID, UlanziD200XDevice.USB_PRODUCT_ID
    infos = hid.enumerate(vid, pid)
    # Interface 0 is the 1024-byte protocol channel; interface 1 is a boot keyboard.
    # On Linux hidraw, open(vid, pid) may grab the keyboard, so always open by path.
    infos.sort(key=lambda d: (d.get('interface_number', 0) != 0, d.get('interface_number', 0)))
    for info in infos:
        if info.get('interface_number', 0) not in (0, -1):
            continue
        device = hid.device()
        device.open_path(info['path'])
        device.set_nonblocking(True)
        return UlanziD200XDevice(device)
    return None


def connect_device(model: Optional[str] = None) -> Optional[DeckDevice]:
    model = get_model(model)
    if model == 'd200':
        return auto_connect()
    if model == 'd200x':
        return _open_d200x()

    from .fake import FakeDeckDevice
    return FakeDeckDevice()
