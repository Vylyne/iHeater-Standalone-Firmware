#!/usr/bin/env python3
"""Reference flasher for the iHeater UART build.

Two paths, chosen by the image's build record:
  build type 2 (app-only, for the link bootloader): Modbus RTU only, through the
    link bootloader (tools/linkboot_flash.py). The tool enters the bootloader
    itself (cool-down, then 0xB007), erases pages 2..29, writes 128-byte
    chunks (an exact resend is harmless), then asks the bootloader to start the
    app and waits for it to answer. --enter is not needed and is ignored. A
    board without the link bootloader (input 0x16 refused) is left alone.
  build type 1 or no record: the STM32 ROM bootloader (AN3155), described below.
  combined image (bootloader + app, first install): the same ROM path.
  On the ROM path, --enter first reads input 0x00 and 0x16 and refuses a board that
    already has the link bootloader (0xB007 there never reaches the ROM; flash an
    app image instead).
A bootloader image without an app (build type 3 alone) is refused.

Needs pyserial; --enter also needs pymodbus 3.8 or newer (3.x):
  pip install "pymodbus>=3.8,<4" pyserial

Usage:
  python tools/link_flash.py COM5 firmware.bin [--enter] [--baud 115200]

WARNING (ROM path, firmware without the link bootloader): writing 0xB007 (--enter)
ERASES the application. The board then stays in the ROM bootloader, also across
power cycles, until a flash succeeds. Behind the link bootloader 0xB007 erases
nothing, and --enter is refused on the ROM path.

--enter first reads the air target and writes 0 only if it is not 0 already (a
latched fault refuses target writes, and the fault loop holds target 0), then
waits for the heater to read 50 °C or less (--cool-timeout, default 1800 s),
then writes 0xB007 to register 0x0102
once over Modbus, and then talks to the ROM bootloader at 8E1. Without --enter
the board must already be in the ROM bootloader (for example after an
interrupted flash and a power cycle).

Only the pages the image needs are erased (never mass erase); pages 30 and 31
hold the calibration and the stored fault and are never touched. The first 256
bytes are written last: bytes 4..255 first, then word 0 alone, so a power loss
mid-flash leaves a board that still boots into the ROM.

A refused (NACK) or lost exchange is tried again, up to 5 times in all; after a
timeout the tool first sends single 0x02 bytes to get back in step with the
ROM. A failed write is tried again only if the chunk reads back blank.
Everything written is read back and compared before the board is started.

After a flash without --enter (recovery) the board may keep booting the ROM
until it is power-cycled; the tool says so. Power-cycle the board if Modbus
does not answer.

Exit codes:
  0  success
  1  failure at run time: NACK or timeout still there after the retries,
     no sync, the board refused 0xB007,
     the cool-down timed out, a serial or Modbus error (the message names the
     step)
  2  bad arguments, an unreadable file, or an image refused by the checks
     (empty, over 30720 B on the ROM path or over 28672 B for an app image
     behind the link bootloader, bad stack pointer or reset vector, a marked image
     with a bad record, length or checksum, a bootloader image without an
     app); nothing was sent to the board
"""

import argparse
import sys
import time

import build_marker

FLASH_BASE = 0x08000000
PAGE_SIZE = 1024
MAX_IMAGE = 30720          # pages 0..29
LAST_PAGE = 29
RAM_BASE, RAM_END = 0x20000000, 0x20001800
VECTOR_END = 0x08007800    # reset vector must lie below the NVS page
CHUNK = 256
APP_MAX_IMAGE = 28672      # app-only image for the link bootloader: 0x0800..0x7800

ACK, NACK, SYNC = 0x79, 0x1F, 0x7F
CMD_GET, CMD_GET_ID, CMD_READ, CMD_GO = 0x00, 0x02, 0x11, 0x21
CMD_WRITE, CMD_ERASE, CMD_EXT_ERASE = 0x31, 0x43, 0x44
EXPECTED_PID = 0x445

