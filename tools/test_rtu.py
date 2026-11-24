"""Tests for the stdlib Modbus RTU master, against a scripted fake port."""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import link_probe  # noqa: E402
import rtu  # noqa: E402


def frame(body):
    return bytes(body) + struct.pack("<H", rtu.crc16(bytes(body)))


class FakePort:
    """Records writes; read(n) hands out up to n bytes of the canned reply."""

    def __init__(self, reply=b""):
        self.reply = bytearray(reply)
        self.writes = []
        self.timeout = 1.0
        self.timeouts_seen = []
        self.flushed = 0
        self.closed = False

    def reset_input_buffer(self):
        self.flushed += 1

    def write(self, data):
        self.writes.append(bytes(data))
        return len(data)

    def read(self, n):
        self.timeouts_seen.append(self.timeout)
        out = bytes(self.reply[:n])
        del self.reply[:n]
        return out

    def close(self):
        self.closed = True


class RtuTests(unittest.TestCase):
    def test_crc16_known(self):
        self.assertEqual(rtu.crc16(bytes([1, 3, 0, 0, 0, 10])), 0xCDC5)
        self.assertEqual(frame([1, 3, 0, 0, 0, 10])[-2:], bytes([0xC5, 0xCD]))

    def test_read_input_frame_and_decode(self):
        port = FakePort(frame([1, 4, 4, 0x01, 0x02, 0xFF, 0xFE]))
        m = rtu.RtuMaster(port)
        self.assertEqual(m.read(False, 0x0010, 2), [0x0102, 0xFFFE])
        self.assertEqual(port.writes, [frame([1, 4, 0, 0x10, 0, 2])])
        self.assertEqual(port.flushed, 1)

    def test_read_holding_uses_fc03(self):
        port = FakePort(frame([1, 3, 2, 0, 7]))
        self.assertEqual(rtu.RtuMaster(port).read(True, 5, 1), [7])
        self.assertEqual(port.writes[0][1], 3)

    def test_write_single_echo(self):
        req = frame([1, 6, 0x01, 0x02, 0xB0, 0x07])
        port = FakePort(req)
        rtu.RtuMaster(port).write(0x0102, 0xB007)
        self.assertEqual(port.writes, [req])

    def test_write_single_bad_echo(self):
        port = FakePort(frame([1, 6, 0x01, 0x02, 0xB0, 0x08]))
        with self.assertRaises(rtu.RtuError):
            rtu.RtuMaster(port).write(0x0102, 0xB007)

    def test_write_many_frame(self):
        values = list(range(65))
        port = FakePort(frame([1, 16, 0x10, 0x00, 0, 65]))
        rtu.RtuMaster(port).write_many(0x1000, values)
        req = port.writes[0]
        self.assertEqual(len(req), 139)
        self.assertEqual(req[:7], bytes([1, 16, 0x10, 0, 0, 65, 130]))
        self.assertEqual(req[7:9], b"\x00\x00")
        self.assertEqual(req[-4:-2], struct.pack(">H", 64))
        self.assertEqual(req, frame(req[:-2]))

    def test_write_many_bad_reply_count(self):
        port = FakePort(frame([1, 16, 0x10, 0x00, 0, 64]))
        with self.assertRaises(rtu.RtuError):
            rtu.RtuMaster(port).write_many(0x1000, [0] * 65)

    def test_exception_reply(self):
        port = FakePort(frame([1, 0x83, 2]))
        with self.assertRaises(rtu.RtuException) as cm:
            rtu.RtuMaster(port).read(True, 0, 1)
        self.assertEqual(cm.exception.code, 2)
        self.assertIsInstance(cm.exception, link_probe.ExceptionReply)
        self.assertEqual(port.reply, b"")

    def test_bad_crc_reply(self):
        bad = bytearray(frame([1, 3, 2, 0, 7]))
        bad[-1] ^= 0xFF
        with self.assertRaises(rtu.RtuError):
            rtu.RtuMaster(FakePort(bad)).read(True, 0, 1)

    def test_timeout(self):
        with self.assertRaises(rtu.RtuError):
            rtu.RtuMaster(FakePort(b"")).read(True, 0, 1)

    def test_short_reply(self):
        with self.assertRaises(rtu.RtuError):
            rtu.RtuMaster(FakePort(frame([1, 3, 2, 0, 7])[:-3])).read(True, 0, 1)

    def test_wrong_slave(self):
        with self.assertRaises(rtu.RtuError):
            rtu.RtuMaster(FakePort(frame([2, 3, 2, 0, 7]))).read(True, 0, 1)

    def test_wrong_function(self):
        with self.assertRaises(rtu.RtuError):
            rtu.RtuMaster(FakePort(frame([1, 4, 2, 0, 7]))).read(True, 0, 1)

    def test_wrong_byte_count(self):
        with self.assertRaises(rtu.RtuError):
            rtu.RtuMaster(FakePort(frame([1, 3, 4, 0, 7, 0, 0]))).read(True, 0, 1)

    def test_call_timeout_overrides_then_restores(self):
        port = FakePort(frame([1, 6, 0, 1, 0, 2]))
        m = rtu.RtuMaster(port, timeout=0.5)
        m.write(1, 2, timeout=3.0)
        self.assertEqual(set(port.timeouts_seen), {3.0})
        self.assertEqual(port.timeout, 0.5)

    def test_close(self):
        port = FakePort()
        rtu.RtuMaster(port).close()
        self.assertTrue(port.closed)


if __name__ == "__main__":
    unittest.main()
