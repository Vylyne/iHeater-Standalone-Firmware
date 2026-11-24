"""Tests for tools/build_marker.py (stdlib unittest)."""
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from build_marker import (
    BL_SIZE, FLAG_DIRTY, FLAG_NO_GIT, MAGIC, MarkerError, RECORD_OFFSET,
    RECORD_SIZE, check, check_combined, combine, find_record, git_info,
    image_crc, kind, patch, version_string,
)
from link_flash import FlashError, check_image

_FMT = struct.Struct("<IHHHHHHIIIHH")


def make_image(size=1024, build_type=1, rv=1, rs=32):
    """Unmarked image: vector table, zero filler, record, 0xA5 filler."""
    head = struct.pack("<II", 0x20001800, 0x08000101).ljust(RECORD_OFFSET, b"\0")
    rec = _FMT.pack(MAGIC, rv, rs, build_type, 1, 0x0005, 0, 0, 0, 0, 0, 0)
    return head + rec + b"\xA5" * (size - RECORD_OFFSET - RECORD_SIZE)


class BuildMarkerTests(unittest.TestCase):
    def test_find_none_short(self):
        self.assertIsNone(find_record(make_image()[:0xDF]))

    def test_find_none_no_magic(self):
        d = bytearray(make_image())
        d[0xC0] ^= 1
        self.assertIsNone(find_record(bytes(d)))

    def test_patch_then_check(self):
        r = check(patch(make_image(), 0x1A2B3C4D, 0))
        self.assertEqual((r.image_length, r.git_sha, r.flags),
                         (1024, 0x1A2B3C4D, 0))

    def test_crc_matches_zlib(self):
        p = patch(make_image(), 0x1A2B3C4D, 0)
        z = bytearray(p)
        z[0xD4:0xD8] = b"\0" * 4
        self.assertEqual(check(p).image_crc32, zlib.crc32(bytes(z)))
        self.assertEqual(image_crc(p), zlib.crc32(bytes(z)))

    def test_patch_idempotent(self):
        p = patch(make_image(), 7, 1)
        self.assertEqual(patch(p, 7, 1), p)

    def test_check_bad_crc(self):
        d = bytearray(patch(make_image(), 1, 0))
        d[0x200] ^= 1
        with self.assertRaisesRegex(MarkerError, "CRC"):
            check(bytes(d))

    def test_check_truncated(self):
        with self.assertRaisesRegex(MarkerError, "length"):
            check(patch(make_image(), 1, 0)[:1000])

    def test_check_padded(self):
        with self.assertRaisesRegex(MarkerError, "length"):
            check(patch(make_image(), 1, 0) + b"\xff" * 16)

    def test_check_build_type(self):
        with self.assertRaisesRegex(MarkerError, "build type"):
            check(patch(make_image(build_type=2), 1, 0))

    def test_check_record_version(self):
        img = make_image(rv=2)
        with self.assertRaisesRegex(MarkerError, "version"):
            check(img)
        with self.assertRaises(MarkerError):
            patch(img, 1, 0)

    def test_check_record_size(self):
        with self.assertRaisesRegex(MarkerError, "size"):
            check(make_image(rs=64))

    def test_check_unmarked(self):
        d = bytearray(make_image())
        d[0xC0] ^= 1
        with self.assertRaises(MarkerError):
            check(bytes(d))

    def test_version_string(self):
        v = lambda sha, fl: version_string(check(patch(make_image(), sha, fl)))
        self.assertEqual(v(0x1A2B3C4D, 0), "v0.5.0-1a2b3c4")
        self.assertEqual(v(0x1A2B3C4D, FLAG_DIRTY), "v0.5.0-1a2b3c4-dirty")
        self.assertEqual(v(0, FLAG_NO_GIT), "v0.5.0")

    def test_git_info_not_a_repo(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(git_info(d), (0, FLAG_NO_GIT))

    def test_git_info_diff_failure_is_dirty(self):
        def fake(cmd, **kw):
            if cmd[1] == "rev-parse":
                return subprocess.CompletedProcess(cmd, 0, stdout="a" * 40 + "\n")
            return subprocess.CompletedProcess(cmd, 128)
        with mock.patch("build_marker.subprocess.run", fake):
            self.assertEqual(git_info("."), (0xAAAAAAAA, FLAG_DIRTY))

    @unittest.skipUnless(shutil.which("git"), "git not available")
    def test_git_info_temp_repo_dirty(self):
        with tempfile.TemporaryDirectory() as d:
            def git(*a):
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
                               cwd=d, check=True, capture_output=True)
            git("init")
            (Path(d) / "f.txt").write_text("one\n")
            git("add", "f.txt")
            git("commit", "-m", "init")
            self.assertEqual(git_info(d)[1], 0)
            (Path(d) / "f.txt").write_text("two\n")
            sha, flags = git_info(d)
            self.assertNotEqual(sha, 0)
            self.assertEqual(flags, FLAG_DIRTY)

    @unittest.skipUnless((Path(__file__).resolve().parent.parent / ".git").exists(),
                         "not a git checkout")
    def test_git_info_this_repo(self):
        root = Path(__file__).resolve().parent.parent
        sha, flags = git_info(str(root))
        self.assertNotEqual(sha, 0)
        self.assertFalse(flags & FLAG_NO_GIT)


