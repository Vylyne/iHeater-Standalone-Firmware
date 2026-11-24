#!/usr/bin/env python3
"""Bench probe for the iHeater UART build (Modbus RTU over USART1).

Needs pymodbus 3.8 or newer (3.x) and pyserial:
  pip install "pymodbus>=3.8,<4" pyserial

Usage:
  python tools/link_probe.py COM5 read        all registers, decoded
  python tools/link_probe.py COM5 target 60   set the air target in °C (0 = off)
  python tools/link_probe.py COM5 clear 7     clear active fault code 7
  python tools/link_probe.py COM5 raw         all registers undecoded, plus the
                                              frames on the wire
  python tools/link_probe.py COM5 bootloader  enter the link bootloader (target 0,
                                              heater at or below 50 °C). The
                                              application is not erased; it
                                              returns after 30 s unless a flash
                                              starts (tools/link_flash.py).
                                              Refused on firmware without the
                                              link bootloader (input 0x16 is 0
                                              or unreadable): that firmware
                                              would ERASE the application.
                                              --force sends 0xB007 anyway.

Exit code 0 on success, 1 on a timeout, a Modbus exception reply or any
other error, 2 on bad arguments.
"""

import argparse
import inspect
import sys

SLAVE = 1

INPUT_NAMES = [
    "proto_version", "fw_version", "fw_patch", "state", "active_fault",
    "fault_clearable_now", "clear_allow_mask", "remote_clears_left",
    "last_clear_result", "air_temp", "heater_temp", "aux_temp", "air_target",
    "heater_setpoint", "pwm_permille", "fan_on", "uptime_s_lo", "uptime_s_hi",
    "link_loss_count", "hold_remaining_s", "reset_cause", "last_fault",
    "bootloader_version",
]  # 0x00..0x16
BOOT_INPUT_NAMES = [
    "proto", "bl_version", "bl_state", "why", "app_check", "last_error",
    "timeout_s", "chunks_written",
]  # the link bootloader's input registers 0x00..0x07
BOOT_PROTO = 0x8001
BOOT_STATES = {1: "waiting, app valid", 2: "waiting, no valid app", 3: "erased", 4: "writing"}
BOOT_WHY = {1: "asked", 2: "no valid app"}
BOOT_APP_CHECK = {0: "valid", 1: "bad SP or reset vector", 2: "no record or wrong build type",
                  3: "bad length", 4: "CRC mismatch"}
BOOT_ERRORS = {0: "none", 1: "erase failed", 2: "chunk out of range or misaligned",
               3: "chunk target not blank and not equal", 4: "program or verify failed",
               5: "boot refused"}
CONTROL_NAMES = ["air_target_cmd", "clear_fault", "enter_bootloader"]  # 0x0100..
SETTING_NAMES = [
    "max_heater_temp", "max_air_temp", "min_target", "max_air_target",
    "link_hold_s", "delta", "fan_on_temp", "fan_off_temp",
    "fan_on_active_temp", "clear_margin",
]  # 0x0200..
INPUT_BASE, CONTROL_BASE, SETTING_BASE = 0x0000, 0x0100, 0x0200

TEMP_REGS = {
    "air_temp", "heater_temp", "aux_temp", "air_target", "heater_setpoint",
    "air_target_cmd", "max_heater_temp", "max_air_temp", "min_target",
    "max_air_target", "delta", "fan_on_temp", "fan_off_temp",
    "fan_on_active_temp", "clear_margin",
}

STATES = {0: "booting", 1: "idle", 2: "heating", 3: "link hold", 4: "fault latched"}
RESET_CAUSES = {0: "unknown", 1: "power-on", 2: "pin", 3: "software", 4: "watchdog"}
CLEAR_RESULTS = {
    0: "none yet", 1: "cleared", 2: "not on allowlist", 3: "readings not safe",
    4: "no clears left", 5: "code mismatch", 6: "no active fault",
}
FAULTS = {
    0x00: "none", 0x01: "air did not reach target in time",
    0x02: "heater not responding", 0x03: "manual shutdown",
    0x04: "air thermistor open", 0x05: "heater thermistor open",
    0x06: "heater over-temperature", 0x07: "air over-temperature",
    0x08: "link lost", 0xFF: "unknown",
}
MODBUS_EXCEPTIONS = {1: "illegal function", 2: "illegal address", 3: "illegal value"}


