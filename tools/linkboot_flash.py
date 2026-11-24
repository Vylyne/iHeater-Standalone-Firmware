"""Flash a build-type-2 UART app image through the iHeater link bootloader.

This is steps 2 to 6 of the flasher contract in
docs/design/2026-11-24-link-bootloader-design.md. It talks Modbus RTU only
(8N1, through rtu.RtuMaster); it never sends a ROM command, never mass erases
and never addresses a chunk past index 223 (nothing at or above 0x08007800).

Retries: every exchange is sent up to TRIES times, the identical frame each
time, when the reply is missing or damaged (rtu.RtuError). A Modbus exception
is never retried; it is handled as the contract says or ends the flash.

Restarts: a chunk refused with last_error 3 (not blank) and a refused boot
(exception 0x04) each send the flash back to the erase. The two share one
restart; after it is used, the next such failure ends the flash.
"""

import struct
import time

import link_flash
import rtu

TRIES = 5
ERASE_TIMEOUT = 2.0
ENTRY_POLL = 0.1
ENTRY_WAIT = 3.0
BOOT_WAIT = 5.0
RESTARTS = 1

PROTO_REG = 0x00
APP_CHECK_REG = 0x04
LAST_ERROR_REG = 0x05
BOOTLOADER_VERSION_REG = 0x16
CONTROL_ENTRY_REG = 0x0102
COMMAND_REG = 0x0300
CHUNK_REG = 0x0310
APP_PROTO = 1
BOOT_PROTO = 0x8001
CMD_ERASE, CMD_BOOT = 1, 2
ENTRY_KEY = 0xB007
CHUNK_BYTES = 128
MAX_CHUNK_INDEX = 223
MAX_IMAGE = (MAX_CHUNK_INDEX + 1) * CHUNK_BYTES    # 28672
LB_ERR_NOT_BLANK = 3
EXC_DEVICE_FAILURE = 4


class LinkbootError(Exception):
    pass


class _NoReply(LinkbootError):
    """Every try of one exchange timed out or came back damaged."""


class _Retrying:
    """The master, with each exchange tried up to TRIES times (same frame)."""

    def __init__(self, master):
        self.master = master

    def _try(self, call, what):
        last = None
        for _ in range(TRIES):
            try:
                return call()
            except rtu.RtuError as exc:
                last = exc
        raise _NoReply(f"{what}: no usable reply after {TRIES} tries ({last})")

    def read(self, holding, address, count):
        return self._try(lambda: self.master.read(holding, address, count),
                         f"read 0x{address:04X}")

    def write(self, address, value, timeout=None):
        return self._try(lambda: self.master.write(address, value, timeout),
                         f"write 0x{address:04X}")

    def write_many(self, address, values, timeout=None):
        return self._try(lambda: self.master.write_many(address, values, timeout),
                         f"write 0x{address:04X}")


class _Restart(Exception):
    """Start again from the erase (internal)."""


def _enter(link, master, cool_timeout, sleep, clock):
    """Cool the heater, write 0xB007 once and wait for the bootloader."""
    try:
        version = link.read(False, BOOTLOADER_VERSION_REG, 1)[0]
    except rtu.RtuException:
        version = 0
    if version == 0:
        raise LinkbootError(
            "this board has no link bootloader (input 0x16 is refused or reads 0), and that "
            "will not change on a retry; not sending 0xB007, which would wipe its application. "
            "Install the _full_ image over the ROM with link_flash.py --enter (or an ST-Link)")
    try:
        link_flash.cool_down(link, cool_timeout, sleep=sleep, clock=clock)
    except LinkbootError:
        raise
    except Exception as exc:  # FlashError or ProbeError from the cool-down
        raise LinkbootError(str(exc)) from exc
    print("writing 0xB007 (heater and fan off, board resets into the bootloader) ...", flush=True)
    # Send 0xB007 by hand: once a try has gone unanswered the board may have
    # taken it and reset, so an exception to a resend (the bootloader answers
    # 0x0102 with 0x02) is not a refusal; only an exception to a first try is.
    unanswered = False
    for _ in range(TRIES):
        try:
            master.write(CONTROL_ENTRY_REG, ENTRY_KEY)
            break
        except rtu.RtuException as exc:
            if not unanswered:
                raise LinkbootError(
                    f"the board refused 0xB007: {exc}; it needs air target 0, valid "
                    "readings and the heater at or below 50 °C. It is still running "
                    "its application") from exc
            break  # a resend reached the bootloader (or the app); the poll decides
        except rtu.RtuError:
            unanswered = True
    else:
        print("warning: no usable reply to 0xB007; polling in case the board reset anyway",
              flush=True)
    deadline = clock() + ENTRY_WAIT
    while True:
        try:
            if master.read(False, PROTO_REG, 1)[0] == BOOT_PROTO:
                return
        except rtu.RtuError:
            pass
        if clock() >= deadline:
            raise LinkbootError(f"the board did not show the bootloader (input 0x00 = 0x8001) "
                                f"within {ENTRY_WAIT:.0f} s of 0xB007")
        sleep(ENTRY_POLL)


