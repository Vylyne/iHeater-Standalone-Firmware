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


if __name__ == "__main__":
    unittest.main()
