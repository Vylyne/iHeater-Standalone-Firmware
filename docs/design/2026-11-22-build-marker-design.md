# Build marker and image CRC (UART build) — design

Status: approved.

## Why

The iHeater Remote is going to flash the iHeater over the link (see
`iHeater-Remote/docs/design/2026-11-22-iheater-link-flash-design.md`). Entering the
ROM bootloader erases the application. So before it sends `0xB007`, a flasher must
know that the `.bin` is a UART build and that it isn't damaged or truncated. Today
the only evidence is the vector table. This change puts a small record in the image
that says what it is and carries a CRC-32 of the whole image.

## Goals

- Every `iheater_rev1_1_uart` image carries a 32-byte record at offset 0xC0, right
  after the vector table, in the layout the Remote design defines, plus the commit
  SHA.
- The record's CRC covers the whole `.bin`, and the record is identical in the
  `.bin` and the `.elf`, so a board flashed over ST-Link holds the same bytes as one
  flashed over the link.
- `tools/link_flash.py` checks the record the way the Remote will.

## Non-goals

- Records in the analog, pulse or iDryer builds. They keep the stock linker script
  and stay byte-for-byte the same.
- The firmware checking its own CRC while running. Patching the `.elf` makes that
  possible later. It needs its own fault-policy decision.
- Exposing the SHA or CRC over Modbus. That would be a link protocol change.
- Signing, rollback, or a change to the `.bin` file names.

## Anti-goals

- A UART build that links without a valid record. A missing or misplaced record
  fails the build, so it never ships quietly.
- A different image in the `.bin` and the `.elf`.

## Approaches

1. **A C constant plus a post-build patch (chosen).** A `const` struct in a
   `.build_info` section takes the magic, versions and build type from `version.h`
   and `PROTO_VERSION`. A post-build step fills in the length, SHA, flags and CRC.
2. A record written with `LONG()` in the linker script. Rejected: the linker can't
   read C macros, so the versions would be copied by hand.
3. The post-build step writes the whole record into an empty 32-byte gap. Rejected:
   it would dig the versions out of C source with regexes. That's brittle for the
   protocol version, and the firmware would have no symbol for a later runtime
   check.

## Record (record_version 1)

32 bytes at image offset 0xC0 (address 0x080000C0), little-endian:

| Offset | Size | Field | Value | Set by |
|---|---|---|---|---|
| 0x00 | 4 | `magic` | `0x57464869` (bytes `i H F W`) | C |
| 0x04 | 2 | `record_version` | 1 | C |
| 0x06 | 2 | `record_size` | 32 | C |
| 0x08 | 2 | `build_type` | 1 = UART build | C |
| 0x0A | 2 | `protocol_version` | `PROTO_VERSION`, as input register 0x00 | C |
| 0x0C | 2 | `fw_version` | `VERSION_MAJOR << 8 \| VERSION_MINOR`, as input register 0x01 | C |
| 0x0E | 2 | `fw_patch` | `VERSION_PATCH`, as input register 0x02 | C |
| 0x10 | 4 | `image_length` | the whole `.bin`, in bytes | post-build |
| 0x14 | 4 | `image_crc32` | CRC-32 (IEEE, as `zlib.crc32`) of bytes 0..`image_length`−1, computed with this field as 0 | post-build |
| 0x18 | 4 | `git_sha` | the first 8 hex digits of `HEAD`, as a number (`1a2b3c4d…` → `0x1A2B3C4D`) | post-build |
| 0x1C | 2 | `flags` | bit 0: tracked files differed from `HEAD`; bit 1: no git info (`git_sha` is 0) | post-build |
| 0x1E | 2 | reserved | 0 | C |

Offsets 0x00–0x17 are exactly the Remote design's. 0x18–0x1F were reserved there,
so this stays record version 1. A reader that ignores them still works. The CRC is
computed last, so it covers the SHA and flags.

