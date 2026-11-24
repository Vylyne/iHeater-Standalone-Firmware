"""Tests for link_flash's ROM bootloader exchange, against a fake AN3155 ROM
that can refuse, lose or half-do a transfer on request."""
import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import link_flash  # noqa: E402
from link_flash import FLASH_BASE, FlashError, flash  # noqa: E402

ACK, NACK = 0x79, 0x1F
CMDS = bytes([0x00, 0x01, 0x02, 0x11, 0x21, 0x31, 0x44, 0x63, 0x73, 0x82, 0x92])
link_flash.REALIGN_GAP = 0  # the fake answers at once


def xor(data):
    out = 0
    for b in data:
        out ^= b
    return out


class FakeRom:
    """The serial port, with an STM32F04x ROM bootloader on the far end.

    fault(phase, addr) picks what happens at one host phase: None (normal),
    "nack" (refused as a bad checksum; nothing done), "drop" (done, but the
    reply never arrives), "lose" (a host byte went missing, so the ROM waits
    for one more and then refuses), "partial" (a write programs half its
    bytes, then is refused), "corrupt" (a read sends one wrong byte).
    Phases: write-address, write-data, read-address, read-count, erase."""

    def __init__(self, fault=None, size=32 * 1024):
        self.flash = bytearray(b"\x00" * size)  # not blank until erased
        self.fault = fault or (lambda phase, addr: None)
        self.out = bytearray()
        self.timeout = None
        self.writes = []      # (addr, len) of every programmed write
        self.went = None
        self.gen = self._run()
        next(self.gen)

    # pyserial's interface, as far as link_flash uses it
    def write(self, data):
        for b in bytes(data):
            self.gen.send(b)
        return len(data)

    def flush(self):
        pass

    def read(self, n):
        got = bytes(self.out[:n])
        del self.out[:n]
        return got

    def reset_input_buffer(self):
        self.out.clear()

    # the ROM
    def _take(self, n):
        data = bytearray()
        for _ in range(n):
            data.append((yield))
        return bytes(data)

    def _phase(self, phase, addr, ok):
        """Answer one phase; True when the command goes on."""
        f = self.fault(phase, addr)
        if f == "lose":
            yield from self._take(1)
            ok = False
        if f == "nack" or not ok:
            self.out.append(NACK)
            return False
        if f != "drop":
            self.out.append(ACK)
        return True

    def _address(self, phase):
        raw = yield from self._take(5)
        addr = int.from_bytes(raw[:4], "big")
        ok = yield from self._phase(phase, addr, xor(raw[:4]) == raw[4])
        return addr if ok else None

    def _run(self):
        while (yield) != 0x7F:
            pass
        self.out.append(ACK)
        while True:
            c, c2 = yield from self._take(2)
            if c ^ c2 != 0xFF:
                self.out.append(NACK)
                continue
            if c == 0x00:
                self.out += bytes([ACK, len(CMDS), 0x31]) + CMDS + bytes([ACK])
            elif c == 0x02:
                self.out += bytes([ACK, 1, 0x04, 0x45, ACK])
            elif c == 0x44:
                self.out.append(ACK)
                head = yield from self._take(2)
                n = int.from_bytes(head, "big")
                assert n < 0xFFF0, "special erase (mass or bank erase)"
                rest = yield from self._take(2 * (n + 1) + 1)
                pages = [int.from_bytes(rest[i:i + 2], "big") for i in range(0, 2 * (n + 1), 2)]
                if (yield from self._phase("erase", None, xor(head + rest[:-1]) == rest[-1])):
                    for p in pages:
                        self.flash[p * 1024:(p + 1) * 1024] = b"\xFF" * 1024
            elif c == 0x31:
                self.out.append(ACK)
                addr = yield from self._address("write-address")
                if addr is None:
                    continue
                n = (yield from self._take(1))[0]
                body = yield from self._take(n + 2)
                data, ok = body[:-1], xor(bytes([n]) + body[:-1]) == body[-1]
                off = addr - FLASH_BASE
                f = self.fault("write-data", addr)
                if f == "partial":
                    self._program(off, data[:len(data) // 2])
                    self.out.append(NACK)
                    continue
                if f == "lose":
                    yield from self._take(1)
                    ok = False
                if f == "nack" or not ok or not self._program(off, data):
                    self.out.append(NACK)
                    continue
                if f != "drop":
                    self.out.append(ACK)
            elif c == 0x11:
                self.out.append(ACK)
                addr = yield from self._address("read-address")
                if addr is None:
                    continue
                cnt = yield from self._take(2)
                f = self.fault("read-count", addr)
                if f == "nack" or cnt[0] ^ cnt[1] != 0xFF:
                    self.out.append(NACK)
                    continue
                off = addr - FLASH_BASE
                data = bytearray(self.flash[off:off + cnt[0] + 1])
                if f == "corrupt":
                    data[0] ^= 0x40
                self.out += bytes([ACK]) + data
            elif c == 0x21:
                self.out.append(ACK)
                self.went = yield from self._address("go")
                while True:
                    yield
            else:
                self.out.append(NACK)

    def _program(self, off, data):
        if any(b != 0xFF for b in self.flash[off:off + len(data)]):
            return False  # PGERR: not erased
        self.flash[off:off + len(data)] = data
        self.writes.append((FLASH_BASE + off, len(data)))
        return True


IMAGE = bytes([0x00, 0x18, 0x00, 0x20, 0x01, 0x01, 0x00, 0x08]) + bytes(
    (i * 7 + 3) & 0xFF for i in range(2900))


def once(phase, addr, what, times=1):
    """A fault that hits the given phase at the given address `times` times."""
    left = [times]

    def fault(p, a):
        if p == phase and a == addr and left[0]:
            left[0] -= 1
            return what
        return None
    return fault


def run(rom, image=IMAGE):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        flash(rom, image, entered=True)
    return out.getvalue()


class Clean(unittest.TestCase):
    def test_flashes_and_starts(self):
        rom = FakeRom()
        text = run(rom)
        padded = IMAGE + b"\xFF" * (-len(IMAGE) % 4)
        self.assertEqual(bytes(rom.flash[:len(padded)]), padded)
        self.assertEqual(rom.writes[-1], (FLASH_BASE, 4))  # word 0 last
        self.assertEqual(rom.went, FLASH_BASE)
        self.assertNotIn("retrying", text)


class Retries(unittest.TestCase):
    def check_ok(self, rom):
        text = run(rom)
        padded = IMAGE + b"\xFF" * (-len(IMAGE) % 4)
        self.assertEqual(bytes(rom.flash[:len(padded)]), padded)
        self.assertEqual(rom.went, FLASH_BASE)
        # Only the flasher's own chunks were programmed, never a stray write.
        chunks = {(FLASH_BASE + off, 256) for off in range(256, len(padded), 256)}
        chunks = {(a, min(n, FLASH_BASE + len(padded) - a)) for a, n in chunks}
        chunks |= {(FLASH_BASE + 4, 252), (FLASH_BASE, 4)}
        self.assertEqual(set(rom.writes), chunks)
        self.assertEqual(len(rom.writes), len(chunks))
        return text

    def test_write_data_nack(self):
        text = self.check_ok(FakeRom(once("write-data", 0x08000200, "nack")))
        self.assertIn("write at 0x08000200 (data): NACK; retrying", text)

    def test_write_address_nack(self):
        text = self.check_ok(FakeRom(once("write-address", 0x08000300, "nack")))
        self.assertIn("write at 0x08000300 (address): NACK; retrying", text)

    def test_read_address_nack(self):
        text = self.check_ok(FakeRom(once("read-address", 0x08000500, "nack")))
        self.assertIn("read at 0x08000500 (address): NACK; retrying", text)

    def test_erase_nack(self):
        self.check_ok(FakeRom(once("erase", None, "nack")))

    def test_erase_lost_byte(self):
        self.check_ok(FakeRom(once("erase", None, "lose")))

    def test_erase_lost_ack(self):
        self.check_ok(FakeRom(once("erase", None, "drop")))

    def test_two_nacks_in_a_row(self):
        self.check_ok(FakeRom(once("write-data", 0x08000200, "nack", times=2)))

    def test_lost_ack_after_a_good_write(self):
        # The chunk was programmed; only the ACK went missing. The readback
        # shows the image, so the flasher goes on without writing it again.
        rom = FakeRom(once("write-data", 0x08000200, "drop"))
        text = self.check_ok(rom)
        self.assertIn("write at 0x08000200 (data): timeout", text)
        self.assertEqual([w for w in rom.writes if w[0] == 0x08000200], [(0x08000200, 256)])

    def test_lost_host_byte(self):
        # The ROM is one byte short and waits; the flasher gets back in step.
        self.check_ok(FakeRom(once("write-data", 0x08000200, "lose")))

    def test_lost_byte_in_address(self):
        self.check_ok(FakeRom(once("write-address", 0x08000400, "lose")))

    def test_lost_ack_in_address(self):
        # The ROM took the address and waits for data the flasher won't send.
        self.check_ok(FakeRom(once("write-address", 0x08000400, "drop")))

    def test_bad_byte_in_verify_read(self):
        text = self.check_ok(FakeRom(once("read-count", 0x08000600, "corrupt")))
        self.assertNotIn("mismatch", text)


class GivesUp(unittest.TestCase):
    def test_nack_every_time(self):
        rom = FakeRom(once("write-data", 0x08000200, "nack", times=99))
        with self.assertRaisesRegex(FlashError, r"write at 0x08000200 \(data\): NACK"):
            run(rom)
        self.assertIsNone(rom.went)

    def test_half_written_chunk(self):
        rom = FakeRom(once("write-data", 0x08000200, "partial"))
        with self.assertRaisesRegex(FlashError, "neither blank nor the image"):
            run(rom)
        self.assertIsNone(rom.went)
        self.assertEqual(rom.flash[:4], b"\xFF" * 4)  # word 0 never written

    def test_flash_really_differs(self):
        class Stuck(FakeRom):
            def _program(self, off, data):
                ok = super()._program(off, data)
                if ok and FLASH_BASE + off == 0x08000700:
                    self.flash[off + 10] ^= 1
                return ok
        rom = Stuck()
        with self.assertRaisesRegex(FlashError, "verify at 0x08000700: data mismatch"):
            run(rom)
        self.assertIsNone(rom.went)


class FakeLink:
    """link_probe.Link-shaped: input reads come from `regs` (a value, or an
    Exception to raise); writes are logged in `writes`."""

    def __init__(self, regs, writes):
        self.regs = regs
        self.writes = writes

    def read(self, holding, address, count):
        v = self.regs.get(address, 0)
        if isinstance(v, Exception):
            raise v
        return [v]

    def write(self, address, value):
        self.writes.append((address, value))

    def close(self):
        pass


def enter(regs, refuse=True):
    import link_probe

    writes = []
    reads = []

    class Spy(FakeLink):
        def read(self, holding, address, count):
            reads.append(address)
            return super().read(holding, address, count)

    def factory(port, baud, timeout, trace=False, retries=None):
        return Spy(regs, writes)

    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        try:
            link_flash.enter_bootloader("COM9", 115200, 0, link_factory=factory,
                                        sleep=lambda s: None, refuse_linkboot=refuse)
            err = None
        except FlashError as exc:
            err = exc
    return err, writes, reads, link_probe


class CombinedOverRom(unittest.TestCase):
    def setUp(self):
        from test_build_marker import make_image
        import build_marker
        self.bl = build_marker.patch(make_image(size=1500, build_type=3), 0x11111111, 0)
        self.app = build_marker.patch(make_image(size=3000, build_type=2), 0x22222222, 0)
        self.image = build_marker.combine(self.bl, self.app)
        self.build_marker = build_marker

    def test_combined_flashes_over_rom(self):
        kind, _ = link_flash.check_image(self.image)
        self.assertEqual(kind, "combined")
        self.assertLessEqual(len(self.image), link_flash.MAX_IMAGE)
        rom = FakeRom()
        run(rom, self.image)
        padded = self.image + b"\xFF" * (-len(self.image) % 4)
        self.assertEqual(bytes(rom.flash[:len(padded)]), padded)
        self.assertEqual(rom.writes[-1], (FLASH_BASE, 4))  # word 0 last
        self.assertEqual(rom.went, FLASH_BASE)
        self.assertTrue(all(a + n <= 0x08007800 for a, n in rom.writes))
        self.assertEqual(bytes(rom.flash[0x7800:]), b"\x00" * (0x8000 - 0x7800))  # untouched

    def test_combined_refused_when_board_has_linkboot(self):
        err, writes, _, _ = enter({0x00: 1, 0x16: 0x0100})
        self.assertIsInstance(err, FlashError)
        self.assertIn("already has the link bootloader", str(err))
        self.assertEqual(writes, [])

    def test_combined_refused_when_bootloader_answers(self):
        err, writes, _, _ = enter({0x00: 0x8001})
        self.assertIsInstance(err, FlashError)
        self.assertIn("already has the link bootloader", str(err))
        self.assertEqual(writes, [])

    def test_combined_proceeds_on_old_firmware(self):
        import link_probe
        err, writes, _, _ = enter({0x00: 1, 0x16: link_probe.ExceptionReply("illegal address", 2)})
        self.assertIsNone(err)
        self.assertIn((link_probe.CONTROL_BASE + 2, 0xB007), writes)

    def test_combined_fails_closed_on_unclear_answers(self):
        import link_probe
        cases = [
            {0x00: 1, 0x16: link_probe.ProbeError("no response")},
            {0x00: 1, 0x16: link_probe.ExceptionReply("busy", 6)},
            {0x00: 7},
        ]
        for regs in cases:
            err, writes, _, _ = enter(regs)
            self.assertIsInstance(err, FlashError, regs)
            self.assertEqual(writes, [], regs)

    def test_no_guard_without_refuse(self):
        err, writes, reads, _ = enter({0x00: 0x8001, 0x16: 0x0100}, refuse=False)
        self.assertIsNone(err)
        self.assertNotIn(0x16, reads)
        self.assertEqual(len(writes), 1)

    def test_no_modbus_answer_is_not_blocked_by_the_guard(self):
        import link_probe
        err, writes, reads, _ = enter({0x00: link_probe.ProbeError("no response")})
        # the guard steps aside; the existing flow goes on as it does today
        self.assertIsNone(err)
        self.assertNotIn(0x16, reads)
        self.assertEqual(writes, [(link_probe.CONTROL_BASE + 2, 0xB007)])

    def test_combined_bad_half_exit_2(self):
        bad = bytearray(self.image)
        bad[0x200] ^= 1
        path = os.path.join(os.environ.get("TEMP", "."), "task8_bad_combined.bin")
        with open(path, "wb") as f:
            f.write(bad)
        self.addCleanup(os.remove, path)
        from unittest import mock
        with mock.patch.object(link_flash, "enter_bootloader") as eb, \
                mock.patch("serial.Serial") as ser, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(link_flash.main(["COM9", path, "--enter"]), 2)
        eb.assert_not_called()
        ser.assert_not_called()

    def _main_enter(self, data, name):
        from unittest import mock
        path = os.path.join(os.environ.get("TEMP", "."), name)
        with open(path, "wb") as f:
            f.write(data)
        self.addCleanup(os.remove, path)
        with mock.patch.object(link_flash, "enter_bootloader", return_value=True) as eb,                 mock.patch.object(link_flash, "flash"), mock.patch("serial.Serial"),                 mock.patch.object(link_flash.time, "sleep"),                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(link_flash.main(["COM9", path, "--enter"]), 0)
        return eb

    def test_main_passes_refuse_for_every_rom_path_enter(self):
        from test_build_marker import make_image
        eb = self._main_enter(self.image, "task8_combined.bin")
        self.assertTrue(eb.call_args.kwargs["refuse_linkboot"])
        rom = self.build_marker.patch(make_image(size=3000, build_type=1), 0x33333333, 0)
        eb = self._main_enter(rom, "task8_rom.bin")
        self.assertTrue(eb.call_args.kwargs["refuse_linkboot"])

    def test_zero_version_message_is_not_try_again(self):
        err, writes, _, _ = enter({0x00: 1, 0x16: 0})
        self.assertIsInstance(err, FlashError)
        self.assertEqual(writes, [])
        text = str(err)
        self.assertNotIn("try again", text)
        self.assertIn("no link bootloader", text)
        self.assertIn("_full_", text)
        self.assertIn("--enter", text)


if __name__ == "__main__":
    unittest.main()
