"""Enumerate Ulanzi HID interfaces and query device info (GET_BASE, 0x0003).

Read-only probe: sends one GET_BASE command and prints the replies for a few
seconds. Usage: python tools/hid_probe.py [seconds]
"""
import struct
import sys
import time

import hid

VID, PID = 0x2207, 0x0019
HEADER = b'\x7c\x7c'


def find_vendor_interface():
    for d in hid.enumerate(VID, PID):
        print({k: d[k] for k in ('path', 'interface_number', 'usage_page', 'usage', 'product_string', 'serial_number', 'release_number')})
    for d in hid.enumerate(VID, PID):
        # The 1024-byte protocol channel is interface 0 (usage page 0x0C), not the boot keyboard.
        if d['interface_number'] == 0:
            return d['path']
    return None


def build(cmd: int, payload: bytes = b'') -> bytes:
    pkt = bytearray(1024)
    pkt[0:2] = HEADER
    pkt[2:4] = struct.pack('>H', cmd)
    pkt[4:8] = struct.pack('<I', len(payload))
    pkt[8:8 + len(payload)] = payload
    return bytes(pkt)


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 3
    path = find_vendor_interface()
    if not path:
        sys.exit('No Ulanzi vendor interface found')
    dev = hid.device()
    dev.open_path(path)
    dev.set_nonblocking(True)
    dev.write(b'\x00' + build(0x0003))
    end = time.time() + seconds
    while time.time() < end:
        data = dev.read(1024)
        if data:
            data = bytes(data)
            cmd = struct.unpack('>H', data[2:4])[0] if data[:2] == HEADER else None
            length = struct.unpack('<I', data[4:8])[0] if cmd is not None else None
            body = data[8:8 + (length or 0)] if length and length < 1016 else data[8:64]
            print(f'cmd=0x{cmd:04x} len={length} hex={data[:24].hex()} body={body!r}' if cmd is not None else data[:32].hex())
        time.sleep(0.01)
    dev.close()


if __name__ == '__main__':
    main()