class ProbeError(Exception):
    pass


class ExceptionReply(ProbeError):
    """The board answered with a Modbus exception response (it is alive and refused)."""

    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def temp_text(word):
    if word == 0x8000:
        return "n/a"
    signed = word - 0x10000 if word & 0x8000 else word
    return f"{signed / 10:.1f} °C"


def decode(name, word, regs):
    if name in TEMP_REGS:
        return temp_text(word)
    if name == "proto":
        return f"0x{word:04X}" + (" (link bootloader)" if word == BOOT_PROTO else "")
    if name == "bl_state":
        return f"{word} ({BOOT_STATES.get(word, '?')})"
    if name == "why":
        return f"{word} ({BOOT_WHY.get(word, '?')})"
    if name == "app_check":
        return f"{word} ({BOOT_APP_CHECK.get(word, '?')})"
    if name == "last_error":
        return f"{word} ({BOOT_ERRORS.get(word, '?')})"
    if name == "timeout_s":
        return f"{word} s"
    if name == "bootloader_version":
        return f"{word >> 8}.{word & 0xFF}" if word else "0 (no link bootloader)"
    if name in ("fw_version", "bl_version"):
        return f"{word >> 8}.{word & 0xFF}"
    if name == "state":
        return f"{word} ({STATES.get(word, '?')})"
    if name in ("active_fault", "last_fault"):
        return f"0x{word:02X} ({FAULTS.get(word, '?')})"
    if name == "clear_allow_mask":
        codes = [f"0x{b:02X}" for b in range(16) if word >> b & 1]
        return f"0x{word:04X} ({', '.join(codes) or 'none'})"
    if name == "last_clear_result":
        return f"{word} ({CLEAR_RESULTS.get(word, '?')})"
    if name == "reset_cause":
        return f"{word} ({RESET_CAUSES.get(word, '?')})"
    if name == "pwm_permille":
        return f"{word} ({word / 10:.1f} %)"
    if name == "uptime_s_lo":
        return f"{word} (uptime {regs['uptime_s_hi'] << 16 | word} s)"
    if name in ("link_hold_s", "hold_remaining_s"):
        return f"{word} s"
    return str(word)


MIN_PYMODBUS = (3, 8)  # retries=0 (send once) is only verified on the 3.8+ transaction code


def check_pymodbus_version():
    import pymodbus

    version = getattr(pymodbus, "__version__", "0")
    try:
        parts = tuple(int(x) for x in version.split(".")[:2])
    except ValueError:
        parts = (0, 0)
    if parts < MIN_PYMODBUS or parts[0] >= 4:
        raise ProbeError(
            f"pymodbus {version} is not supported; need 3.8 or newer in the 3.x series "
            '(pip install "pymodbus>=3.8,<4" pyserial)'
        )


