# Ulanzi D200X HID protocol notes

Captured 2026-11-27 on macOS with `tools/hid_logger.py`, on a D200X running firmware
5.3.4 (serial 02D33A045U3670092). The owner did the physical presses.

## USB identity

| | D200 (strmdck / racerxdl) | D200X (this unit) |
|---|---|---|
| Vendor / product ID | `0x2207` / `0x0019` | `0x2207` / `0x0019` (same) |
| Manufacturer / product string | Zkswe / ulanzi | Zkswe / ulanzi |
| `bcdDevice` | — | `0xffff` |
| Interface 0 | 1024-byte reports, the protocol channel | same: HID, usage page `0x0C` (Consumer), usage `0x01`, 2 endpoints, 1024-byte in/out reports |
| Interface 1 | — | Boot keyboard (usage page `0x01`, usage `0x06`), 8-byte reports, 1 endpoint |
| GET_BASE (`0x0003`) reply `DeviceType` | `D200` | **`D200`** (`Dversion` 5.3.4, `HardwareVersion` SSD210V100) |

Interface 0 report descriptor: `050c0901a1010901150026ff00751096000281020901150026ff0075109600029102c0`.
Interface 1 report descriptor: a standard boot keyboard.

**Neither the USB IDs nor the firmware's device-info reply separate a D200X from a D200.**
The D200X is the D200 (13 LCD keys plus the wide "small window" key, 14 in all)
with 3 dials added. The firmware only shows the difference by sending dial events.

On macOS, interface 1 (the keyboard) can't be opened without the Input Monitoring
permission. HomeDeck doesn't need it: every key and dial event arrives on interface 0
while the host sends keep-alives.

hidapi `device.open(vid, pid)` picks an interface arbitrarily. Open interface 0 by path
(`interface_number == 0`) to be safe.

## Framing (same as D200)

```
7c 7c | cmd (u16 BE) | length (u32 LE) | data ... padded to 1024 bytes
```

## Input: cmd `0x0101`, data = `[state, index, kind, value]`

### Keys (`kind = 0x01`)

| Byte | Meaning |
|---|---|
| state | `0x01` for keys 1–13. For the wide key 14 it's the small-window mode (D200 behaviour); the capture showed `0xc8` |
| index | `0x00`–`0x0c` = keys 1–13 (top-left first, row by row); `0x0d` = key 14, the wide key |
| kind | `0x01` |
| value | `0x01` pressed, `0x00` released |

Key holds produce a real press, then a release when the key is let go
(key 1 held: down 10:08:45.380, up 10:08:47.069). So HomeDeck's TAP/HOLD timing works as on the D200.

### Dials (`kind = 0x02`)

| index | Dial |
|---|---|
| `0x11` (17) | Dial 1 (leftmost) |
| `0x12` (18) | Dial 2 |
| `0x13` (19) | Dial 3 |

| value | Meaning |
|---|---|
| `0x03` | One detent clockwise (right) |
| `0x02` | One detent counter-clockwise (left) |
| `0x01` then `0x00` | Press. The firmware sends both about 7 ms apart **when the dial is released**, so a hold can't be detected (a 2 s hold looked the same as a tap) |
| `0x05` | One detent clockwise **while pressed** (seen during "press while turning right") |
| `0x04` | Presumed: one detent counter-clockwise while pressed. *Not captured yet.* |

`state` is always `0x01` for dials. There's one report per detent with no step count,
so fast spins rely on the firmware sending one report per detent.

Raw examples:

```
7c7c 0101 f6030000 01 11 02 03   dial 1 right
7c7c 0101 f6030000 01 11 02 02   dial 1 left
7c7c 0101 f6030000 01 11 02 01   dial 1 press (sent on release)
7c7c 0101 f6030000 01 11 02 00   dial 1 release
7c7c 0101 f6030000 01 11 02 05   dial 1 pressed + right
```

## Open questions

* Fast spin: a ~10-click fast spin on dial 1 logged only **one** `0x03` report in the
  first capture. Either the firmware merges or drops detents when spun fast, or the
  spin was shorter than intended. A second capture is needed.
* `0x04` (pressed + left) isn't confirmed.
* The wide key reports state `0xc8` instead of the 0/1/2 small-window mode the D200 uses.
  It's harmless, because HomeDeck's `SmallWindowMode` falls back to CLOCK.

## Output

Output is unchanged from the D200, as far as tested: GET_BASE `0x0003`, small window `0x0006`,
brightness `0x000a`, label style `0x000b`, button zip `0x0001`/`0x000d`.
Image upload on the D200X hasn't been exercised yet.
