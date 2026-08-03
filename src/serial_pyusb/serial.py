"""Pyserial Serial class backed by pyusb.

URL format:
    pyusb://host[:port]/VID:PID[?serial=X&instance=N&logging=LEVEL]
    pyusb:///direct/VID:PID[?serial=X&instance=N&logging=LEVEL]

Remote examples (via USB/IP):
    pyusb://192.168.1.20/10c4:ea60
    pyusb://192.168.1.20:3240/10c4:ea60?serial=0001
    pyusb://192.168.1.20/10c4:ea60?logging=debug

Local examples (direct via libusb):
    pyusb:///direct/10c4:ea60
    pyusb:///direct/10c4:ea60?serial=0001&instance=1
"""

import errno
import logging
import time
import urllib.parse

import usb.core
import usb.util

from serial.serialutil import (
    SerialBase,
    SerialException,
    PortNotOpenError,
    to_bytes,
)

logger = logging.getLogger(__name__)

from serial_pyusb.drivers.cp210x import CP210xDriver
from serial_pyusb.drivers.cdc_acm import CDCACMDriver

LOGGER_NAME = "pySerial.pyusb"

# Driver classes in priority order (most specific first)
_DRIVERS = [CP210xDriver, CDCACMDriver]


def _select_driver(dev):
    """Auto-select a driver for the given USB device."""
    for cls in _DRIVERS:
        if cls.matches(dev):
            return cls(dev)
    raise SerialException(
        f"No driver found for USB device "
        f"{dev.idVendor:04x}:{dev.idProduct:04x}"
    )


