#!/usr/bin/env python3
"""Reference flasher for the iHeater UART build (STM32 ROM bootloader, AN3155).

Needs pyserial; --enter also needs pymodbus 3.x:
  pip install "pymodbus>=3,<4" pyserial

Usage:
  python tools/link_flash.py COM5 firmware.bin [--enter] [--baud 115200]

--enter first writes 0xB007 to register 0x0102 over Modbus (target must be 0
and the heater at or below 50 °C), then talks to the ROM bootloader at 8E1.
Without --enter the board must already be in the ROM bootloader.

Only the pages the image needs are erased (never mass erase); pages 30 and 31
hold the calibration and the stored fault and are never touched.

Exit code 0 on success, 1 on a NACK, a timeout or another failure (the message
names the step), 2 on bad arguments or a bad image.
"""

import argparse
import sys
import time

FLASH_BASE = 0x08000000
PAGE_SIZE = 1024
MAX_IMAGE = 30720          # pages 0..29
LAST_PAGE = 29
RAM_BASE, RAM_END = 0x20000000, 0x20001800
VECTOR_END = 0x08007800    # reset vector must lie below the NVS page
CHUNK = 256

ACK, NACK, SYNC = 0x79, 0x1F, 0x7F
CMD_GET, CMD_GET_ID, CMD_READ, CMD_GO = 0x00, 0x02, 0x11, 0x21
CMD_WRITE, CMD_ERASE, CMD_EXT_ERASE = 0x31, 0x43, 0x44
EXPECTED_PID = 0x445

T_NORMAL, T_ERASE = 1.0, 10.0


class FlashError(Exception):
    pass


def check_image(data):
    """Raise FlashError unless data looks like a UART-build application image."""
    if not data:
        raise FlashError("image is empty")
    if len(data) > MAX_IMAGE:
        raise FlashError(f"image is {len(data)} B, over the {MAX_IMAGE} B limit")
    if len(data) < 8:
        raise FlashError("image is too short to hold a vector table")
    sp = int.from_bytes(data[0:4], "little")
    pc = int.from_bytes(data[4:8], "little")
    if not RAM_BASE <= sp <= RAM_END:
        raise FlashError(f"stack pointer 0x{sp:08X} is outside 0x{RAM_BASE:08X}..0x{RAM_END:08X}")
    if not FLASH_BASE <= pc < VECTOR_END:
        raise FlashError(f"reset vector 0x{pc:08X} is outside 0x{FLASH_BASE:08X}..0x{VECTOR_END:08X}")


def xor(data):
    out = 0
    for b in data:
        out ^= b
    return out


class Bootloader:
    def __init__(self, ser):
        self.ser = ser

    def _read(self, count, step, timeout=T_NORMAL):
        self.ser.timeout = timeout
        data = self.ser.read(count)
        if len(data) != count:
            raise FlashError(f"{step}: timeout (got {len(data)} of {count} bytes)")
        return data

    def _ack(self, step, timeout=T_NORMAL):
        b = self._read(1, step, timeout)[0]
        if b == NACK:
            raise FlashError(f"{step}: NACK")
        if b != ACK:
            raise FlashError(f"{step}: unexpected byte 0x{b:02X}")

    def _send(self, data):
        self.ser.write(bytes(data))
        self.ser.flush()

    def _command(self, cmd, step):
        self._send([cmd, cmd ^ 0xFF])
        self._ack(step)

    def _address(self, addr, step):
        raw = addr.to_bytes(4, "big")
        self._send(raw + bytes([xor(raw)]))
        self._ack(step)

    def sync(self, tries=20, gap=0.1):
        self.ser.timeout = gap
        for _ in range(tries):
            self.ser.reset_input_buffer()
            self.ser.write(bytes([SYNC]))
            self.ser.flush()
            reply = self.ser.read(1)
            if reply and reply[0] == ACK:
                return
            if reply and reply[0] == NACK:
                # An already-synced ROM NACKs a repeated 0x7F; Get confirms it.
                print("sync: ROM already synced (NACK); continuing")
                return
            time.sleep(gap)
        raise FlashError(f"sync: no ACK after {tries} tries")

    def get(self):
        self._command(CMD_GET, "get")
        n = self._read(1, "get")[0]
        body = self._read(n + 1, "get")  # version + n command bytes
        self._ack("get")
        return body[0], set(body[1:])

    def get_id(self):
        self._command(CMD_GET_ID, "get id")
        n = self._read(1, "get id")[0]
        pid = int.from_bytes(self._read(n + 1, "get id"), "big")
        self._ack("get id")
        return pid

    def erase(self, pages, extended):
        step = f"erase pages 0..{pages - 1}"
        if pages - 1 > LAST_PAGE:
            raise FlashError(f"{step}: refusing to erase beyond page {LAST_PAGE}")
        if extended:
            self._command(CMD_EXT_ERASE, step)
            body = (pages - 1).to_bytes(2, "big") + b"".join(p.to_bytes(2, "big") for p in range(pages))
        else:
            self._command(CMD_ERASE, step)
            body = bytes([pages - 1]) + bytes(range(pages))
        self._send(body + bytes([xor(body)]))
        self._ack(step, T_ERASE)

    def write(self, addr, data):
        step = f"write at 0x{addr:08X}"
        self._command(CMD_WRITE, step)
        self._address(addr, step)
        body = bytes([len(data) - 1]) + data
        self._send(body + bytes([xor(body)]))
        self._ack(step)

    def read_mem(self, addr, count):
        step = f"verify at 0x{addr:08X}"
        self._command(CMD_READ, step)
        self._address(addr, step)
        self._send([count - 1, (count - 1) ^ 0xFF])
        self._ack(step)
        return self._read(count, step)

    def go(self, addr):
        self._command(CMD_GO, "go")
        self._address(addr, "go")


