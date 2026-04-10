"""Pyserial URL handler for usbip:// scheme.

Register this handler by calling serial_pyusb.register() or by
appending 'serial_pyusb.urlhandler' to serial.protocol_handler_packages
before calling serial.serial_for_url().
"""

from serial_pyusb.serial import Serial

__all__ = ["Serial"]
