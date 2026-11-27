"""Log raw HID input reports from every Ulanzi (2207:0019) interface.

Opens the 1024-byte protocol interface (0, usage page 0x0C) and the boot
keyboard interface (1), sends GET_BASE once plus a keep-alive (small window
data, same as HomeDeck) every second so the deck stays in "host" mode, and
prints every report with a timestamp.

Usage: python tools/hid_logger.py [--seconds N] [--out FILE] [--no-keepalive]
"""
import argparse
import struct
import time
from datetime import datetime

import hid

VID, PID = 0x2207, 0x0019
HEADER = b'\x7c\x7c'


def build(cmd: int, payload: bytes = b'') -> bytes:
    pkt = bytearray(1024)
    pkt[0:2] = HEADER
    pkt[2:4] = struct.pack('>H', cmd)
    pkt[4:8] = struct.pack('<I', len(payload))
    pkt[8:8 + len(payload)] = payload
    return b'\x00' + bytes(pkt)


def describe(iface: int, data: bytes) -> str:
    if data[:2] == HEADER and len(data) >= 8:
        cmd = struct.unpack('>H', data[2:4])[0]
        length = struct.unpack('<I', data[4:8])[0]
        body = data[8:8 + min(length, 64)]
        text = ''
        if cmd == 0x0303:
            text = ' ' + data[8:8 + length].split(b'\x00', 1)[0].decode('ascii', 'replace').replace('\n', ' ')
        return f'if{iface} cmd=0x{cmd:04x} len={length} body={body.hex()}{text}'
    return f'if{iface} raw={data.rstrip(bytes(1)).hex() or "00"} ({len(data)}B)'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seconds', type=float, default=60)
    ap.add_argument('--out')
    ap.add_argument('--no-keepalive', action='store_true')
    ap.add_argument('--test-images', action='store_true', help='push numbered images to keys 1-13 first (writes .cache/.build in CWD)')
    args = ap.parse_args()

    devices = {}
    for d in hid.enumerate(VID, PID):
        dev = hid.device()
        try:
            dev.open_path(d['path'])
            dev.set_nonblocking(True)
            devices[d['interface_number']] = dev
            print(f"opened if{d['interface_number']} usage_page=0x{d['usage_page']:02x} usage=0x{d['usage']:02x}")
        except Exception as e:
            print(f"could not open if{d['interface_number']}: {e}")

    out = open(args.out, 'a') if args.out else None
    proto = devices.get(0)
    if proto:
        proto.write(build(0x0003))
    if proto and args.test_images:
        import asyncio

        from image_test import make_icon
        from strmdck.devices.ulanzi_d200 import UlanziD200Device

        async def push():
            deck = UlanziD200Device(proto)
            deck._hid_device = proto
            await deck._write_packet_async(build(0x000a, b'80')[1:])
            deck._prepare_zip({i: {'name': f'Key {i + 1}', 'icon': make_icon(i + 1)} for i in range(13)})
            with open('.build/build.zip', 'rb') as fp:
                data = fp.read()
            first = bytearray(build(0x0001, data[:1016])[1:])
            first[4:8] = struct.pack('<I', len(data))
            pkts = [bytes(first)] + [data[i:i + 1024].ljust(1024, b'\x00') for i in range(1016, len(data), 1024)]
            for pkt in pkts:
                proto.write(b'\x00' + pkt)
        asyncio.run(push())

    last_keepalive = 0
    end = time.time() + args.seconds
    try:
        while time.time() < end:
            now = time.time()
            if proto and not args.no_keepalive and now - last_keepalive >= 1:
                last_keepalive = now
                proto.write(build(0x0006, f'1|0|0|{datetime.now():%H:%M:%S}|0'.encode()))
            for iface, dev in devices.items():
                while True:
                    data = dev.read(1024)
                    if not data:
                        break
                    line = f'{datetime.now():%H:%M:%S.%f}'[:-3] + ' ' + describe(iface, bytes(data))
                    print(line, flush=True)
                    if out:
                        out.write(line + '\n')
                        out.flush()
            time.sleep(0.005)
    except KeyboardInterrupt:
        pass
    finally:
        for dev in devices.values():
            dev.close()


if __name__ == '__main__':
    main()
