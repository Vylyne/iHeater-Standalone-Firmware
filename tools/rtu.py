"""Minimal Modbus RTU master (stdlib plus pyserial) for the link bootloader.

Supports FC03/FC04 reads, FC06 and FC10 writes. It is single shot: nothing is
retried, so a caller that sends something destructive controls resends itself.
`read` and `write` match link_probe.Link, so link_flash.cool_down works on it."""
import struct

import link_probe


class RtuError(link_probe.ProbeError):
    pass


class RtuException(link_probe.ExceptionReply):
    pass


def crc16(data):
    """Modbus CRC-16 (poly 0xA001, init 0xFFFF). On the wire it goes low byte first."""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


class RtuMaster:
    def __init__(self, port, slave=1, timeout=1.0, baud=115200):
        if isinstance(port, str):
            try:
                import serial
            except ImportError as exc:
                raise RtuError(f"pyserial is not installed ({exc}); run: pip install pyserial") from exc
            try:
                port = serial.Serial(port, baud, bytesize=8, parity="N", stopbits=1, timeout=timeout)
            except (serial.SerialException, OSError) as exc:
                raise RtuError(f"cannot open {port}: {exc}") from exc
        self.port = port
        self.slave = slave
        self.timeout = timeout
        self.port.timeout = timeout

    def close(self):
        close = getattr(self.port, "close", None)
        if close:
            close()

    def _recv(self, n, what):
        data = self.port.read(n)
        if len(data) != n:
            raise RtuError(f"{what}: no response" if not data else f"{what}: short reply ({len(data)} of {n} bytes)")
        return data

    def _transact(self, pdu, reply_len, what, timeout):
        """Send slave+pdu+CRC; return the validated reply frame (without CRC)."""
        request = bytes([self.slave]) + pdu
        request += struct.pack("<H", crc16(request))
        saved = self.port.timeout
        self.port.timeout = self.timeout if timeout is None else timeout
        try:
            self.port.reset_input_buffer()
            self.port.write(request)
            head = self._recv(2, what)
            if head[1] & 0x80:
                rest = self._recv(3, what)
                reply_len = 5
            else:
                rest = self._recv(reply_len - 2, what) if reply_len > 2 else b""
        finally:
            self.port.timeout = saved
        reply = head + rest
        if struct.unpack("<H", reply[-2:])[0] != crc16(reply[:-2]):
            raise RtuError(f"{what}: bad CRC in reply")
        if reply[0] != self.slave:
            raise RtuError(f"{what}: reply from slave {reply[0]}, expected {self.slave}")
        if reply[1] & 0x80:
            if reply[1] & 0x7F != pdu[0]:
                raise RtuError(f"{what}: exception for function 0x{reply[1] & 0x7F:02X}, expected 0x{pdu[0]:02X}")
            code = reply[2]
            raise RtuException(
                f"{what}: Modbus exception 0x{code:02X} ({link_probe.MODBUS_EXCEPTIONS.get(code, '?')})", code)
        if reply[1] != pdu[0]:
            raise RtuError(f"{what}: reply function 0x{reply[1]:02X}, expected 0x{pdu[0]:02X}")
        return reply[:-2]

    def read(self, holding, address, count):
        fn = 3 if holding else 4
        what = f"read {'holding' if holding else 'input'} 0x{address:04X}"
        body = self._transact(struct.pack(">BHH", fn, address, count), 5 + 2 * count, what, None)
        if body[2] != 2 * count:
            raise RtuError(f"{what}: byte count {body[2]}, expected {2 * count}")
        return list(struct.unpack(f">{count}H", body[3:]))

    def write(self, address, value, timeout=None):
        pdu = struct.pack(">BHH", 6, address, value)
        what = f"write 0x{address:04X}"
        body = self._transact(pdu, 8, what, timeout)
        if body[1:] != pdu:
            raise RtuError(f"{what}: reply does not echo the request")

    def write_many(self, address, values, timeout=None):
        count = len(values)
        pdu = struct.pack(">BHHB", 16, address, count, 2 * count) + struct.pack(f">{count}H", *values)
        what = f"write {count} registers at 0x{address:04X}"
        body = self._transact(pdu, 8, what, timeout)
        if body[1:] != pdu[:5]:
            raise RtuError(f"{what}: reply address/count mismatch")
