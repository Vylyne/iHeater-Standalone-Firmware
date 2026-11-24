"""Tests for the link-bootloader flasher, against a fake board on a fake port."""
import contextlib
import io
import os
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import build_marker  # noqa: E402
import link_flash  # noqa: E402
import linkboot_flash  # noqa: E402
import rtu  # noqa: E402
from test_build_marker import make_image  # noqa: E402


def frame(body):
    return bytes(body) + struct.pack("<H", rtu.crc16(bytes(body)))


class FakeBoard:
    """Serial-like fake that answers whole request frames.

    `hook(n, request)` (n counts frames received) may return "drop_request",
    "drop_reply" or "corrupt"; the request is only acted on for the last two
    of those and for None."""

    def __init__(self, mode="app", old=False, hook=None, heater=300, target=0):
        self.mode = mode            # "app" or "boot"
        self.old = old              # old firmware: input 0x16 is an exception
        self.hook = hook
        self.heater = heater
        self.target = target
        self.timeout = 1.0
        self.out = bytearray()
        self.requests = []
        self.flash = {}             # chunk index -> 128 bytes
        self.app_image = None
        self.last_error = 0
        self.app_check = 0
        self.expected = None        # padded image the board accepts at boot
        self.boot_refusals = 0
        self.stuck_after_erase = {}  # junk left in flash by the first erase
        self.erases = 0
        self.entry_flag = False
        self.closed = False

    # serial-like interface
    def reset_input_buffer(self):
        self.out.clear()

    def read(self, n):
        data = bytes(self.out[:n])
        del self.out[:n]
        return data

    def close(self):
        self.closed = True

    def write(self, data):
        data = bytes(data)
        self.requests.append(data)
        action = self.hook(len(self.requests), data) if self.hook else None
        if action == "drop_request":
            return len(data)
        assert data[-2:] == struct.pack("<H", rtu.crc16(data[:-2])), "flasher sent a bad CRC"
        reply = self.handle(data[1:-2])
        if reply is not None and action != "drop_reply":
            reply = bytearray(frame([data[0]] + list(reply)))
            if action == "corrupt":
                reply[3] ^= 0xFF
            self.out += reply
        return len(data)

    # board behaviour
    def exc(self, fn, code):
        return bytes([fn | 0x80, code])

    def handle(self, pdu):
        fn = pdu[0]
        if fn == 4:
            addr, count = struct.unpack(">HH", pdu[1:5])
            return self.read_input(addr, count)
        if fn == 6:
            addr, value = struct.unpack(">HH", pdu[1:5])
            return self.write_single(addr, value, pdu)
        if fn == 16:
            addr, count, nbytes = struct.unpack(">HHB", pdu[1:6])
            return self.write_chunk(addr, count, pdu[6:6 + nbytes], pdu)
        return self.exc(fn, 1)

    def reg(self, addr):
        if self.mode == "app":
            return {0x00: 1, 0x04: 0, 0x0A: self.heater, 0x0C: self.target}.get(addr, 0)
        return {0x00: 0x8001, 0x01: 0x0100, 0x04: self.app_check,
                0x05: self.last_error, 0x07: len(self.flash)}.get(addr, 0)

    def read_input(self, addr, count):
        if self.mode == "app" and addr == 0x16:
            if self.old:
                return self.exc(4, 2)
            return bytes([4, 2 * count]) + struct.pack(">H", 0x0100) * count
        vals = [self.reg(addr + i) for i in range(count)]
        return bytes([4, 2 * count]) + struct.pack(f">{count}H", *vals)

    def write_single(self, addr, value, pdu):
        echo = pdu[:5]
        if self.mode == "app":
            if addr == 0x0100:
                self.target = value
                return echo
            if addr == 0x0102 and value == 0xB007:
                self.entry_flag = True
                self.mode = "boot"
                self.flash = {}
                self.last_error = 0
                return echo
            return self.exc(6, 2)
        if addr != 0x0300:
            return self.exc(6, 2)
        if value == 1:
            self.erases += 1
            self.flash = {}
            if self.erases == 1:
                self.flash.update(self.stuck_after_erase)
            return echo
        if value == 2:
            if self.boot_refusals:
                self.boot_refusals -= 1
                self.last_error, self.app_check = 5, 4
                return self.exc(6, 4)
            blob = b"".join(self.flash.get(i, b"\xFF" * 128) for i in range(len(self.flash)))
            if blob != self.expected:
                self.last_error, self.app_check = 5, 4
                return self.exc(6, 4)
            self.app_image = blob
            self.mode = "app"
            return echo
        return self.exc(6, 3)

    def write_chunk(self, addr, count, data, pdu):
        if self.mode != "boot" or addr != 0x0310 or count != 65:
            return self.exc(16, 2)
        idx = struct.unpack(">H", data[:2])[0]
        body = data[2:]
        if idx > 223:
            self.last_error = 2
            return self.exc(16, 4)
        old = self.flash.get(idx)
        if old is not None and old not in (body, b"\xFF" * 128):
            self.last_error = 3
            return self.exc(16, 4)
        self.flash[idx] = body
        return pdu[:5]


