"""Standard USB CDC ACM serial driver."""

import struct

import usb.core
import usb.util

from serial_pyusb.drivers.base import USBSerialDriver

# CDC class requests
_SET_LINE_CODING = 0x20
_GET_LINE_CODING = 0x21
_SET_CONTROL_LINE_STATE = 0x22
_SEND_BREAK = 0x23

# Line coding: parity
_PARITY = {"N": 0, "O": 1, "E": 2, "M": 3, "S": 4}

# Line coding: stop bits
_STOP_BITS = {1: 0, 1.5: 1, 2: 2}

# USB CDC interface class/subclass
_CDC_CLASS = 0x02
_CDC_ACM_SUBCLASS = 0x02
_CDC_DATA_CLASS = 0x0A


class CDCACMDriver(USBSerialDriver):
    """Driver for standard USB CDC ACM serial devices."""

    def __init__(self, dev: usb.core.Device):
        self._ctrl_intf = 0
        self._data_intf = 1
        self._dtr = False
        self._rts = False
        self._baudrate = 9600
        self._stop_val = 0
        self._parity_val = 0
        self._data_bits = 8
        super().__init__(dev)
        self._detect_interfaces()

    def _detect_interfaces(self):
        """Find the CDC control and data interfaces from descriptors."""
        try:
            cfg = self.dev.get_active_configuration()
        except usb.core.USBError:
            self.dev.set_configuration()
            cfg = self.dev.get_active_configuration()
        for intf in cfg:
            if (intf.bInterfaceClass == _CDC_CLASS and
                    intf.bInterfaceSubClass == _CDC_ACM_SUBCLASS):
                self._ctrl_intf = intf.bInterfaceNumber
            elif intf.bInterfaceClass == _CDC_DATA_CLASS:
                self._data_intf = intf.bInterfaceNumber

    def _get_data_interface(self, cfg):
        return cfg[(self._data_intf, 0)]

    def _send_line_state(self):
        """Send SET_CONTROL_LINE_STATE with current DTR/RTS."""
        value = (int(self._dtr)) | (int(self._rts) << 1)
        if self.logger:
            self.logger.debug("cdc_acm SET_CONTROL_LINE_STATE val=0x%04x (DTR=%s RTS=%s)", value, self._dtr, self._rts)
        self.dev.ctrl_transfer(
            0x21, _SET_CONTROL_LINE_STATE, value, self._ctrl_intf, timeout=1000
        )

    def open(self):
        self._dtr = True
        self._rts = True
        self._send_line_state()

    def close(self):
        self._dtr = False
        self._rts = False
        self._send_line_state()

    def _send_line_coding(self):
        """Send SET_LINE_CODING with current cached values."""
        payload = struct.pack(
            "<IBBB",
            self._baudrate,
            self._stop_val,
            self._parity_val,
            self._data_bits,
        )
        if self.logger:
            self.logger.debug(
                "cdc_acm SET_LINE_CODING baud=%d stop=%d parity=%d bits=%d payload=%s",
                self._baudrate, self._stop_val, self._parity_val, self._data_bits,
                payload.hex(),
            )
        self.dev.ctrl_transfer(
            0x21, _SET_LINE_CODING, 0, self._ctrl_intf, payload, timeout=1000
        )

    def set_baudrate(self, baudrate: int):
        self._baudrate = baudrate
        self._send_line_coding()

    def set_line_params(self, bytesize: int, parity: str, stopbits: float):
        self._stop_val = _STOP_BITS.get(stopbits, 0)
        self._parity_val = _PARITY.get(parity, 0)
        self._data_bits = bytesize
        self._send_line_coding()

    def set_dtr(self, state: bool):
        self._dtr = state
        self._send_line_state()

    def set_rts(self, state: bool):
        self._rts = state
        self._send_line_state()

    def set_dtr_rts(self, dtr: bool, rts: bool):
        """Set both DTR and RTS in a single SET_CONTROL_LINE_STATE.

        CDC ACM has no per-line mask (the wValue always carries both
        bits), so this is the natural atomic combined path.
        """
        self._dtr = dtr
        self._rts = rts
        self._send_line_state()

    def set_break(self, state: bool):
        # SEND_BREAK: wValue = duration in ms, 0xFFFF = on until cleared, 0 = off
        value = 0xFFFF if state else 0x0000
        if self.logger:
            self.logger.debug("cdc_acm SEND_BREAK val=0x%04x", value)
        self.dev.ctrl_transfer(
            0x21, _SEND_BREAK, value, self._ctrl_intf, timeout=1000
        )

    @classmethod
    def matches(cls, dev: usb.core.Device) -> bool:
        """Match any device with a CDC ACM interface."""
        try:
            cfg = dev.get_active_configuration()
        except usb.core.USBError:
            try:
                dev.set_configuration()
                cfg = dev.get_active_configuration()
            except usb.core.USBError:
                return False
        for intf in cfg:
            if (intf.bInterfaceClass == _CDC_CLASS and
                    intf.bInterfaceSubClass == _CDC_ACM_SUBCLASS):
                return True
        return False
