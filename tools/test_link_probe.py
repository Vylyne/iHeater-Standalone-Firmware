"""Tests for link_probe's logic without pymodbus or a serial port."""
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import link_probe  # noqa: E402


class FakeLink:
    """link_probe.Link-shaped. `inputs` maps an input address to a word, or to an
    Exception to raise; a block read returns consecutive addresses (0 if unset).
    Holding reads raise `holding_error` when set."""

    def __init__(self, inputs=None, holding_error=None):
        self.inputs = inputs or {}
        self.holding_error = holding_error
        self.writes = []
        self.reads = []

    def read(self, holding, address, count):
        self.reads.append((holding, address, count))
        if holding:
            if self.holding_error:
                raise self.holding_error
            return [0] * count
        words = []
        for a in range(address, address + count):
            v = self.inputs.get(a, 0)
            if isinstance(v, Exception):
                raise v
            words.append(v)
        return words

    def write(self, address, value):
        self.writes.append((address, value))

    def close(self):
        pass


def exc02():
    return link_probe.ExceptionReply("read: Modbus exception 0x02", 2)


def run(fn, *a, **kw):
    out, err = io.StringIO(), io.StringIO()
    result = None
    raised = None
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            result = fn(*a, **kw)
        except link_probe.ProbeError as e:
            raised = e
    return result, raised, out.getvalue(), err.getvalue()


class BootloaderGuard(unittest.TestCase):
    def test_nonzero_version_sends_0xB007(self):
        link = FakeLink({0x16: 0x0100})
        _, raised, out, err = run(link_probe.cmd_bootloader, link)
        self.assertIsNone(raised)
        self.assertEqual(link.writes, [(link_probe.CONTROL_BASE + 2, 0xB007)])
        self.assertIn("not erased", err)

    def test_zero_version_refused(self):
        link = FakeLink({0x16: 0})
        _, raised, out, err = run(link_probe.cmd_bootloader, link)
        self.assertIsInstance(raised, link_probe.ProbeError)
        self.assertEqual(link.writes, [])
        self.assertIn("ERASE", str(raised))
        self.assertIn("--force", str(raised))

    def test_exception_02_refused(self):
        link = FakeLink({0x16: exc02()})
        _, raised, _, _ = run(link_probe.cmd_bootloader, link)
        self.assertIsNotNone(raised)
        self.assertEqual(link.writes, [])
        self.assertIn("ERASE", str(raised))

    def test_timeout_refused(self):
        link = FakeLink({0x16: link_probe.ProbeError("no response")})
        _, raised, _, _ = run(link_probe.cmd_bootloader, link)
        self.assertIsNotNone(raised)
        self.assertEqual(link.writes, [])

    def test_force_sends_with_erase_warning(self):
        link = FakeLink({0x16: exc02()})
        _, raised, _, err = run(link_probe.cmd_bootloader, link, force=True)
        self.assertIsNone(raised)
        self.assertEqual(link.writes, [(link_probe.CONTROL_BASE + 2, 0xB007)])
        self.assertIn("ERASES the application", err)
        self.assertNotIn("not erased", err)

    def test_main_passes_force(self):
        for argv, force in ((["COM9", "bootloader"], False),
                            (["COM9", "bootloader", "--force"], True)):
            link = FakeLink({0x16: 1})
            with mock.patch.object(link_probe, "Link", return_value=link), \
                    mock.patch.object(link_probe, "cmd_bootloader") as cb:
                run(link_probe.main, argv)
            cb.assert_called_once_with(link, force=force)


class ReadAll(unittest.TestCase):
    def test_names_include_bootloader_version(self):
        self.assertEqual(link_probe.INPUT_NAMES[0x16], "bootloader_version")

    def test_app_reads_all_blocks(self):
        link = FakeLink({0x00: 1, 0x16: 0x0100})
        blocks = link_probe.read_all(link)
        self.assertEqual([b[0] for b in blocks],
                         ["Input registers", "Control (holding)", "Settings (holding)"])
        self.assertEqual(len(blocks[0][2]), 0x17)

    def test_old_firmware_falls_back_to_0x15(self):
        class Old(FakeLink):
            def read(self, holding, address, count):
                if not holding and count > 0x16:
                    raise exc02()
                return super().read(holding, address, count)

        link = Old({0x00: 1})
        blocks = link_probe.read_all(link)
        self.assertEqual(len(blocks[0][2]), 0x16)
        self.assertEqual(len(blocks), 3)

    def test_bootloader_prints_its_registers_and_skips_holding(self):
        inputs = {0: 0x8001, 1: 0x0100, 2: 1, 3: 1, 4: 0, 5: 0, 6: 27, 7: 3}
        link = FakeLink(inputs, holding_error=link_probe.ExceptionReply("illegal function", 1))
        blocks = link_probe.read_all(link)
        self.assertEqual(len(blocks), 1)
        title, base, names, words = blocks[0]
        self.assertIn("bootloader", title.lower())
        self.assertEqual(names, ["proto", "bl_version", "bl_state", "why", "app_check",
                                 "last_error", "timeout_s", "chunks_written"])
        self.assertEqual(words, [0x8001, 0x0100, 1, 1, 0, 0, 27, 3])
        self.assertFalse(any(r[0] for r in link.reads))

    def test_cmd_read_prints_bootloader(self):
        inputs = {0: 0x8001, 1: 0x0100, 2: 2, 3: 2, 4: 4, 6: 0, 7: 0}
        link = FakeLink(inputs)
        _, raised, out, _ = run(link_probe.cmd_read, link, True)
        self.assertIsNone(raised)
        self.assertIn("bl_version", out)
        self.assertIn("1.0", out)
        self.assertIn("no valid app", out)

    def test_cmd_read_app_prints_bootloader_version(self):
        link = FakeLink({0x00: 1, 0x16: 0x0100})
        _, raised, out, _ = run(link_probe.cmd_read, link, True)
        self.assertIsNone(raised)
        self.assertIn("bootloader_version", out)


if __name__ == "__main__":
    unittest.main()