class Link:
    def __init__(self, port, baud, timeout, trace, retries=None):
        try:
            from pymodbus.client import ModbusSerialClient
        except ImportError as exc:
            raise ProbeError(
                f"pymodbus 3.x is not installed ({exc}); "
                'run: pip install "pymodbus>=3.8,<4" pyserial'
            ) from exc
        check_pymodbus_version()
        if trace:
            try:
                from pymodbus import pymodbus_apply_logging_config

                pymodbus_apply_logging_config("DEBUG")  # logs SEND/RECV frames
            except ImportError:
                print("(this pymodbus cannot log frames)", file=sys.stderr)
        # RTU framing is the default for ModbusSerialClient in pymodbus 3.x.
        # retries=None keeps the pymodbus default (3 resends on a timeout);
        # retries=0 sends each request exactly once (needed for 0xB007).
        extra = {} if retries is None else {"retries": retries}
        self.client = ModbusSerialClient(
            port=port, baudrate=baud, bytesize=8, parity="N", stopbits=1, timeout=timeout,
            **extra
        )
        # pymodbus renamed the unit keyword from slave= to device_id= during 3.x.
        params = inspect.signature(self.client.read_input_registers).parameters
        self.unit = {"device_id" if "device_id" in params else "slave": SLAVE}
        if not self.client.connect():
            raise ProbeError(f"cannot open {port}")

    def close(self):
        self.client.close()

    @staticmethod
    def _check(rr, what):
        if rr is None:
            raise ProbeError(f"{what}: no response")
        if rr.isError():
            code = getattr(rr, "exception_code", None)
            if code is not None:
                raise ExceptionReply(
                    f"{what}: Modbus exception 0x{code:02X} ({MODBUS_EXCEPTIONS.get(code, '?')})",
                    code,
                )
            raise ProbeError(f"{what}: {rr} (timeout or bad reply)")
        return rr

    def read(self, holding, address, count):
        fn = self.client.read_holding_registers if holding else self.client.read_input_registers
        kind = "holding" if holding else "input"
        rr = self._check(fn(address, count=count, **self.unit), f"read {kind} 0x{address:04X}")
        if len(rr.registers) != count:
            raise ProbeError(f"read {kind} 0x{address:04X}: got {len(rr.registers)} of {count} registers")
        return rr.registers

    def write(self, address, value):
        self._check(self.client.write_register(address, value, **self.unit), f"write 0x{address:04X}")


def read_all(link):
    """The input block first. The link bootloader answers input 0x00 with 0x8001
    and refuses the holding blocks, so it gets its own listing. Firmware older
    than input 0x16 refuses the long read (exception 0x02); retry without it."""
    names = INPUT_NAMES
    try:
        words = link.read(False, INPUT_BASE, len(names))
    except ExceptionReply as exc:
        if exc.code != 0x02:
            raise
        names = INPUT_NAMES[:0x16]
        words = link.read(False, INPUT_BASE, len(names))
    if words[0] == BOOT_PROTO:
        return [("Link bootloader (input registers)", INPUT_BASE, BOOT_INPUT_NAMES,
                 words[:len(BOOT_INPUT_NAMES)])]
    blocks = [
        ("Control (holding)", True, CONTROL_BASE, CONTROL_NAMES),
        ("Settings (holding)", True, SETTING_BASE, SETTING_NAMES),
    ]
    return [("Input registers", INPUT_BASE, names, words)] + [
        (title, base, n, link.read(holding, base, len(n))) for title, holding, base, n in blocks]


def cmd_read(link, decoded):
    for title, base, names, words in read_all(link):
        print(title)
        regs = dict(zip(names, words))
        for i, (name, word) in enumerate(zip(names, words)):
            text = decode(name, word, regs) if decoded else f"0x{word:04X} ({word})"
            print(f"  0x{base + i:04X} {name:<20} {text}")


def cmd_target(link, celsius):
    value = round(celsius * 10)
    if not 0 <= value <= 0xFFFF:
        raise ProbeError("target must be 0 (off) or a positive temperature")
    link.write(CONTROL_BASE, value)
    state = link.read(False, 0x03, 1)[0]
    target = link.read(False, 0x0C, 1)[0]
    print(f"air_target {temp_text(target)}, state {decode('state', state, {})}")


def cmd_clear(link, code):
    try:
        link.write(CONTROL_BASE + 1, code)
    except ProbeError:
        result = link.read(False, 0x08, 1)[0]
        print(f"clear refused: last_clear_result {decode('last_clear_result', result, {})}")
        raise
    print("clear accepted; the heater resets into a normal boot")


BOOTLOADER_WARNING = (
    "note: the board resets into the link bootloader. The application is not erased\n"
    "and starts again after 30 s unless a flash begins (run tools/link_flash.py)."
)


ERASE_WARNING = (
    "warning: --force: this firmware has no link bootloader. 0xB007 ERASES the application\n"
    "and leaves the board in the ROM bootloader; recover with the _full_ image via\n"
    "tools/link_flash.py --enter (or an ST-Link)."
)
NO_LINKBOOT_REFUSAL = (
    "bootloader: input 0x16 reads 0 or cannot be read, so this firmware has no link "
    "bootloader. Writing 0xB007 would ERASE the application and leave the board in the "
    "ROM bootloader (recover with the _full_ image via tools/link_flash.py --enter). "
    "Nothing was sent. Use --force to send it anyway."
)


