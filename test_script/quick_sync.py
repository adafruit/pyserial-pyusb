#!/usr/bin/env python3
"""Fast SYNC attempt - connect and send SYNC immediately."""
import sys
import time
import usb.core
import usb.util
from usbip_backend import get_backend

host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
port = int(sys.argv[2]) if len(sys.argv) > 2 else 3240
busid = sys.argv[3] if len(sys.argv) > 3 else "9-4.4.4"

SYNC_PACKET = (
    b"\xc0"
    + b"\x00\x08\x24\x00\x00\x00\x00\x00"
    + b"\x07\x07\x12\x20"
    + b"\x55" * 32
    + b"\xc0"
)

t0 = time.monotonic()
be = get_backend(host, port=port)
dev = usb.core.find(backend=be, custom_match=lambda d: d._ctx.dev.busid == busid)
if dev is None:
    print("Device not found")
    sys.exit(1)

print(f"Found {dev.idVendor:04x}:{dev.idProduct:04x} in {time.monotonic()-t0:.2f}s")

try:
    dev.set_configuration()
except usb.core.USBError:
    pass

cfg = dev.get_active_configuration()
for intf in cfg:
    print(f"  Intf {intf.bInterfaceNumber}: class={intf.bInterfaceClass:#04x} sub={intf.bInterfaceSubClass:#04x}")
    for ep in intf:
        d = "IN" if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN else "OUT"
        t = {0: "CTRL", 1: "ISO", 2: "BULK", 3: "INTR"}[usb.util.endpoint_type(ep.bmAttributes)]
        print(f"    EP {ep.bEndpointAddress:#04x} {d} {t}")

# Send SET_CONTROL_LINE_STATE (DTR=1, RTS=1) on the CDC control interface
print("\nSending DTR+RTS...")
dev.ctrl_transfer(0x21, 0x22, 0x0003, 0, timeout=1000)

# Try SYNC on interface 1 (CDC data)
ep_out = 0x01
ep_in = 0x81
print(f"Sending SYNC on EP {ep_out:#04x}...")
for attempt in range(10):
    try:
        dev.write(ep_out, SYNC_PACKET, timeout=1000)
        print(f"  Write OK, reading EP {ep_in:#04x}...")
        data = dev.read(ep_in, 256, timeout=500)
        print(f"  GOT {len(data)} bytes: {bytes(data)[:64].hex()}")
        break
    except usb.core.USBTimeoutError:
        print(f"  Attempt {attempt+1}: read timeout")
    except usb.core.USBError as e:
        print(f"  Attempt {attempt+1}: {e}")
else:
    print("No response after 10 attempts")

print(f"Total time: {time.monotonic()-t0:.2f}s")