class CombinedImageTests(unittest.TestCase):
    def setUp(self):
        self.bl = patch(make_image(size=1500, build_type=3), 0x11111111, 0)
        self.app = patch(make_image(size=3000, build_type=2), 0x22222222, 0)

    def test_check_accepts_listed_types(self):
        self.assertEqual(check(self.app, (2,)).build_type, 2)
        with self.assertRaisesRegex(MarkerError, "wrong build type 2"):
            check(self.app)

    def test_combine_pads_and_checks(self):
        img = combine(self.bl, self.app)
        self.assertEqual(
            img, self.bl + bytes([0xFF]) * (BL_SIZE - len(self.bl)) + self.app)
        bl, app = check_combined(img)
        self.assertEqual((bl.build_type, app.build_type), (3, 2))

    def test_combined_refuses_bad_half(self):
        img = bytearray(combine(self.bl, self.app))
        img[0x200] ^= 1
        with self.assertRaisesRegex(MarkerError, "bootloader"):
            check_combined(bytes(img))
        img = bytearray(combine(self.bl, self.app))
        img[BL_SIZE + 0x200] ^= 1
        with self.assertRaisesRegex(MarkerError, "app"):
            check_combined(bytes(img))

    def test_combined_refuses_non_ff_padding(self):
        img = bytearray(combine(self.bl, self.app))
        img[len(self.bl) + 4] = 0
        with self.assertRaisesRegex(MarkerError, "padding"):
            check_combined(bytes(img))

    def test_combine_refuses_oversize_bootloader(self):
        big = patch(make_image(size=BL_SIZE + 1, build_type=3), 1, 0)
        with self.assertRaises(MarkerError):
            combine(big, self.app)

    def test_kind(self):
        self.assertEqual(kind(patch(make_image(), 1, 0)), "rom")
        self.assertEqual(kind(make_image()[:100]), "rom")
        self.assertEqual(kind(self.app), "app")
        self.assertEqual(kind(combine(self.bl, self.app)), "combined")
        with self.assertRaises(MarkerError):
            kind(self.bl)


class LinkFlashCheckImage(unittest.TestCase):
    def test_marked_ok(self):
        self.assertEqual(
            check_image(patch(make_image(), 0x1A2B3C4D, 0)),
            ("rom", "UART build v0.5.0-1a2b3c4, protocol 1, checksum OK"))

    def test_marked_bad_crc(self):
        d = bytearray(patch(make_image(), 0x1A2B3C4D, 0))
        d[0x200] ^= 1
        with self.assertRaisesRegex(FlashError, "CRC"):
            check_image(bytes(d))

    def test_marked_unknown_build_type(self):
        with self.assertRaisesRegex(FlashError, "build type"):
            check_image(patch(make_image(build_type=4), 1, 0))

    def test_marked_app_kind(self):
        kind_, line = check_image(patch(make_image(build_type=2), 1, 0))
        self.assertEqual(kind_, "app")
        self.assertIn("checksum OK", line)

    def test_bootloader_alone_refused(self):
        with self.assertRaisesRegex(FlashError, "app"):
            check_image(patch(make_image(build_type=3), 1, 0))

    def test_unmarked_warns(self):
        d = bytearray(make_image())
        d[0xC0:0xC4] = b"\0" * 4
        self.assertTrue(check_image(bytes(d))[1].startswith("warning:"))

    def test_short_valid_image_warns(self):
        d = struct.pack("<II", 0x20001800, 0x08000101) + b"\0" * 100
        self.assertTrue(check_image(d)[1].startswith("warning:"))

    def test_bad_sp_still_refused(self):
        d = bytearray(patch(make_image(), 1, 0))
        d[0:4] = (0x10000000).to_bytes(4, "little")
        with self.assertRaisesRegex(FlashError, "stack pointer"):
            check_image(bytes(d))


if __name__ == "__main__":
    unittest.main()
