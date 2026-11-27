"""Push a numbered test image to every key using strmdck's D200 driver.

Run from a scratch directory: it writes .cache/ and .build/ into the CWD.
Usage: python tools/image_test.py [seconds-to-keep-alive]
"""
import asyncio
import os
import sys

import hid
from PIL import Image, ImageDraw, ImageFont
from strmdck.devices.ulanzi_d200 import UlanziD200Device


def make_icon(n: int) -> str:
    os.makedirs(os.path.join('.cache', 'icons', '_generated'), exist_ok=True)
    name = f'test_{n}.png'
    img = Image.new('RGB', (196, 196), (30 + n * 15, 60, 200 - n * 10))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype('/System/Library/Fonts/Supplemental/Arial Bold.ttf', 110)
    except OSError:
        font = ImageFont.load_default()
    d.text((98, 98), str(n), fill='white', anchor='mm', font=font)
    img.save(os.path.join('.cache', 'icons', '_generated', name))
    return name


async def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 15
    path = next(d['path'] for d in hid.enumerate(0x2207, 0x0019) if d['interface_number'] == 0)
    h = hid.device()
    h.open_path(path)
    h.set_nonblocking(True)
    deck = UlanziD200Device(h)
    deck.set_brightness(80)
    deck.set_label_style({})
    buttons = {i: {'name': f'Key {i + 1}', 'icon': make_icon(i + 1)} for i in range(13)}
    deck.set_buttons(buttons)
    for _ in range(int(seconds)):
        deck.keep_alive()
        await asyncio.sleep(1)
    deck.close()

if __name__ == '__main__':
    asyncio.run(main())
