"""Pyserial backend for USB serial devices via pyusb.

Supports local USB devices (via libusb) and remote devices (via USB/IP).
"""

from serial_pyusb.serial import Serial

# Auto-register the pyusb:// URL handler with pyserial on import.
import importlib as _importlib
_serial_pkg = _importlib.import_module("serial")
_HANDLER_PACKAGE = "serial_pyusb.urlhandler"
if _HANDLER_PACKAGE not in _serial_pkg.protocol_handler_packages:
    _serial_pkg.protocol_handler_packages.append(_HANDLER_PACKAGE)

__all__ = ["Serial"]