def cmd_bootloader(link, force=False):
    """Write 0xB007 once. The link must have been opened with retries=0.

    After the board accepts the write it resets into the link bootloader (same
    8N1 link, nothing erased). The diagnostic reads below run only when the
    board answered with a Modbus exception (refused, still in the application);
    on a timeout or a bad reply they are skipped, because the board may already
    have reset and the state is unknown.

    Input 0x16 is read first. 0, a refused read or a timeout means the firmware
    has no link bootloader and 0xB007 would erase the application: refused
    unless force.
    """
    try:
        has_linkboot = link.read(False, 0x16, 1)[0] != 0
    except ProbeError:  # includes ExceptionReply (old firmware: exception 0x02)
        has_linkboot = False
    if has_linkboot:
        print(BOOTLOADER_WARNING, file=sys.stderr, flush=True)
    elif force:
        print(ERASE_WARNING, file=sys.stderr, flush=True)
    else:
        raise ProbeError(NO_LINKBOOT_REFUSAL)
    try:
        link.write(CONTROL_BASE + 2, 0xB007)
    except ExceptionReply:
        try:
            target = link.read(False, 0x0C, 1)[0]
            heater = link.read(False, 0x0A, 1)[0]
            print(f"bootloader refused: air_target {temp_text(target)}, "
                  f"heater_temp {temp_text(heater)} (needs target 0 and heater <= 50 °C)")
        except Exception as exc:
            print(f"bootloader refused (could not read the readings: {exc})")
        raise
    except Exception as exc:  # timeout, bad frame or serial error: state unknown
        raise ProbeError(
            f"bootloader: no usable reply ({exc}). The write was sent once and is not "
            "repeated. The board may be in the link bootloader: run tools/link_probe.py "
            "read to see which side answers (input 0x00 reads 0x8001 in the bootloader)."
        ) from exc
    print("entering the link bootloader; input 0x00 reads 0x8001 once it is up")


def fault_code(text):
    value = int(text, 16) if text.lower().startswith("0x") else int(text, 10)
    if not 0 <= value <= 0xFFFF:
        raise argparse.ArgumentTypeError("fault code must be 0..0xFFFF")
    return value


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Probe an iHeater UART build over Modbus RTU (slave 1, 115200 8N1)."
    )
    ap.add_argument("port", help="serial port, e.g. COM5 or /dev/ttyUSB0")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--timeout", type=float, default=1.0, help="reply timeout in seconds")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("read", help="print all registers, decoded")
    p = sub.add_parser("target", help="write air_target_cmd (°C, 0 = off)")
    p.add_argument("celsius", type=float)
    p = sub.add_parser("clear", help="write clear_fault with the active fault code")
    p.add_argument("code", type=fault_code, help="fault code, e.g. 7 or 0x07")
    p = sub.add_parser("bootloader",
                       help="write 0xB007 to enter the link bootloader (the application is not "
                            "erased); refused on firmware without it")
    p.add_argument("--force", action="store_true",
                   help="send 0xB007 even without the link bootloader (that firmware ERASES "
                        "the application)")
    sub.add_parser("raw", help="print all registers undecoded and log the frames")
    args = ap.parse_args(argv)

    link = None
    try:
        link = Link(args.port, args.baud, args.timeout, trace=args.cmd == "raw",
                    retries=0 if args.cmd == "bootloader" else None)
        if args.cmd == "read":
            cmd_read(link, decoded=True)
        elif args.cmd == "raw":
            cmd_read(link, decoded=False)
        elif args.cmd == "target":
            cmd_target(link, args.celsius)
        elif args.cmd == "clear":
            cmd_clear(link, args.code)
        elif args.cmd == "bootloader":
            cmd_bootloader(link, force=args.force)
    except ProbeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # timeouts and serial errors surface in several types across pymodbus 3.x
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if link is not None:
            link.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