The version shows as `v<major>.<minor>.<patch>-<7 hex digits of git_sha>`, with
`-dirty` added when bit 0 is set: for example, `v0.5.0-1a2b3c4`. With bit 1 set, it's
just `v0.5.0`.

## Firmware side

- `Core/Inc/build_info.h`: the struct type, with `_Static_assert`s on its size (32)
  and on each field's offset. Every field is naturally aligned, so no packing.
- `Core/Src/build_info.c`, inside `#if INPUT_MODE == INPUT_MODE_UART`: one `const`
  instance, `__attribute__((used, section(".build_info")))`. The post-build fields
  start as 0.
- `PROTO_VERSION` moves from `Lib/LinkCore/link_regs.c` to `link_regs.h`, so the
  record and input register 0x00 share one definition.
- `ld/STM32F042F6_iheater_link.ld`: a `.build_info` output section right after
  `.isr_vector`, with `KEEP(*(.build_info))`, and an `ASSERT` that it starts at
  `ORIGIN(FLASH) + 0xC0` and is 32 bytes. The other envs use the stock script and
  don't compile the record.

## Post-build (UART env only)

- After linking, and before any `.bin` is made from the `.elf`:
  1. Make a temporary `.bin` from the `.elf`.
  2. Check the magic, `record_version` and `record_size` at 0xC0. If they're wrong,
     fail the build.
  3. Fill in `image_length`, `git_sha` and `flags`, then compute and fill in
     `image_crc32`.
  4. Write the 32 patched bytes into the `.elf`'s `.build_info` section in place.
- Every `.bin` is then made from the patched `.elf`: PlatformIO's
  `.pio/build/<env>/firmware.bin` and `convert_to_bin.py`'s `Firmware/<env>_v….bin`.
  `pio upload` over ST-Link flashes the `.elf`, so it gets the same bytes.
- Git info comes from `git rev-parse HEAD` and `git diff --quiet HEAD`. If git is
  missing or fails, set bit 1 and continue: the build doesn't need git.
- The record logic (parse, CRC, patch) lives in `tools/build_marker.py`, which has no
  PlatformIO imports. `convert_to_bin.py` and `link_flash.py` both use it.

## `link_flash.py`

`check_image` keeps today's checks. Then, if the image is at least 0xE0 B and the
magic is at 0xC0:

- `record_version` 1, `record_size` 32 and `build_type` 1;
- `image_length` equals the file size;
- the CRC matches.

Any failure refuses the image before the port is opened. On success it prints
`UART build v0.5.0-1a2b3c4, protocol 1, checksum OK`. With no magic, it warns that
the image has no checksum or version, and continues as today.

## Testing

- `tools/test_build_marker.py` (stdlib `unittest`):
  - a patch then a parse round-trips;
  - the CRC matches `zlib.crc32` with the field zeroed;
  - each refusal reason: bad magic, version, size, build type, length or CRC;
  - truncated and short files.
- A build check: after patching, the step re-parses its own output and checks the
  CRC.
- `pio run` (all five envs) and `pio test -e native` as usual. The other four
  `.bin`s are byte-identical to before.
- Bench:
  - Flash over ST-Link, read 32 bytes at 0x080000C0, and compare them with the
    `.bin`.
  - Flash with `link_flash.py`, and check that it prints the version line.
  - Hand it a corrupted copy, and check that it refuses before sending `0xB007`.

## Left to the builder

- How the `.elf` is patched in place: the section's file offset from the ELF
  headers, or `objcopy --update-section`.
- How the post-build hook is ordered against PlatformIO's own `ElfToBin`.

## Docs

- `CHANGELOG.md`, under Unreleased: the record, and `link_flash.py` checking it.
- `docs/en/README.md` and `docs/ru/README.md`: a line on the checksum check, where
  `link_flash.py` is described.
- `AGENTS.md`: the record's place at 0xC0 under hard constraints, and the new
  `python -m unittest discover tools` in the gates.
- The Remote design's record table needs `git_sha` and `flags` at 0x18–0x1F. That
  file is in the Remote repo, so this repo doesn't change it.