def _last_error(link):
    return link.read(False, LAST_ERROR_REG, 1)[0]


def _erase(link):
    print("erasing ...", flush=True)
    try:
        link.write(COMMAND_REG, CMD_ERASE, timeout=ERASE_TIMEOUT)
    except rtu.RtuException as exc:
        raise LinkbootError(f"erase refused: {exc} (last_error {_last_error(link)})") from exc


def _send_chunks(link, padded, restarts):
    total = len(padded) // CHUNK_BYTES
    for index in range(total):
        data = padded[index * CHUNK_BYTES:(index + 1) * CHUNK_BYTES]
        values = [index] + list(struct.unpack(">64H", data))
        try:
            link.write_many(CHUNK_REG, values)
        except rtu.RtuException as exc:
            if exc.code != EXC_DEVICE_FAILURE:
                raise LinkbootError(f"chunk {index} refused: {exc}") from exc
            error = _last_error(link)
            if error == LB_ERR_NOT_BLANK and restarts[0] > 0:
                restarts[0] -= 1
                print(f"chunk {index}: the flash holds other data (last_error 3, not blank); "
                      "erasing again", flush=True)
                raise _Restart() from exc
            if error == LB_ERR_NOT_BLANK:
                raise LinkbootError(f"chunk {index}: flash still not blank after erasing again "
                                    "(last_error 3)") from exc
            raise LinkbootError(f"chunk {index} failed: last_error {error}") from exc
        if (index + 1) % 32 == 0 or index + 1 == total:
            print(f"wrote {index + 1} of {total} chunks", flush=True)


def _boot(link, restarts):
    """Send the boot command. Returns normally when the app should be polled for."""
    print("starting the application ...", flush=True)
    try:
        link.write(COMMAND_REG, CMD_BOOT, timeout=ERASE_TIMEOUT)
    except _NoReply:
        print("warning: no usable reply to the boot command; polling for the application",
              flush=True)
    except rtu.RtuException as exc:
        if exc.code != EXC_DEVICE_FAILURE:
            # Probably a resent boot that landed in the already-running app;
            # the poll decides.
            return str(exc)
        check = link.read(False, APP_CHECK_REG, 1)[0]
        if restarts[0] > 0:
            restarts[0] -= 1
            print(f"the bootloader refused to start the application (app_check {check}); "
                  "erasing and writing again", flush=True)
            raise _Restart() from exc
        raise LinkbootError(f"the bootloader refused to start the application after a second "
                            f"write: app_check {check} (1 bad SP or reset vector, 2 no record or "
                            "wrong build type, 3 bad length, 4 CRC mismatch)") from exc
    return None


def _wait_for_app(master, note, sleep, clock):
    deadline = clock() + BOOT_WAIT
    while True:
        try:
            if master.read(False, PROTO_REG, 1)[0] == APP_PROTO:
                return
        except rtu.RtuError:
            pass
        if clock() >= deadline:
            extra = f" (boot command: {note})" if note else ""
            raise LinkbootError(f"the application did not answer (input 0x00 = 1) within "
                                f"{BOOT_WAIT:.0f} s of the boot command{extra}")
        sleep(ENTRY_POLL)


def flash_linkboot(master, image, cool_timeout, sleep=time.sleep, clock=time.monotonic):
    """Send `image` (an app-only build-type-2 .bin, already checked) to the board."""
    if not image:
        raise LinkbootError("image is empty")
    if len(image) > MAX_IMAGE:
        raise LinkbootError(f"image is {len(image)} B, over the {MAX_IMAGE} B the bootloader "
                            "accepts (chunk index 223 is the last)")
    padded = image + b"\xFF" * (-len(image) % CHUNK_BYTES)
    link = _Retrying(master)

    state = link.read(False, PROTO_REG, 1)[0]
    if state == BOOT_PROTO:
        print("the board is already in the link bootloader", flush=True)
    elif state == APP_PROTO:
        _enter(link, master, cool_timeout, sleep, clock)
    else:
        raise LinkbootError(f"input 0x00 reads 0x{state:04X}; expected 1 (application) or "
                            "0x8001 (bootloader)")

    restarts = [RESTARTS]
    while True:
        try:
            _erase(link)
            _send_chunks(link, padded, restarts)
            note = _boot(link, restarts)
        except _Restart:
            continue
        break
    _wait_for_app(master, note, sleep, clock)
    print(f"wrote {len(image)} bytes; the application is running")