T_NORMAL, T_ERASE = 1.0, 10.0
RETRIES = 5                # tries per exchange; the line drops or bends a byte now and then, in bursts
REALIGN_GAP = 0.05         # seconds to wait for a reply to one byte when getting back in step
REALIGN_MAX = 300          # bytes; more than a whole Write Memory data phase
# Sent to get back in step; it must fail every check it can land in. A run of an
# odd byte or of 0x00 makes a Write Memory data phase with a good checksum
# (it would program flash), and 0xFF 0xFF as an Extended Erase count means mass
# erase. An even, non-zero byte is refused as a command pair, an address, a
# read count and a write data phase.
REALIGN_BYTE = 0x02

SAFE_HEATER_C = 50.0       # the board refuses 0xB007 above this
COOL_POLL_S = 5.0
COOL_TIMEOUT_S = 1800.0
HEATER_REG = 0x0A          # input register heater_temp, 0.1 °C, 0x8000 = n/a
AIR_TARGET_REG = 0x0C      # input register air_target
ACTIVE_FAULT_REG = 0x04    # input register active_fault


class FlashError(Exception):
    pass


class Nack(FlashError):
    """The ROM refused a transfer and is waiting for a new command."""


def check_image(data):
    """Raise FlashError unless data looks like a UART-build application image.

    Returns (kind, line): kind is "rom", "app" (build type 2, for the link
    bootloader) or "combined" (bootloader + app); line is the text to print:
    the version for an image with a valid build record, or a warning for an
    image without one."""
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
    try:
        kind = build_marker.kind(data)
        if kind == "rom":
            if build_marker.find_record(data) is None:
                return kind, "warning: this image has no checksum or version"
            rec = build_marker.check(data)
            return kind, (f"UART build {build_marker.version_string(rec)}, "
                          f"protocol {rec.protocol_version}, checksum OK")
        if kind == "app":
            if len(data) > APP_MAX_IMAGE:
                raise FlashError(f"app image is {len(data)} B, over the {APP_MAX_IMAGE} B "
                                 "the link bootloader accepts")
            rec = build_marker.check(data, (build_marker.BUILD_UART_LINKBOOT,))
            return kind, (f"UART app for the link bootloader {build_marker.version_string(rec)}, "
                          f"protocol {rec.protocol_version}, checksum OK")
        bl, app = build_marker.check_combined(data)
        return kind, (f"combined image: bootloader {build_marker.version_string(bl)} + "
                      f"UART app {build_marker.version_string(app)}, checksums OK")
    except build_marker.MarkerError as exc:
        raise FlashError(f"build record: {exc}") from exc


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
            raise Nack(f"{step}: NACK")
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

    def _realign(self):
        """Get back in step with a ROM that may be part-way through a command.

        Single REALIGN_BYTE bytes complete whatever it is waiting for, and
        fail every check on the way. A ROM waiting for a command takes two
        bytes and refuses 02 02, so a byte with no reply followed by one
        answered with NACK means it is back at the start of a command with
        nothing left over."""
        self.ser.timeout = REALIGN_GAP
        silent = False
        for _ in range(REALIGN_MAX):
            self._send(bytes([REALIGN_BYTE]))
            reply = self.ser.read(1)
            if not reply:
                silent = True
                continue
            done = silent and reply[0] == NACK
            silent = False
            time.sleep(REALIGN_GAP)
            self.ser.reset_input_buffer()
            if done:
                return
        raise FlashError(f"could not get back in step with the ROM bootloader "
                         f"after {REALIGN_MAX} bytes; power-cycle the board and run again")

    def _recover(self, exc):
        if isinstance(exc, Nack):
            time.sleep(REALIGN_GAP)  # a NACK ends the command; drop any stray byte
            self.ser.reset_input_buffer()
        else:
            self._realign()          # timeout or stray byte: the ROM may be mid-command

    def _retry(self, attempt):
        """Run attempt(); after a NACK, a timeout or a stray byte, get back in
        step and run it again, up to RETRIES times in all."""
        for n in range(1, RETRIES + 1):
            try:
                return attempt()
            except FlashError as exc:
                if n == RETRIES:
                    raise
                print(f"{exc}; retrying ({n} of {RETRIES - 1})", flush=True)
                self._recover(exc)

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
        def once():
            self._command(CMD_GET, "get")
            n = self._read(1, "get")[0]
            body = self._read(n + 1, "get")  # version + n command bytes
            self._ack("get")
            return body[0], set(body[1:])
        return self._retry(once)

    def get_id(self):
        def once():
            self._command(CMD_GET_ID, "get id")
            n = self._read(1, "get id")[0]
            pid = int.from_bytes(self._read(n + 1, "get id"), "big")
            self._ack("get id")
            return pid
        return self._retry(once)

    def erase(self, pages, extended):
        step = f"erase pages 0..{pages - 1}"
        if pages - 1 > LAST_PAGE:
            raise FlashError(f"{step}: refusing to erase beyond page {LAST_PAGE}")
        if extended:
            cmd = CMD_EXT_ERASE
            body = (pages - 1).to_bytes(2, "big") + b"".join(p.to_bytes(2, "big") for p in range(pages))
        else:
            cmd = CMD_ERASE
            body = bytes([pages - 1]) + bytes(range(pages))

        def once():  # erasing a page twice does no harm
            self._command(cmd, step)
            self._send(body + bytes([xor(body)]))
            self._ack(step, T_ERASE)
        self._retry(once)

    def write(self, addr, data):
        step = f"write at 0x{addr:08X}"
        body = bytes([len(data) - 1]) + data
        for n in range(1, RETRIES + 1):
            try:
                self._command(CMD_WRITE, f"{step} (command)")
                self._address(addr, f"{step} (address)")
                self._send(body + bytes([xor(body)]))
                self._ack(f"{step} (data)")
                return
            except FlashError as exc:
                if n == RETRIES:
                    raise
                print(f"{exc}; retrying ({n} of {RETRIES - 1})", flush=True)
                self._recover(exc)
            # Flash takes one write per erase. Write again only where the
            # failed try left the chunk blank; if only the reply was lost, the
            # chunk is already there.
            got = self.read_mem(addr, len(data))
            if got == data:
                return
            if got != b"\xFF" * len(data):
                raise FlashError(f"{step}: after a failed write the flash holds neither blank nor "
                                 "the image; run link_flash.py again (it erases first)")

    def read_mem(self, addr, count):
        step = f"read at 0x{addr:08X}"

        def once():
            self._command(CMD_READ, f"{step} (command)")
            self._address(addr, f"{step} (address)")
            self._send([count - 1, (count - 1) ^ 0xFF])
            self._ack(f"{step} (count)")
            return self._read(count, f"{step} (data)")
        return self._retry(once)

    def go(self, addr):
        self._command(CMD_GO, "go")
        self._address(addr, "go")