class Serial(SerialBase):
    """Pyserial port backed by a USB serial device via pyusb."""

    BAUDRATES = (
        50, 75, 110, 134, 150, 200, 300, 600, 1200, 1800, 2400, 4800,
        9600, 19200, 38400, 57600, 115200, 230400, 460800, 500000,
        576000, 921600, 1000000, 1152000, 1500000, 2000000, 2500000,
        3000000, 3500000, 4000000,
    )

    # Minimum USB bulk read size — USB bulk transfers deliver whole
    # packets, so requesting fewer bytes than the device sends causes
    # EOVERFLOW.  64 bytes matches the full-speed bulk max packet size.
    _USB_READ_SIZE = 64

    def __init__(self, *args, **kwargs):
        self._backend = None
        self._usb_dev = None
        self._driver = None
        self._driver_cls = None
        self.logger = logger  # use module-level logger by default
        self._last_baudrate = None
        self._last_line_params = None
        self._read_buf = bytearray()
        super().__init__(*args, **kwargs)

    def open(self):
        if self.is_open:
            raise SerialException("Port is already open.")
        if self._port is None:
            raise SerialException("Port must be configured before it can be used.")

        params = self._parse_url(self.portstr)
        logger.debug("Serial.open: portstr=%r host=%r vid=0x%04x pid=0x%04x",
                     self.portstr, params.get("host"), params.get("vid"), params.get("pid"))

        if self._backend is not None:
            # Reopen after close — use reconnect logic which reuses the
            # existing connection instead of opening a new one
            # (USB/IP servers are often single-connection).
            self.is_open = True
            self._reconnect_driver()
            # Only restore DTR/RTS if the caller wants automatic control.
            # When _AUTO_RECONNECT is False (e.g. esptool --before=no-reset),
            # the caller manages DTR/RTS manually and toggling them here
            # would reset the chip out of the stub flasher.
            if self._AUTO_RECONNECT:
                if not self._dsrdtr:
                    self._update_dtr_state()
                if not self._rtscts:
                    self._update_rts_state()
            return

        if params["host"] is not None:
            from usbip_backend import get_backend
            self._backend = get_backend(params["host"], port=params["port"])
        else:
            self._backend = None  # use default pyusb backend (libusb)

        find_kwargs = {
            "idVendor": params["vid"],
            "idProduct": params["pid"],
        }
        if self._backend is not None:
            find_kwargs["backend"] = self._backend
        if params["serial"] is not None:
            find_kwargs["serial_number"] = params["serial"]

        # Find matching device(s)
        instance = params["instance"]
        if instance > 0:
            devs = list(usb.core.find(find_all=True, **find_kwargs))
            if instance >= len(devs):
                raise SerialException(
                    f"USB device {params['vid']:04x}:{params['pid']:04x} "
                    f"instance {instance} not found "
                    f"({len(devs)} device(s) available)"
                )
            self._usb_dev = devs[instance]
        else:
            self._usb_dev = usb.core.find(**find_kwargs)

        if self._usb_dev is None:
            raise SerialException(
                f"USB device {params['vid']:04x}:{params['pid']:04x} not found"
            )

        self._driver = _select_driver(self._usb_dev)
        self._driver_cls = type(self._driver)
        self._driver.logger = self.logger
        if self.logger:
            self.logger.info(
                "opened %04x:%04x using %s",
                self._usb_dev.idVendor, self._usb_dev.idProduct,
                type(self._driver).__name__,
            )
        self._driver.open()
        self.is_open = True
        self._reconfigure_port()
        if not self._dsrdtr:
            self._update_dtr_state()
        if not self._rtscts:
            self._update_rts_state()

    def close(self):
        was_open = self.is_open
        if was_open:
            try:
                self._driver.close()
            except Exception:
                pass
            self._driver = None
            self.is_open = False
        # Release the backend's TCP socket(s) to the USB/IP bridge.
        # _UsbipConnection and USBIPBackend hold each other in a
        # reference cycle, so leaving cleanup to GC lets sockets
        # accumulate on the bridge until ENFILE. Reopen still works:
        # _get_conn re-imports a fresh socket on demand. _backend
        # and _usb_dev references are kept so reopen can rebuild
        # the driver without rerunning device discovery.
        #
        # Always close the backend even if open() failed partway
        # through (e.g. driver init timed out) — otherwise the
        # TCP socket is leaked because is_open was never set.
        backend = self._backend
        if backend is not None and hasattr(backend, "close"):
            try:
                backend.close()
            except Exception:
                pass
        if not was_open:
            # Don't keep a dead backend around for a "reopen" that
            # will never succeed.  Clear _usb_dev too so a fresh
            # open() re-discovers the device.
            self._backend = None
            self._usb_dev = None
        super().close()

    def _reconfigure_port(self):
        if not self.is_open:
            return
        if self._baudrate != self._last_baudrate:
            self._driver.set_baudrate(self._baudrate)
            self._last_baudrate = self._baudrate
        line_params = (self._bytesize, self._parity, self._stopbits)
        if line_params != self._last_line_params:
            self._driver.set_line_params(*line_params)
            self._last_line_params = line_params

    def _parse_url(self, url):
        """Parse a pyusb:// URL and return a dict of connection parameters.

        Formats:
            pyusb://host[:port]/VID:PID[?serial=X&instance=N&logging=LEVEL]
            pyusb:///direct/VID:PID[?serial=X&instance=N&logging=LEVEL]
        """
        parts = urllib.parse.urlsplit(url)
        if parts.scheme == "usbip":
            raise SerialException(
                'The usbip:// scheme has been replaced by pyusb://. '
                'Use pyusb://host[:port]/VID:PID instead of usbip://host/busid'
            )
        if parts.scheme != "pyusb":
            raise SerialException(
                f'Expected URL starting with "pyusb://", got {parts.scheme!r}'
            )

        query = urllib.parse.parse_qs(parts.query)

        # Logging setup
        if "logging" in query:
            level_name = query["logging"][0].upper()
            level = getattr(logging, level_name, None)
            if level is not None:
                self.logger = logging.getLogger(LOGGER_NAME)
                self.logger.setLevel(level)
                logging.basicConfig()

        host = parts.hostname or None
        port = parts.port or 3240

        path = parts.path.lstrip("/")

        # Local/direct mode: pyusb:///direct/VID:PID
        if path.startswith("direct/"):
            if host is not None:
                raise SerialException(
                    f'"direct" mode cannot be used with a host: {url}'
                )
            host = None
            vid_pid = path[len("direct/"):]
        elif host is not None:
            # Remote mode: pyusb://host/VID:PID
            vid_pid = path
        else:
            raise SerialException(
                f'Expected a host or "direct/" prefix. '
                f'Format: pyusb://host/VID:PID or pyusb:///direct/VID:PID'
            )

        # Parse VID:PID
        if ":" not in vid_pid:
            raise SerialException(
                f"Expected VID:PID in URL path, got {vid_pid!r}"
            )
        try:
            vid_str, pid_str = vid_pid.split(":", 1)
            vid = int(vid_str, 16)
            pid = int(pid_str, 16)
        except ValueError:
            raise SerialException(
                f"Invalid VID:PID {vid_pid!r} — expected hex values like 10c4:ea60"
            )

        serial = query.get("serial", [None])[0]
        instance = int(query.get("instance", [0])[0])

        return {
            "host": host,
            "port": port,
            "vid": vid,
            "pid": pid,
            "serial": serial,
            "instance": instance,
        }

    # -- Reconnect handling --

    # Maximum time (seconds) to wait for a device to re-enumerate after
    # a disconnect (e.g. ESP32 resetting into bootloader mode).
    _RECONNECT_TIMEOUT = 5.0
    _RECONNECT_INTERVAL = 0.1

    # When False, read/write errors propagate to the caller instead of
    # silently opening a new TCP connection to the USB/IP server. Useful
    # when flashing through an on-board USB-UART (e.g. CP2102N) whose own
    # USB device doesn't disappear during the DUT reset -- the caller's
    # higher-level retry (e.g. esptool's connect_attempts) handles
    # recovery without churning fresh imports on the bridge.
    _AUTO_RECONNECT = True

    def _is_connection_error(self, exc):
        """Return True if the USBError indicates a broken connection."""
        msg = str(exc).lower()
        return any(k in msg for k in ("connection closed", "receive timeout",
                                       "send failed", "receive failed"))

    def _clear_backend_cache(self):
        """Clear cached descriptors so the driver reads fresh ones."""
        if self._backend is not None and hasattr(self._backend, "_cache"):
            self._backend._cache.clear()

    def _reconnect_driver(self):
        """Rebuild the driver after a disconnect.

        For USB/IP backends, the backend's _reopen() (triggered on the
        next submit()) handles the TCP reconnect and re-import
        automatically.  We just need to rebuild the driver so it picks
        up fresh endpoint info, then reconfigure baud/line params.

        Does NOT call driver.open() or touch modem control lines -- the
        caller (esptool reset logic) is in charge of DTR/RTS sequencing.
        """
        driver_cls = self._driver_cls or type(self._driver)
        self._clear_backend_cache()
        deadline = time.monotonic() + self._RECONNECT_TIMEOUT
        while True:
            try:
                self._driver = driver_cls(self._usb_dev)
                self._driver.logger = self.logger
                self._last_baudrate = None
                self._last_line_params = None
                self._read_buf.clear()
                self._reconfigure_port()
                if self.logger:
                    self.logger.info("reconnected")
                return
            except (usb.core.USBError, SerialException) as e:
                if time.monotonic() >= deadline:
                    raise SerialException(
                        f"Device did not recover within "
                        f"{self._RECONNECT_TIMEOUT}s: {e}"
                    )
                if self.logger:
                    self.logger.debug("reconnect attempt failed: %s, retrying...", e)
                self._clear_backend_cache()
                time.sleep(self._RECONNECT_INTERVAL)

    # -- Read / Write --

    def read(self, size=1):
        if not self.is_open:
            raise PortNotOpenError()
        if size == 0:
            return b""

        # Convert pyserial timeout convention to USB timeout in ms.
        # None = blocking (very long timeout), 0 = non-blocking, float = seconds
        if self._timeout is None:
            usb_timeout = 0  # pyusb 0 = unlimited
        elif self._timeout == 0:
            usb_timeout = 1  # minimal non-blocking
        else:
            usb_timeout = int(self._timeout * 1000)

        data = bytearray()
        # Return buffered data first
        if self._read_buf:
            n = min(size, len(self._read_buf))
            data.extend(self._read_buf[:n])
            del self._read_buf[:n]

        while len(data) < size:
            # Always read at least _USB_READ_SIZE to avoid EOVERFLOW
            # on USB bulk endpoints.
            read_size = max(size - len(data), self._USB_READ_SIZE)
            try:
                chunk = self._driver.read(read_size, timeout=usb_timeout)
                needed = size - len(data)
                data.extend(chunk[:needed])
                if len(chunk) > needed:
                    self._read_buf.extend(chunk[needed:])
            except usb.core.USBTimeoutError:
                break
            except usb.core.USBError as e:
                if "timeout" in str(e).lower():
                    break
                if self._is_connection_error(e):
                    if not self._AUTO_RECONNECT:
                        raise SerialException(f"USB read error: {e}")
                    if self.logger:
                        self.logger.info("read: connection lost, reconnecting...")
                    self._reconnect_driver()
                    continue
                raise SerialException(f"USB read error: {e}")
            # After first chunk, don't block waiting for more
            if self._timeout is not None:
                break
        if self.logger:
            self.logger.debug("read %d bytes: %s", len(data), data.hex())
        return bytes(data)

    def write(self, data):
        if not self.is_open:
            raise PortNotOpenError()
        data = to_bytes(data)
        if not data:
            return 0

        if self._write_timeout is None:
            usb_timeout = 0
        elif self._write_timeout == 0:
            usb_timeout = 1
        else:
            usb_timeout = int(self._write_timeout * 1000)

        self.logger.debug("write %d bytes: %s", len(data), data.hex())
        try:
            return self._driver.write(data, timeout=usb_timeout)
        except usb.core.USBError as e:
            if self._is_connection_error(e):
                if not self._AUTO_RECONNECT:
                    raise SerialException(f"USB write error: {e}")
                self.logger.info("write: connection lost, reconnecting...")
                self._reconnect_driver()
                return self._driver.write(data, timeout=usb_timeout)
            raise SerialException(f"USB write error: {e}")

    @property
    def in_waiting(self):
        if not self.is_open:
            raise PortNotOpenError()
        # Report any bytes already buffered from a previous USB bulk read.
        return len(self._read_buf)

    def reset_input_buffer(self):
        if not self.is_open:
            raise PortNotOpenError()
        # Clear the internal read buffer so that stale data from a
        # previous bulk read does not contaminate the next caller.
        self._read_buf.clear()

    def reset_output_buffer(self):
        if not self.is_open:
            raise PortNotOpenError()

    def fileno(self):
        raise OSError(errno.ENOTTY, "pyusb serial port has no file descriptor")

    def setDTR(self, state):
        self.dtr = state

    def setRTS(self, state):
        self.rts = state

    def setDTRandRTS(self, dtr=False, rts=False):
        """Set DTR and RTS atomically in a single control transfer.

        This is the pyusb equivalent of the TIOCMSET ioctl that
        esptool's UnixTightReset._setDTRandRTS uses on real tty ports.
        Atomic combined writes are required for the ESP32 auto-reset
        circuit: the EN/BOOT strapping transition must happen in one
        SET_MHS so EN rises at the same instant BOOT falls.
        """
        if not self.is_open:
            raise PortNotOpenError()
        # Keep pyserial's tracked state in sync.
        self._dtr_state = bool(dtr)
        self._rts_state = bool(rts)
        try:
            self._driver.set_dtr_rts(bool(dtr), bool(rts))
        except usb.core.USBError as e:
            if self._is_connection_error(e) and self._AUTO_RECONNECT:
                self._reconnect_driver()
                self._driver.set_dtr_rts(bool(dtr), bool(rts))
            else:
                raise

    def flush(self):
        if not self.is_open:
            return

    # -- Modem control lines --

    def _update_rts_state(self):
        if self.is_open:
            try:
                self._driver.set_rts(self._rts_state)
            except usb.core.USBError as e:
                if self._is_connection_error(e) and self._AUTO_RECONNECT:
                    self._reconnect_driver()
                    self._driver.set_rts(self._rts_state)
                else:
                    raise

    def _update_dtr_state(self):
        if self.is_open:
            try:
                self._driver.set_dtr(self._dtr_state)
            except usb.core.USBError as e:
                if self._is_connection_error(e) and self._AUTO_RECONNECT:
                    self._reconnect_driver()
                    self._driver.set_dtr(self._dtr_state)
                else:
                    raise

    def _update_break_state(self):
        if self.is_open:
            try:
                self._driver.set_break(self._break_state)
            except usb.core.USBError as e:
                if self._is_connection_error(e):
                    self._reconnect_driver()
                    self._driver.set_break(self._break_state)
                else:
                    raise

    @property
    def pid(self):
        if self._usb_dev is not None:
            return self._usb_dev.idProduct
        return None

    @property
    def vid(self):
        if self._usb_dev is not None:
            return self._usb_dev.idVendor
        return None

    @property
    def cts(self):
        if not self.is_open:
            raise PortNotOpenError()
        return self._driver.get_modem_status()["cts"]

    @property
    def dsr(self):
        if not self.is_open:
            raise PortNotOpenError()
        return self._driver.get_modem_status()["dsr"]

    @property
    def ri(self):
        if not self.is_open:
            raise PortNotOpenError()
        return self._driver.get_modem_status()["ri"]

    @property
    def cd(self):
        if not self.is_open:
            raise PortNotOpenError()
        return self._driver.get_modem_status()["cd"]