def flash(ser, data):
    bl = Bootloader(ser)
    print("sync ...", flush=True)
    bl.sync()
    ser.reset_input_buffer()  # drop a late second sync reply before Get
    version, cmds = bl.get()
    print(f"bootloader version {version >> 4}.{version & 0xF}")
    if CMD_EXT_ERASE in cmds:
        extended = True
    elif CMD_ERASE in cmds:
        extended = False
    else:
        raise FlashError("get: neither Erase nor Extended Erase is offered")
    pid = bl.get_id()
    print(f"product ID 0x{pid:03X}")
    if pid != EXPECTED_PID:
        print(f"warning: expected 0x{EXPECTED_PID:03X} (STM32F04x)", file=sys.stderr)

    pages = -(-len(data) // PAGE_SIZE)
    assert pages - 1 <= LAST_PAGE
    print(f"erase pages 0..{pages - 1} ({'extended' if extended else 'legacy'}) ...", flush=True)
    bl.erase(pages, extended)

    padded = data + b"\xFF" * (-len(data) % 4)
    chunks = [(off, padded[off:off + CHUNK]) for off in range(0, len(padded), CHUNK)]
    for off, chunk in chunks:
        bl.write(FLASH_BASE + off, chunk)
    print(f"wrote {len(padded)} bytes")
    for off, chunk in chunks:
        got = bl.read_mem(FLASH_BASE + off, len(chunk))
        if got != chunk:
            raise FlashError(f"verify at 0x{FLASH_BASE + off:08X}: data mismatch")
    print("verify ok")
    bl.go(FLASH_BASE)
    print("go 0x08000000; the board resets once, then talks Modbus again")


def enter_bootloader(port, baud):
    import link_probe

    try:
        link = link_probe.Link(port, baud, 1.0, trace=False)
    except link_probe.ProbeError as exc:
        raise FlashError(f"enter: {exc}") from exc
    try:
        link.write(link_probe.CONTROL_BASE + 2, 0xB007)
    except link_probe.ProbeError as exc:
        raise FlashError(f"enter: {exc}") from exc
    finally:
        link.close()
    time.sleep(0.2)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Flash an iHeater UART build through the STM32 ROM bootloader (AN3155)."
    )
    ap.add_argument("port", help="serial port, e.g. COM5 or /dev/ttyUSB0")
    ap.add_argument("image", help="firmware .bin")
    ap.add_argument("--enter", action="store_true",
                    help="enter the ROM bootloader first by writing 0xB007 to 0x0102")
    ap.add_argument("--baud", type=int, default=115200)
    args = ap.parse_args(argv)

    try:
        with open(args.image, "rb") as f:
            data = f.read()
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        check_image(data)
    except FlashError as exc:
        print(f"error: image: {exc}", file=sys.stderr)
        return 2

    try:
        if args.enter:
            enter_bootloader(args.port, args.baud)
        import serial

        ser = serial.Serial(args.port, args.baud, bytesize=8, parity=serial.PARITY_EVEN,
                            stopbits=1, timeout=T_NORMAL)
        try:
            flash(ser, data)
        finally:
            ser.close()
    except FlashError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
