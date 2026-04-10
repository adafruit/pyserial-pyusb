#!/usr/bin/env python3
"""Check endpoints and try a raw SYNC exchange with the bootloader."""
import sys
import usb.core
import usb.util
from usbip_backend import get_backend

host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
port = int(sys.argv[2]) if len(sys.argv) > 2 else 3240
busid = sys.argv[3] if len(sys.argv) > 3 else "9-4.4.4"

be = get_backend(host, port=port)
dev = usb.core.find(backend=be, custom_match=lambda d: d._ctx.dev.busid == busid)
if dev is None:
    print("Device not found")
    sys.exit(1)

print(f"Device: {dev.idVendor:04x}:{dev.idProduct:04x}")

try:
    cfg = dev.get_active_configuration()
except usb.core.USBError:
    dev.set_configuration()
    cfg = dev.get_active_configuration()

print(f"Config: {cfg.bConfigurationValue}")
for intf in cfg:
    print(f"  Intf {intf.bInterfaceNumber}: class={intf.bInterfaceClass:#04x} sub={intf.bInterfaceSubClass:#04x}")
    for ep in intf:
        direction = "IN" if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN else "OUT"
        ep_type = {0: "CTRL", 1: "ISO", 2: "BULK", 3: "INTR"}[usb.util.endpoint_type(ep.bmAttributes)]
        print(f"    EP {ep.bEndpointAddress:#04x} {direction} {ep_type} maxpacket={ep.wMaxPacketSize}")

# Try writing SYNC on each bulk OUT and reading on each bulk IN
sync_packet = b"\xc0" + b"\x00\x08\x24\x00\x00\x00\x00\x00\x07\x07\x12\x20" + b"\x55" * 32 + b"\xc0"

for intf in cfg:
    bulk_out = None
    bulk_in = None
    for ep in intf:
        if usb.util.endpoint_type(ep.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK:
            if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_OUT:
                bulk_out = ep.bEndpointAddress
            else:
                bulk_in = ep.bEndpointAddress

    if bulk_out and bulk_in:
        print(f"\nTrying intf {intf.bInterfaceNumber}: write EP {bulk_out:#04x}, read EP {bulk_in:#04x}")
        try:
            dev.write(bulk_out, sync_packet, timeout=1000)
            print(f"  Write OK ({len(sync_packet)} bytes)")
        except usb.core.USBError as e:
            print(f"  Write failed: {e}")
            continue
        try:
            data = dev.read(bulk_in, 256, timeout=2000)
            print(f"  Read {len(data)} bytes: {bytes(data).hex()}")
        except usb.core.USBTimeoutError:
            print(f"  Read timed out (no response)")
        except usb.core.USBError as e:
            print(f"  Read failed: {e}")
