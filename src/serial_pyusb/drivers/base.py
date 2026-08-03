"""Base class for USB serial drivers."""

import logging

import usb.core
import usb.util

logger = logging.getLogger(__name__)


class USBSerialDriver:
    """Abstract base for USB serial device drivers.

    Subclasses implement the vendor-specific USB control transfers needed to
    configure baud rate, line parameters, and modem control signals for a
    particular USB-to-serial chip.
    """

    def __init__(self, dev: usb.core.Device):
        self.dev = dev
        self.logger = None
        self._ep_in = None
        self._ep_out = None
        self._find_endpoints()

    def _find_endpoints(self):
        """Locate bulk IN and OUT endpoints on the data interface."""
        cfg = self.dev.get_active_configuration()
        intf = self._get_data_interface(cfg)
        for ep in intf:
            direction = usb.util.endpoint_direction(ep.bEndpointAddress)
            ep_type = usb.util.endpoint_type(ep.bmAttributes)
            if ep_type == usb.util.ENDPOINT_TYPE_BULK:
                if direction == usb.util.ENDPOINT_IN:
                    self._ep_in = ep.bEndpointAddress
                elif direction == usb.util.ENDPOINT_OUT:
                    self._ep_out = ep.bEndpointAddress
        if self._ep_in is None or self._ep_out is None:
            raise usb.core.USBError("Could not find bulk IN/OUT endpoints")

    def _get_data_interface(self, cfg):
        """Return the USB interface that carries serial data.

        Override in subclasses if the data interface is not interface 0.
        """
        return cfg[(0, 0)]

    # -- Methods subclasses must implement --

    def open(self):
        """Enable the serial interface on the device."""
        raise NotImplementedError

    def close(self):
        """Disable the serial interface on the device."""
        raise NotImplementedError

    def set_baudrate(self, baudrate: int):
        raise NotImplementedError

    def set_line_params(self, bytesize: int, parity: str, stopbits: float):
        """Configure data bits, parity, and stop bits."""
        raise NotImplementedError

    def set_dtr(self, state: bool):
        raise NotImplementedError

    def set_rts(self, state: bool):
        raise NotImplementedError

    def get_modem_status(self) -> dict:
        """Return dict with bool keys: cts, dsr, ri, cd."""
        return {"cts": True, "dsr": True, "ri": False, "cd": True}

    def set_break(self, state: bool):
        pass

    # -- Data transfer --

    def write(self, data: bytes, timeout: int = 0) -> int:
        logger.debug("USBSerialDriver.write: ep=0x%02x len=%d timeout=%d", self._ep_out, len(data), timeout)
        return self.dev.write(self._ep_out, data, timeout=timeout)

    def read(self, size: int, timeout: int = 0) -> bytes:
        logger.debug("USBSerialDriver.read: ep=0x%02x size=%d timeout=%d", self._ep_in, size, timeout)
        return bytes(self.dev.read(self._ep_in, size, timeout=timeout))

    @classmethod
    def matches(cls, dev: usb.core.Device) -> bool:
        """Return True if this driver can handle the given USB device."""
        raise NotImplementedError
