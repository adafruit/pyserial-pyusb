"""Silicon Labs CP210x USB-to-UART driver."""

import struct

import usb.core

from serial_pyusb.drivers.base import USBSerialDriver

# CP210x vendor-specific request codes
_IFC_ENABLE = 0x00
_SET_LINE_CTL = 0x03
_SET_FLOW = 0x13
_SET_MHS = 0x07
_GET_MDMSTS = 0x08
_SET_BAUDRATE = 0x1E

# Line control encoding
_DATA_BITS = {5: 0x0500, 6: 0x0600, 7: 0x0700, 8: 0x0800}
_PARITY = {"N": 0x0000, "O": 0x0010, "E": 0x0020, "M": 0x0030, "S": 0x0040}
_STOP_BITS = {1: 0x0000, 1.5: 0x0100, 2: 0x0200}

# Modem handshake bits
_DTR_ON = 0x0101
_DTR_OFF = 0x0100
_RTS_ON = 0x0202
_RTS_OFF = 0x0200

# Modem status bits
_CTS = 0x10
_DSR = 0x20
_RI = 0x40
_DCD = 0x80

# Known CP210x VID/PIDs
_VID = 0x10C4
_PIDS = {0xEA60, 0xEA61, 0xEA70, 0xEA80}


class CP210xDriver(USBSerialDriver):
    """Driver for Silicon Labs CP210x USB-to-UART bridges."""

    def __init__(self, dev: usb.core.Device):
        self._intf = 0
        super().__init__(dev)

    def _ctrl(self, request, value=0, data=None):
        """Send a vendor-specific control transfer to the CP210x."""
        if self.logger:
            self.logger.debug(
                "cp210x ctrl_out req=0x%02x val=0x%04x data=%s",
                request, value, data.hex() if data else None,
            )
        if data is not None:
            self.dev.ctrl_transfer(0x41, request, value, self._intf, data, timeout=1000)
        else:
            self.dev.ctrl_transfer(0x41, request, value, self._intf, timeout=1000)

    def _ctrl_in(self, request, length, value=0):
        """Read a vendor-specific control transfer from the CP210x."""
        result = self.dev.ctrl_transfer(0xC1, request, value, self._intf, length, timeout=1000)
        if self.logger:
            self.logger.debug(
                "cp210x ctrl_in req=0x%02x val=0x%04x result=%s",
                request, value, bytes(result).hex(),
            )
        return result

    def open(self):
        self._ctrl(_IFC_ENABLE, 0x0001)

    def close(self):
        self._ctrl(_IFC_ENABLE, 0x0000)

    def set_baudrate(self, baudrate: int):
        payload = struct.pack("<I", baudrate)
        self._ctrl(_SET_BAUDRATE, data=payload)

    def set_line_params(self, bytesize: int, parity: str, stopbits: float):
        value = _DATA_BITS.get(bytesize, 0x0800) | _PARITY.get(parity, 0) | _STOP_BITS.get(stopbits, 0)
        self._ctrl(_SET_LINE_CTL, value)

    def set_dtr(self, state: bool):
        self._ctrl(_SET_MHS, _DTR_ON if state else _DTR_OFF)

    def set_rts(self, state: bool):
        self._ctrl(_SET_MHS, _RTS_ON if state else _RTS_OFF)

    def get_modem_status(self) -> dict:
        data = self._ctrl_in(_GET_MDMSTS, 1)
        status = data[0]
        return {
            "cts": bool(status & _CTS),
            "dsr": bool(status & _DSR),
            "ri": bool(status & _RI),
            "cd": bool(status & _DCD),
        }

    def set_break(self, state: bool):
        # CP210x SET_BREAK: request 0x05, wValue 1=on 0=off
        self._ctrl(0x05, 0x0001 if state else 0x0000)

    @classmethod
    def matches(cls, dev: usb.core.Device) -> bool:
        return dev.idVendor == _VID and dev.idProduct in _PIDS