def flash(ser, data, sync_hint="", entered=True):
    bl = Bootloader(ser)
    print("sync ...", flush=True)
    try:
        bl.sync()
    except FlashError as exc:
        raise FlashError(f"{exc}{sync_hint}") from exc
    time.sleep(0.05)          # let a late second sync reply (NACK) arrive ...
    ser.reset_input_buffer()  # ... and drop it before Get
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
    print(f"erase pages 0..{pages - 1} ({'extended' if extended else 'legacy'}) ...", flush=True)
    bl.erase(pages, extended)

    padded = data + b"\xFF" * (-len(data) % 4)
    chunks = [(off, padded[off:off + CHUNK]) for off in range(0, len(padded), CHUNK)]
    # The first chunk holds word 0 (the stack pointer), the word the chip's
    # empty check looks at. It goes last, so until everything else is written
    # and verified a power loss leaves a board that still boots into the ROM.
    # Chunk 0 is split again: bytes 4..255, verified, then word 0 alone (a
    # 4-byte write, verified). Write lengths stay multiples of 4 (AN3155).
    first = chunks[0][1]
    parts = [(off, chunk) for off, chunk in chunks[1:]]
    stages = [(parts, "body")]
    if len(first) > 4:
        stages.append(([(4, first[4:])], "bytes 4..255 of the first chunk"))
    stages.append(([(0, first[:4])], "word 0"))
    for group, label in stages:
        for off, chunk in group:
            bl.write(FLASH_BASE + off, chunk)
        for off, chunk in group:
            got = bl.read_mem(FLASH_BASE + off, len(chunk))
            if got != chunk:  # read again: a bad byte on the line is not bad flash
                got = bl.read_mem(FLASH_BASE + off, len(chunk))
            if got != chunk:
                raise FlashError(f"verify at 0x{FLASH_BASE + off:08X}: data mismatch")
        if group:
            print(f"wrote and verified the {label}")
    print(f"wrote {len(padded)} bytes, verify ok")
    bl.go(FLASH_BASE)
    if entered:
        print("go 0x08000000; the board resets once, then talks Modbus again")
    else:
        print("go 0x08000000 sent. Recovery flash: the board may keep booting the ROM "
              "bootloader until it is power-cycled (on F04x the empty flag may refresh only "
              "at power-on). If Modbus does not answer, power-cycle the board; do not reflash.")


