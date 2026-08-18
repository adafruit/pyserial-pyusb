# pyserial-pyusb

Pyserial backend for USB serial devices via pyusb. Implements CDC ACM and CP210x
on top of PyUSB and exposes them as a normal `serial.Serial` object, so existing
pyserial code can talk to a device over USB/IP without the Linux kernel's vhci
client.

## Features

- CDC ACM and CP210x drivers over PyUSB
- `pyusb://` pyserial URL handler, registered automatically on import
- Remote devices via [pyusb-usbip-backend](https://github.com/adafruit/pyusb-usbip-backend)
- Local devices via libusb, using the `direct/` form
- Device selection by VID:PID, serial number, or instance index
- Reopen reuses the existing connection, since USB/IP servers are often
  single-connection

## Install

Install both from git. The `usbip` extra asks for
`pyusb-usbip-backend>=0.1.0`, but that version does not exist yet: PyPI has
only `0.0.1`, and the repository is versioned from git tags where `0.0.1` is
also the newest, so a source install reports `0.0.2.dev`. Until `0.1.0` is
tagged, `pip install pyserial-pyusb[usbip]` cannot resolve.

```bash
python -m pip install git+https://github.com/adafruit/pyusb-usbip-backend
python -m pip install git+https://github.com/adafruit/pyserial-pyusb
```

Requires Python 3.9 or newer, `pyserial>=3.5` and `pyusb>=1.3.1`.

## URL format

```
pyusb://host[:port]/VID:PID[?serial=X&instance=N&logging=LEVEL]
pyusb:///direct/VID:PID[?serial=X&instance=N&logging=LEVEL]
```

Remote, through a USB/IP server:

```
pyusb://192.168.1.20/10c4:ea60
pyusb://192.168.1.20:3240/10c4:ea60?serial=0001
pyusb://192.168.1.20/10c4:ea60?logging=debug
```

Local, through libusb:

```
pyusb:///direct/10c4:ea60
pyusb:///direct/10c4:ea60?serial=0001&instance=1
```

`direct/` cannot be combined with a host. The older `usbip://` scheme is
rejected with a message pointing at `pyusb://`.

## Usage

Importing the package registers the URL handler with pyserial, so no explicit
setup call is needed:

```python
import serial
import serial_pyusb  # registers the pyusb:// handler

ser = serial.serial_for_url("pyusb://10.42.0.203/2e8a:000a", timeout=3)
ser.write(b"\r\n")
print(ser.read(256))
ser.close()
```

That single import is also what makes `idf.py` and esptool work against a remote
device: register the handler in the same process, then pass a `pyusb://` URL
wherever a port is expected.

## Drivers

`CP210xDriver` is tried first, then `CDCACMDriver`. `CDCACMDriver` matches any
device exposing a CDC ACM interface and discovers its bulk endpoint pair from
the configuration descriptor, so a standard CDC device needs no configuration.

## Notes

- Reads are issued in at least 64-byte chunks to avoid `EOVERFLOW` on bulk
  endpoints, so a read can return more than requested into an internal buffer.
- `in_waiting` reports only that internal buffer and does not poll the device.
  Code that waits for `in_waiting` to become non-zero before reading will not
  see incoming data.

## Test scripts

`test_script/` contains small standalone programs used during development:
`check_device.py`, `check_endpoints.py` and `quick_sync.py`.