class Fixture(unittest.TestCase):
    def setUp(self):
        out = contextlib.redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.now = 0.0
        self.sleeps = []

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s

    def clock(self):
        return self.now

    def flash(self, board, image, cool_timeout=60.0):
        board.expected = image + b"\xFF" * (-len(image) % 128)
        master = rtu.RtuMaster(board)
        linkboot_flash.flash_linkboot(master, image, cool_timeout,
                                      sleep=self.sleep, clock=self.clock)

    @staticmethod
    def image(n=1000):
        return bytes((i * 7 + 3) & 0xFF for i in range(n))

    @staticmethod
    def sent(board, fn, addr=None):
        return [r for r in board.requests
                if r[1] == fn and (addr is None or struct.unpack(">H", r[2:4])[0] == addr)]


class FlashTests(Fixture):
    def test_full_flash_from_app(self):
        board = FakeBoard(target=500, heater=800)
        img = self.image(1000)
        # heater cools between polls
        orig = board.read_input

        def cooling(addr, count):
            if addr == 0x0A:
                board.heater = max(300, board.heater - 300)
            return orig(addr, count)
        board.read_input = cooling
        self.flash(board, img)
        self.assertEqual(board.mode, "app")
        self.assertEqual(board.app_image, img + b"\xFF" * (-len(img) % 128))
        entry = [i for i, r in enumerate(board.requests) if r[1] == 6 and r[2:4] == b"\x01\x02"]
        self.assertEqual(len(entry), 1)
        self.assertEqual(board.requests[entry[0]][4:6], b"\xB0\x07")
        self.assertEqual(board.target, 0)
        self.assertEqual(len(self.sent(board, 16, 0x0310)), 8)
        self.assertTrue(all(r[1] in (4, 6, 16) for r in board.requests))

    def test_already_in_bootloader_skips_entry(self):
        board = FakeBoard(mode="boot")
        self.flash(board, self.image(300))
        self.assertEqual(board.mode, "app")
        self.assertEqual(self.sent(board, 6, 0x0102), [])
        self.assertEqual(self.sent(board, 4, 0x0016), [])
        self.assertEqual(self.sent(board, 4, 0x000C), [])

    def test_refuses_board_without_linkboot(self):
        board = FakeBoard(old=True)
        with self.assertRaisesRegex(linkboot_flash.LinkbootError, "link bootloader"):
            self.flash(board, self.image(300))
        self.assertEqual(self.sent(board, 6), [])
        self.assertEqual(board.mode, "app")

    def test_unexpected_input_zero(self):
        board = FakeBoard()
        board.reg = lambda addr: 7
        with self.assertRaises(linkboot_flash.LinkbootError):
            self.flash(board, self.image(300))
        self.assertEqual(self.sent(board, 6), [])

    def test_lost_reply_resends_same_frame(self):
        board = FakeBoard(mode="boot", hook=lambda n, r: "drop_reply" if r[1] == 16 and n == 4 else None)
        self.flash(board, self.image(600))
        chunks = self.sent(board, 16)
        self.assertEqual(len(chunks), 6)
        self.assertEqual(len(set(chunks)), 5)
        self.assertEqual(board.mode, "app")

    def test_lost_request_resends(self):
        board = FakeBoard(mode="boot", hook=lambda n, r: "drop_request" if n == 3 else None)
        self.flash(board, self.image(300))
        self.assertEqual(board.mode, "app")

    def test_corrupt_reply_resends(self):
        board = FakeBoard(mode="boot", hook=lambda n, r: "corrupt" if r[1] == 16 and n == 4 else None)
        self.flash(board, self.image(600))
        self.assertEqual(len(self.sent(board, 16)), 6)
        self.assertEqual(board.mode, "app")

    def test_gives_up_after_five_tries(self):
        board = FakeBoard(mode="boot", hook=lambda n, r: "drop_request" if r[1] == 16 else None)
        with self.assertRaisesRegex(linkboot_flash.LinkbootError, "5 tries"):
            self.flash(board, self.image(300))
        self.assertEqual(len(self.sent(board, 16)), 5)
        self.assertEqual(len(set(self.sent(board, 16))), 1)

    def test_lost_entry_reply_still_polls(self):
        board = FakeBoard(hook=lambda n, r: "drop_reply" if r[1] == 6 and r[2:4] == b"\x01\x02" else None)
        self.flash(board, self.image(300))
        # every try is answered by silence, so the same frame goes out TRIES times
        self.assertEqual(len(self.sent(board, 6, 0x0102)), linkboot_flash.TRIES)
        self.assertEqual(board.mode, "app")

    def test_first_entry_reply_lost_resend_gets_bootloader_exception(self):
        # The board took 0xB007 and reset; only the first reply is lost. The
        # resend reaches the bootloader, which answers exception 0x02.
        board = FakeBoard(hook=lambda n, r: "drop_reply" if r[1] == 6 and r[2:4] == b""
                          and len(self.sent_so_far(board, 0x0102)) == 1 else None)
        self.flash(board, self.image(300))
        self.assertEqual(len(self.sent(board, 6, 0x0102)), 2)
        self.assertEqual(board.mode, "app")

    def sent_so_far(self, board, addr):
        return self.sent(board, 6, addr)

    def test_lost_0x16_read_never_sends_entry(self):
        board = FakeBoard(hook=lambda n, r: "drop_reply" if r[1] == 4 and r[2:4] == b"\x00\x16" else None)
        with self.assertRaises(linkboot_flash.LinkbootError):
            self.flash(board, self.image(300))
        self.assertEqual(self.sent(board, 6, 0x0102), [])
        self.assertEqual(board.mode, "app")

    def test_zero_0x16_never_sends_entry(self):
        board = FakeBoard()
        orig = board.read_input
        board.read_input = lambda a, c: bytes([4, 2 * c]) + b"\x00\x00" * c if a == 0x16 else orig(a, c)
        with self.assertRaisesRegex(linkboot_flash.LinkbootError, "link bootloader"):
            self.flash(board, self.image(300))
        self.assertEqual(self.sent(board, 6, 0x0102), [])

    def test_entry_refused_by_board(self):
        board = FakeBoard()
        board.write_single = lambda a, v, p: board.exc(6, 2) if a == 0x0102 else FakeBoard.write_single(board, a, v, p)
        with self.assertRaisesRegex(linkboot_flash.LinkbootError, "0xB007"):
            self.flash(board, self.image(300))
        self.assertEqual(len(self.sent(board, 6, 0x0102)), 1)

    def test_entry_never_reaches_bootloader(self):
        board = FakeBoard()
        orig = board.write_single

        def no_switch(a, v, p):
            r = orig(a, v, p)
            board.mode = "app"
            return r
        board.write_single = no_switch
        with self.assertRaisesRegex(linkboot_flash.LinkbootError, "bootloader"):
            self.flash(board, self.image(300))
        self.assertGreaterEqual(self.now, linkboot_flash.ENTRY_WAIT)

    def test_lost_boot_reply_polls_for_app(self):
        board = FakeBoard(mode="boot", hook=lambda n, r: "drop_reply" if r[1] == 6 and r[4:6] == b"\x00\x02" else None)
        self.flash(board, self.image(300))
        self.assertEqual(board.mode, "app")
        # one erase, then the boot frame TRIES times (the resends hit the app and get exceptions)
        self.assertEqual(len(self.sent(board, 6, 0x0300)), 1 + linkboot_flash.TRIES)

    def test_not_blank_restarts_from_erase_once(self):
        board = FakeBoard(mode="boot")
        board.stuck_after_erase = {1: b"\x12" * 128}
        self.flash(board, self.image(600))
        self.assertEqual(board.erases, 2)
        self.assertEqual(board.mode, "app")

    def test_not_blank_twice_fails(self):
        board = FakeBoard(mode="boot")
        orig = board.write_single

        def always_stuck(a, v, p):
            r = orig(a, v, p)
            if a == 0x0300 and v == 1:
                board.flash[1] = b"\x12" * 128
            return r
        board.write_single = always_stuck
        with self.assertRaisesRegex(linkboot_flash.LinkbootError, "not blank|last_error 3"):
            self.flash(board, self.image(600))
        self.assertEqual(board.erases, 2)

    def test_other_chunk_error_fails(self):
        board = FakeBoard(mode="boot")

        def bad(addr, count, data, pdu):
            board.last_error = 4
            return board.exc(16, 4)
        board.write_chunk = bad
        with self.assertRaisesRegex(linkboot_flash.LinkbootError, "last_error 4"):
            self.flash(board, self.image(300))
        self.assertEqual(board.erases, 1)

    def test_refused_boot_restarts_once_then_succeeds(self):
        board = FakeBoard(mode="boot")
        board.boot_refusals = 1
        self.flash(board, self.image(300))
        self.assertEqual(board.erases, 2)
        self.assertEqual(board.mode, "app")

    def test_refused_boot_restarts_once_then_fails(self):
        board = FakeBoard(mode="boot")
        board.boot_refusals = 2
        with self.assertRaisesRegex(linkboot_flash.LinkbootError, "app_check 4"):
            self.flash(board, self.image(300))
        self.assertEqual(board.erases, 2)

    def test_restart_budget_is_shared(self):
        board = FakeBoard(mode="boot")
        board.stuck_after_erase = {0: b"\x12" * 128}
        board.boot_refusals = 1
        with self.assertRaises(linkboot_flash.LinkbootError):
            self.flash(board, self.image(300))
        self.assertEqual(board.erases, 2)

    def test_odd_length_image(self):
        img = self.image(1001)
        board = FakeBoard(mode="boot")
        self.flash(board, img)
        last = board.flash[7]
        self.assertEqual(last[:105], img[896:])
        self.assertEqual(last[105:], b"\xFF" * 23)
        # wire format: first byte is the register's high byte
        req = self.sent(board, 16)[0]
        self.assertEqual(req[7:9], b"\x00\x00")
        self.assertEqual(req[9:11], img[:2])

    def test_never_addresses_past_chunk_223(self):
        img = self.image(28672)
        board = FakeBoard(mode="boot")
        self.flash(board, img)
        idxs = [struct.unpack(">H", r[7:9])[0] for r in self.sent(board, 16)]
        self.assertEqual(max(idxs), 223)
        self.assertEqual(len(idxs), 224)

    def test_oversize_image_sends_nothing(self):
        board = FakeBoard(mode="boot")
        with self.assertRaises(linkboot_flash.LinkbootError):
            self.flash(board, self.image(28673))
        self.assertEqual(board.requests, [])

    def test_empty_image_sends_nothing(self):
        board = FakeBoard(mode="boot")
        with self.assertRaises(linkboot_flash.LinkbootError):
            self.flash(board, b"")
        self.assertEqual(board.requests, [])


class MainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        out = contextlib.redirect_stdout(io.StringIO())
        err = contextlib.redirect_stderr(io.StringIO())
        out.__enter__()
        err.__enter__()
        self.stderr = sys.stderr
        self.addCleanup(err.__exit__, None, None, None)
        self.addCleanup(out.__exit__, None, None, None)

    def write(self, data):
        path = os.path.join(self.tmp.name, "fw.bin")
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_main_routes_by_kind(self):
        app = build_marker.patch(make_image(1000, build_type=2), 1, 0)
        rom = build_marker.patch(make_image(1000, build_type=1), 1, 0)
        bl = build_marker.patch(make_image(1000, build_type=3), 1, 0)
        with mock.patch.object(rtu, "RtuMaster") as master, \
                mock.patch.object(linkboot_flash, "flash_linkboot") as lb, \
                mock.patch.object(link_flash, "flash") as rom_flash, \
                mock.patch("serial.Serial") as ser:
            # type 3 alone: refused, nothing sent
            self.assertEqual(link_flash.main(["COM9", self.write(bl)]), 2)
            self.assertIn("build", self.stderr.getvalue())
            master.assert_not_called()
            ser.assert_not_called()
            lb.assert_not_called()
            rom_flash.assert_not_called()
            # app: link bootloader path
            self.assertEqual(link_flash.main(["COM9", self.write(app), "--enter"]), 0)
            lb.assert_called_once()
            self.assertEqual(lb.call_args.args[1], app)
            rom_flash.assert_not_called()
            master.assert_called_once()
            self.assertIn("automatic", self.stderr.getvalue() + sys.stdout.getvalue())
            # rom: ROM path
            lb.reset_mock()
            self.assertEqual(link_flash.main(["COM9", self.write(rom)]), 0)
            rom_flash.assert_called_once()
            lb.assert_not_called()

    def test_main_app_errors_are_one_line(self):
        app = build_marker.patch(make_image(1000, build_type=2), 1, 0)
        path = self.write(app)
        for exc in (linkboot_flash.LinkbootError("boom"), rtu.RtuError("no response"),
                    OSError("port gone")):
            self.stderr.seek(0)
            self.stderr.truncate()
            with mock.patch.object(rtu, "RtuMaster"), \
                    mock.patch.object(linkboot_flash, "flash_linkboot", side_effect=exc):
                self.assertEqual(link_flash.main(["COM9", path]), 1)
            lines = self.stderr.getvalue().strip().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertTrue(lines[0].startswith("error:"))

    def test_main_closes_master(self):
        app = build_marker.patch(make_image(1000, build_type=2), 1, 0)
        with mock.patch.object(rtu, "RtuMaster") as master, \
                mock.patch.object(linkboot_flash, "flash_linkboot"):
            link_flash.main(["COM9", self.write(app)])
        master.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