def heater_celsius(word):
    """Decode a temperature register word; None for the 0x8000 'not available' marker."""
    if word == 0x8000:
        return None
    return (word - 0x10000 if word & 0x8000 else word) / 10.0


def cool_down(link, timeout_s, poll_s=COOL_POLL_S, sleep=time.sleep, clock=time.monotonic):
    """Make sure the air target is 0, then poll until the heater reads SAFE_HEATER_C or less.

    The target is written only if it is not 0 already: while a fault is
    latched the board refuses every target write (exception 0x02), but the
    fault loop already holds target 0. All of this is ordinary Modbus traffic,
    before 0xB007 is sent."""
    import link_probe

    if link.read(False, AIR_TARGET_REG, 1)[0] != 0:
        try:
            link.write(link_probe.CONTROL_BASE, 0)
        except link_probe.ExceptionReply as exc:
            try:
                fault = link.read(False, ACTIVE_FAULT_REG, 1)[0]
                detail = f"active_fault 0x{fault:02X}"
            except Exception:
                detail = "active_fault unreadable"
            raise FlashError(f"cool-down: the board refused air target 0 ({exc}; {detail}); "
                             "it is not accepting target writes, so it cannot be cooled "
                             "from here") from exc
        print("air target set to 0", flush=True)
    else:
        print("air target is already 0", flush=True)
    print(f"waiting for the heater to cool to {SAFE_HEATER_C:.1f} °C or less", flush=True)
    start = clock()
    while True:
        temp = heater_celsius(link.read(False, HEATER_REG, 1)[0])
        if temp is None:
            raise FlashError("cool-down: the heater reading is not available "
                             "(thermistor open?); the board would refuse 0xB007")
        elapsed = clock() - start
        if temp <= SAFE_HEATER_C:
            print(f"heater {temp:.1f} °C: cool enough")
            return
        if elapsed + poll_s > timeout_s:
            raise FlashError(f"cool-down: heater still {temp:.1f} °C after {elapsed:.0f} s "
                             f"(limit {timeout_s:.0f} s, needs {SAFE_HEATER_C:.1f} °C or less); "
                             "gave up before 0xB007, the application is untouched")
        print(f"heater {temp:.1f} °C, {elapsed:.0f} s elapsed", flush=True)
        sleep(poll_s)


LINKBOOT_REFUSAL = ("the board already has the link bootloader, so 0xB007 never reaches the ROM "
                    "bootloader; flash an app image (build type 2, …_uart_v….bin) instead")
