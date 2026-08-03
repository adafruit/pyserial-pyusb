"""Silicon Labs CP210x USB-to-UART driver."""

import logging
import struct

import usb.core

from serial_pyusb.drivers.base import USBSerialDriver

logger = logging.getLogger(__name__)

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

# Modem handshake (SET_MHS) wValue encoding:
#   bit 0  — DTR mask  (1 = update DTR)
#   bit 1  — RTS mask  (1 = update RTS)
#   bit 8  — DTR state (1 = active / TTL HIGH)
#   bit 9  — RTS state (1 = active / TTL HIGH)
#
# Single-signal masks: update ONLY one pin, leaving the other at its
# current hardware level.  This matches the Linux kernel cp210x driver's
# cp210x_set_dtr / cp210x_set_rts callbacks and is what esptool's
# ClassicReset relies on — setDTR(True) must change BOOT without
# disturbing EN, so that a subsequent setRTS(False) can raise EN while
# BOOT is already low.
_DTR_ON = 0x0101
_DTR_OFF = 0x0100
_RTS_ON = 0x0202
_RTS_OFF = 0x0200

# Combined mask: update both DTR and RTS atomically in ONE transfer.
# This matches the kernel's cp210x_tiocmset (TIOCMSET) path, which
# esptool's UnixTightReset uses via _setDTRandRTS().  The auto-reset
# circuit needs the (DTR=0,RTS=1)→(DTR=1,RTS=0) transition to happen
# in a single SET_MHS so EN rises at the same instant BOOT falls; the
# EN pin's RC delay then guarantees BOOT is low before EN crosses the
# strapping sample threshold.  Splitting it into two transfers releases
# EN with BOOT still high and the chip boots normally instead of entering
# the ROM bootloader.
_MHS_MASK_BOTH = 0x0300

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
        self.dev = dev
        self.logger = None
        self._ep_out = None
        self._ep_in = None
        # Track current modem handshake state so that set_dtr / set_rts
        # always send both signals atomically in a single SET_MHS.
        # Default to True (active) — matches CP210x power-on defaults
        # and pyserial's SerialBase._dtr_state / _rts_state defaults.
        self._dtr = True
        self._rts = True
        self._find_endpoints()
        logger.debug("CP210x: discovered endpoints OUT=0x%02x IN=0x%02x", self._ep_out, self._ep_in)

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

    # Per-session monotonic clock offset so logs from different sessions
    # can be correlated with bridge logs.
    _session_start = None

    @classmethod
    def _ts(cls):
        """Microsecond timestamp for correlating with bridge logs."""
        if cls._session_start is None:
            import time
            cls._session_start = time.monotonic()
        import time
        return time.monotonic() - cls._session_start

    def _log_ctrl(self, direction, request, value, data_or_result):
        """One-line summary log for every control transfer."""
        import logging as _logging
        _logger = self.logger or _logging.getLogger(__name__)
        if not _logger.isEnabledFor(_logging.DEBUG):
            return
        ts = self._ts()
        arrow = "→" if direction == "out" else "←"
        extra = ""
        if isinstance(data_or_result, bytes) and data_or_result:
            extra = f" data={data_or_result.hex()}"
        _logger.debug(
            "[%09.6f] %s SETUP 0x%02x val=0x%04x%s",
            ts, arrow, request, value, extra,
        )

    def open(self):
        self._ctrl(_IFC_ENABLE, 0x0001)
        # Disable all flow control (hardware and software), matching the
        # Linux kernel's cp210x_open behaviour.  Without an explicit
        # SET_FLOW the CP210x may retain flow-control state from a
        # previous session, which can cause the chip to ignore manual
        # DTR/RTS changes via SET_MHS.
        self._set_flow_control()

    def _set_flow_control(self):
        """Disable all flow control on the CP210x.

        Sends a SET_FLOW command with 16 zero bytes: no CTS/RTS,
        no DTR/DSR, no XON/XOFF.  The CP2102N supports the 16-byte
        format; older CP210x parts use a 6-byte format.  For
        simplicity we only send 16-byte — if the device doesn't
        support it the control transfer will STALL and we ignore
        the error.
        """
        try:
            self._ctrl(_SET_FLOW, data=b'\x00' * 16)
        except usb.core.USBError:
            pass

    def close(self):
        try:
            self._ctrl(_IFC_ENABLE, 0x0000)
        except Exception:
            # If the USB/IP connection is already broken, _ctrl() will
            # trigger _reopen() which wastes a connection slot on the
            # bridge.  Suppress the error so the caller can tear down
            # the backend without churning new TCP connections.
            pass

    def set_baudrate(self, baudrate: int):
        payload = struct.pack("<I", baudrate)
        self._ctrl(_SET_BAUDRATE, data=payload)

    def set_line_params(self, bytesize: int, parity: str, stopbits: float):
        value = _DATA_BITS.get(bytesize, 0x0800) | _PARITY.get(parity, 0) | _STOP_BITS.get(stopbits, 0)
        self._ctrl(_SET_LINE_CTL, value)

    def set_dtr(self, state: bool):
        """Update ONLY DTR, leaving RTS at its current hardware level.

        Uses mask 0x01 so the CP210x doesn't touch the RTS/EN pin.  This
        is essential for esptool's ClassicReset, which sets BOOT (DTR)
        low while EN (RTS) is still low, then raises EN separately.
        """
        self._dtr = state
        self._ctrl(_SET_MHS, _DTR_ON if state else _DTR_OFF)
        self._ctrl_in(_GET_MDMSTS, 1)

    def set_rts(self, state: bool):
        """Update ONLY RTS, leaving DTR at its current hardware level.

        Uses mask 0x02 so the CP210x doesn't touch the DTR/BOOT pin.
        """
        self._rts = state
        self._ctrl(_SET_MHS, _RTS_ON if state else _RTS_OFF)
        self._ctrl_in(_GET_MDMSTS, 1)

    def set_dtr_rts(self, dtr: bool, rts: bool):
        """Update DTR and RTS atomically in a single SET_MHS command.

        Uses mask 0x03 (both).  This is the combined path that esptool's
        UnixTightReset needs (via _setDTRandRTS) so that the EN/BOOT
        cross-coupled auto-reset circuit sees EN rise and BOOT fall in
        one transfer — the only sequence that reliably enters the ROM
        bootloader on ESP32-C61 (and other Espressif) dev kits.
        """
        self._dtr = dtr
        self._rts = rts
        value = _MHS_MASK_BOTH
        if dtr:
            value |= 0x0001
        if rts:
            value |= 0x0002
        self._ctrl(_SET_MHS, value)
        # Read back modem status, matching the kernel's
        # cp210x_update_mctrl.  Some CP210x revisions need a follow-up
        # control transfer to commit the output change.
        self._ctrl_in(_GET_MDMSTS, 1)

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

    def _log(self):
        return self.logger or logger

    # Maximum bytes per USB bulk transfer over USB/IP.  Larger writes
    # (e.g. esptool's 16 KiB compressed flash blocks) overflow the
    # ESP32 USB/IP bridge's internal buffers and drop the TCP connection.
    # Match the Linux kernel cp210x driver's bulk_out_size (256 bytes)
    # so each CMD_SUBMIT payload mirrors what a native host sends.
    _WRITE_CHUNK_SIZE = 256

    def write(self, data: bytes, timeout: int = 0) -> int:
        self._log().debug("cp210x write: len=%d timeout=%d ep=0x%02x", len(data), timeout, self._ep_out)
        total = 0
        chunk_size = self._WRITE_CHUNK_SIZE
        for off in range(0, len(data), chunk_size):
            chunk = data[off:off + chunk_size]
            written = self.dev.write(self._ep_out, chunk, timeout=timeout)
            total += written
            if written < len(chunk):
                break
        return total

    def read(self, size: int, timeout: int = 0) -> bytes:
        self._log().debug("cp210x read: size=%d timeout=%d ep=0x%02x", size, timeout, self._ep_in)
        return bytes(self.dev.read(self._ep_in, size, timeout=timeout))

    @classmethod
    def matches(cls, dev: usb.core.Device) -> bool:
        return dev.idVendor == _VID and dev.idProduct in _PIDS
