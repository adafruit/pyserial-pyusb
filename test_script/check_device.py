#!/usr/bin/env python3
"""Check what the USB/IP server reports for a device."""
import sys
import usb.core
from usbip_backend import get_backend

host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
port = int(sys.argv[2]) if len(sys.argv) > 2 else 3240
busid_filter = sys.argv[3] if len(sys.argv) > 3 else None

be = get_backend(host, port=port)
for dev in usb.core.find(find_all=True, backend=be):
    try:
        rd = dev._ctx.dev
        bid = rd.busid
    except Exception:
        bid = "?"
    if busid_filter and bid != busid_filter:
        continue
    print(f"Device: {dev.idVendor:04x}:{dev.idProduct:04x} busid={bid}")
    print(f"  bus={dev.bus} addr={dev.address}")
    try:
        cfg = dev.get_active_configuration()
        print(f"  Active config: {cfg.bConfigurationValue}")
        for intf in cfg:
            print(
                f"  Intf {intf.bInterfaceNumber}: "
                f"class={intf.bInterfaceClass:#04x} "
                f"sub={intf.bInterfaceSubClass:#04x} "
                f"proto={intf.bInterfaceProtocol:#04x}"
            )
            for ep in intf:
                print(f"    EP {ep.bEndpointAddress:#04x} type={ep.bmAttributes:#04x}")
    except usb.core.USBError as e:
        print(f"  get_active_configuration failed: {e}")
        try:
            dev.set_configuration()
            print("  set_configuration() OK, retrying...")
            cfg = dev.get_active_configuration()
            print(f"  Active config: {cfg.bConfigurationValue}")
            for intf in cfg:
                print(
                    f"  Intf {intf.bInterfaceNumber}: "
                    f"class={intf.bInterfaceClass:#04x} "
                    f"sub={intf.bInterfaceSubClass:#04x}"
                )
        except Exception as e2:
            print(f"  set_configuration also failed: {e2}")