PROTOCOL_REG = 0x00        # input register: 1 in the app, 0x8001 in the link bootloader
BOOTLOADER_VER_REG = 0x16  # input register: bootloader version (app on a board with the bootloader)


def refuse_if_linkboot(link):
    """Raise FlashError if the board has the link bootloader (0xB007 there lands in
    it, and it refuses pages 0..1). No Modbus answer at all passes: the board may
    already sit in the ROM. Reads only; sends nothing destructive."""
    import link_probe

    try:
        word = link.read(False, PROTOCOL_REG, 1)[0]
    except link_probe.ExceptionReply as exc:
        raise FlashError(f"enter: the board refused a read of input 0x00 ({exc}); "
                         "not sending 0xB007") from exc
    except link_probe.ProbeError:
        return
    if word == 0x8001:
        raise FlashError(LINKBOOT_REFUSAL)
    if word != 1:
        raise FlashError(f"enter: input 0x00 reads 0x{word:04X}, neither the app (1) nor "
                         "the link bootloader (0x8001); not sending 0xB007")
    try:
        version = link.read(False, BOOTLOADER_VER_REG, 1)[0]
    except link_probe.ExceptionReply as exc:
        if exc.code == 0x02:
            return  # old firmware: no such register
        raise FlashError(f"enter: reading the bootloader version failed ({exc}); "
                         "not sending 0xB007, try again") from exc
    except link_probe.ProbeError as exc:
        raise FlashError(f"enter: reading the bootloader version failed ({exc}); "
                         "not sending 0xB007, try again") from exc
    if version != 0:
        raise FlashError(LINKBOOT_REFUSAL)
    raise FlashError("enter: input 0x16 reads 0: this firmware has no link bootloader (a lasting "
                     "answer, not a glitch), so 0xB007 is not sent. Install the _full_ image over "
                     "the ROM with link_flash.py --enter on firmware that refuses input 0x16 "
                     "(exception 0x02), or with an ST-Link")


def enter_bootloader(port, baud, cool_timeout, link_factory=None, poll_s=COOL_POLL_S,
                     sleep=time.sleep, clock=time.monotonic, refuse_linkboot=False):
    """Cool down, then write 0xB007 exactly once.

    With refuse_linkboot, first refuse (FlashError) a board that already has the
    link bootloader.

    Returns True when the board gave a normal reply, False when there was no
    usable reply (the board may or may not have entered the ROM; 0xB007 is not
    resent). Raises FlashError when the board refused with a Modbus exception
    response (it is alive and still running the application)."""
    import link_probe

    factory = link_factory or link_probe.Link

    def open_link(retries):
        try:
            return factory(port, baud, 1.0, trace=False, retries=retries)
        except link_probe.ProbeError as exc:
            raise FlashError(f"enter: {exc}") from exc

    # Ordinary traffic: pymodbus may resend these on a timeout.
    link = open_link(None)
    try:
        if refuse_linkboot:
            refuse_if_linkboot(link)
        try:
            cool_down(link, cool_timeout, poll_s, sleep, clock)
        except link_probe.ProbeError as exc:
            raise FlashError(f"cool-down: {exc}") from exc
    finally:
        link.close()

    # 0xB007 is destructive and what follows is the ROM at 8E1: send it once
    # (retries 0) and, after a normal reply, send nothing more at 8N1.
    link = open_link(0)
    try:
        print("writing 0xB007 (erases the application) ...", flush=True)
        try:
            link.write(link_probe.CONTROL_BASE + 2, 0xB007)
        except link_probe.ExceptionReply as exc:
            # The board answered, so it is alive in the application: reads are safe.
            detail = ""
            try:
                target = link.read(False, AIR_TARGET_REG, 1)[0]
                heater = link.read(False, HEATER_REG, 1)[0]
                detail = (f" (air_target {link_probe.temp_text(target)}, "
                          f"heater_temp {link_probe.temp_text(heater)})")
            except Exception:
                pass
            raise FlashError(f"enter: the board refused 0xB007: {exc}{detail}; it needs "
                             "target 0, valid readings and the heater at or below 50 °C. "
                             "It is still running its application") from exc
        except Exception as exc:  # timeout, bad frame, serial error: state unknown
            print(f"warning: no usable reply to 0xB007 ({exc}); not resending it, "
                  "trying the ROM sync anyway", file=sys.stderr)
            return False
        return True
    finally:
        link.close()


