"""Parse, CRC-check and patch the 32-byte build record at image offset 0xC0.

Stdlib only. Used by the post-build step and by the PC flasher.
"""
import struct
import subprocess
import zlib
from dataclasses import dataclass

MAGIC = 0x57464869
RECORD_OFFSET = 0xC0
RECORD_SIZE = 32
RECORD_VERSION = 1
BUILD_UART = 1
BUILD_UART_LINKBOOT = 2
BUILD_LINKBOOT = 3
BL_SIZE = 2048
FLAG_DIRTY = 1
FLAG_NO_GIT = 2

_FMT = struct.Struct("<IHHHHHHIIIHH")
_CRC_OFFSET = RECORD_OFFSET + 0x14
_MIN_LEN = RECORD_OFFSET + RECORD_SIZE


class MarkerError(ValueError):
    """The image has no valid build record."""


@dataclass(frozen=True)
class Record:
    record_version: int
    record_size: int
    build_type: int
    protocol_version: int
    fw_version: int
    fw_patch: int
    image_length: int
    image_crc32: int
    git_sha: int
    flags: int


def _unpack(data):
    (_magic, rv, rs, bt, pv, fv, fp, length, crc, sha, flags,
     _reserved) = _FMT.unpack_from(data, RECORD_OFFSET)
    return Record(rv, rs, bt, pv, fv, fp, length, crc, sha, flags)


def find_record(data):
    """Return the Record, or None when the image is short or lacks the magic."""
    if len(data) < _MIN_LEN:
        return None
    if struct.unpack_from("<I", data, RECORD_OFFSET)[0] != MAGIC:
        return None
    return _unpack(data)


def image_crc(data):
    """CRC-32 of the image with the CRC field zeroed."""
    buf = bytearray(data)
    buf[_CRC_OFFSET:_CRC_OFFSET + 4] = b"\0" * 4
    return zlib.crc32(bytes(buf))


def check(data, build_types=(BUILD_UART,)):
    """Return the Record or raise MarkerError on the first failure."""
    rec = find_record(data)
    if rec is None:
        raise MarkerError("no build record in image")
    if rec.record_version != RECORD_VERSION:
        raise MarkerError(f"unsupported record version {rec.record_version}")
    if rec.record_size != RECORD_SIZE:
        raise MarkerError(f"unexpected record size {rec.record_size}")
    if rec.build_type not in build_types:
        raise MarkerError(f"wrong build type {rec.build_type}")
    if rec.image_length != len(data):
        raise MarkerError(
            f"image length {len(data)} B, record says {rec.image_length} B")
    if rec.image_crc32 != image_crc(data):
        raise MarkerError("image CRC mismatch")
    return rec


def check_combined(data):
    """Check a bootloader + app image; return (bootloader, app) Records."""
    bl = find_record(data)
    if bl is None or bl.build_type != BUILD_LINKBOOT:
        raise MarkerError("bootloader: no link-bootloader record at 0xC0")
    if bl.image_length > BL_SIZE:
        raise MarkerError(
            f"bootloader: {bl.image_length} B exceeds {BL_SIZE} B")
    try:
        bl = check(data[:bl.image_length], (BUILD_LINKBOOT,))
    except MarkerError as exc:
        raise MarkerError(f"bootloader: {exc}") from None
    if data[bl.image_length:BL_SIZE] != bytes([0xFF]) * (BL_SIZE - bl.image_length):
        raise MarkerError("bootloader padding is not all 0xFF")
    try:
        app = check(data[BL_SIZE:], (BUILD_UART_LINKBOOT,))
    except MarkerError as exc:
        raise MarkerError(f"app: {exc}") from None
    return bl, app


def combine(bl, app):
    """Join a bootloader image and an app image at the 2 KB boundary."""
    try:
        check(bl, (BUILD_LINKBOOT,))
        check(app, (BUILD_UART_LINKBOOT,))
    except MarkerError as exc:
        raise MarkerError(f"cannot combine: {exc}") from None
    if len(bl) > BL_SIZE:
        raise MarkerError(f"bootloader is {len(bl)} B, limit {BL_SIZE} B")
    return bl + bytes([0xFF]) * (BL_SIZE - len(bl)) + app


def kind(data):
    """Classify an image: "rom", "app" or "combined"; MarkerError if unusable."""
    rec = find_record(data)
    if rec is None or rec.build_type == BUILD_UART:
        return "rom"
    if rec.build_type == BUILD_UART_LINKBOOT:
        return "app"
    if rec.build_type == BUILD_LINKBOOT:
        app = find_record(data[BL_SIZE:])
        if app is not None and app.build_type == BUILD_UART_LINKBOOT:
            return "combined"
        raise MarkerError("bootloader image without an app at 0x800")
    raise MarkerError(f"unknown build type {rec.build_type}")


def patch(data, git_sha, flags):
    """Fill length, git SHA, flags and CRC into an image's build record."""
    rec = find_record(data)
    if rec is None:
        raise MarkerError("no build record in image")
    if rec.record_version != RECORD_VERSION:
        raise MarkerError(f"unsupported record version {rec.record_version}")
    if rec.record_size != RECORD_SIZE:
        raise MarkerError(f"unexpected record size {rec.record_size}")
    buf = bytearray(data)
    _FMT.pack_into(buf, RECORD_OFFSET, MAGIC, rec.record_version,
                   rec.record_size, rec.build_type, rec.protocol_version,
                   rec.fw_version, rec.fw_patch, len(data), 0,
                   git_sha, flags, 0)
    struct.pack_into("<I", buf, _CRC_OFFSET, image_crc(bytes(buf)))
    return bytes(buf)


def version_string(rec):
    """Human version, e.g. v0.5.0-1a2b3c4-dirty."""
    s = f"v{rec.fw_version >> 8}.{rec.fw_version & 0xFF}.{rec.fw_patch}"
    if rec.flags & FLAG_NO_GIT:
        return s
    s += f"-{rec.git_sha >> 4:07x}"
    if rec.flags & FLAG_DIRTY:
        s += "-dirty"
    return s


def git_info(cwd):
    """Return (sha32, flags) for HEAD in cwd; (0, FLAG_NO_GIT) without git."""
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd,
                              capture_output=True, text=True)
        if head.returncode != 0:
            return 0, FLAG_NO_GIT
        sha = int(head.stdout.strip()[:8], 16)
        diff = subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=cwd,
                              capture_output=True)
    except (OSError, ValueError):
        return 0, FLAG_NO_GIT
    return sha, 0 if diff.returncode == 0 else FLAG_DIRTY