NO_REPLY_HINT = (". There was no reply to 0xB007 and it was not resent. Check the board "
                 "(power, wiring) and run `link_probe.py PORT read`: if it answers, the board is "
                 "still in the application and re-running with --enter is right; if it does "
                 "not, re-run WITHOUT --enter")


def flash_app_linkboot(args, data):
    """Send a build-type-2 app image through the link bootloader (Modbus, 8N1)."""
    import link_probe
    import linkboot_flash
    import rtu

    if args.enter:
        print("note: --enter is not needed for this image; the tool enters the link "
              "bootloader automatically", file=sys.stderr)
    master = None
    try:
        master = rtu.RtuMaster(args.port, baud=args.baud)
        linkboot_flash.flash_linkboot(master, data, args.cool_timeout)
    except (linkboot_flash.LinkbootError, link_probe.ProbeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if master is not None:
            master.close()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Flash an iHeater UART build. An app-only image (build type 2) goes "
                    "through the link bootloader over Modbus; build type 1 images go through "
                    "the STM32 ROM bootloader (AN3155). WARNING: on the ROM path --enter "
                    "erases the application; the board stays in the ROM bootloader, also "
                    "across power cycles, until a flash succeeds.",
        epilog="exit codes: 0 success; 1 failure at run time (NACK, timeout, no sync, "
               "entry refused, cool-down timeout, serial or Modbus error); 2 bad arguments "
               "or an image refused by the checks (nothing was sent to the board)",
    )
    ap.add_argument("port", help="serial port, e.g. COM5 or /dev/ttyUSB0")
    ap.add_argument("image", help="firmware .bin (a UART build; build type 2 or 1)")
    ap.add_argument("--enter", action="store_true",
                    help="ROM path: cool down (air target 0 if not already, heater <= 50 °C), then enter "
                         "the ROM bootloader by writing 0xB007 to 0x0102 once; erases the "
                         "application. Ignored for build type 2 images (entry is automatic)")
    ap.add_argument("--cool-timeout", type=float, default=COOL_TIMEOUT_S, metavar="SECONDS",
                    help="before entering a bootloader (--enter on the ROM path, always on the link-bootloader path): give up if the heater has not cooled to 50 °C within "
                         f"this time (default {COOL_TIMEOUT_S:.0f}; polled every {COOL_POLL_S:.0f} s)")
    ap.add_argument("--baud", type=int, default=115200,
                    help="serial baud rate, used for Modbus (--enter) and for the ROM "
                         "bootloader, which autobauds on the 0x7F sync byte (default 115200)")
    args = ap.parse_args(argv)
    if args.cool_timeout < 0:
        ap.error("--cool-timeout must not be negative")

    try:
        with open(args.image, "rb") as f:
            data = f.read()
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        kind, line = check_image(data)
        print(line)
    except FlashError as exc:
        print(f"error: image: {exc}", file=sys.stderr)
        return 2

    if kind == "app":
        return flash_app_linkboot(args, data)

    try:
        sync_hint = ""
        if args.enter:
            if not enter_bootloader(args.port, args.baud, args.cool_timeout,
                                    refuse_linkboot=True):
                sync_hint = NO_REPLY_HINT
            time.sleep(0.2)
        import serial

        ser = serial.Serial(args.port, args.baud, bytesize=8, parity=serial.PARITY_EVEN,
                            stopbits=1, timeout=T_NORMAL)
        try:
            flash(ser, data, sync_hint, entered=args.enter)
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
