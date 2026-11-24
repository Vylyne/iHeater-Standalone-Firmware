# Link bootloader (UART build) — design

Status: approved (2026-11-24).

## Why

Updating the UART build over the link goes through the STM32 ROM bootloader
(AN3155, see `2026-11-22-bootloader-entry-design.md`). On the bench the ROM
refuses or loses about 0.4–4 % of host-to-ROM transfers, in bursts.
`tools/link_flash.py` gets through with retries, but the iHeater Remote cannot
sync with the ROM at all. The app talks to the Remote over the same two wires
with no errors (the diag counters show no UART errors or timeouts), so the
fault is the ROM's side: autobaud on the 8 MHz HSI and its own pin set-up are
the suspects.

A small bootloader of our own in pages 0–1 takes the ROM out of the update
path. It speaks the same Modbus RTU at 115200 8N1 that the app speaks, so the
Remote flashes over the link it already uses every second. The Remote's
master builds only 8-byte FC03, FC04 and FC06 requests today, so it gains an
FC10 frame builder for the chunk writes; the rest of its Modbus code carries
over.

## Goals

- The Remote (and `tools/link_flash.py`) updates the UART build over the link
  with Modbus only: no parity switch, no sync byte, no autobaud.
- Every lost or damaged frame can be resent without harm.
- Pages 30–31 (NVS calibration, latched fault) are protected on the chip: the
  bootloader refuses to erase or write them whatever a flasher sends.
- A board with no valid app (an interrupted flash) stays in the bootloader,
  heater and fan held low, and answers Modbus so the Remote can offer a
  reflash. Today such a board sits in the ROM with the heater pin floating.
- Entering the bootloader no longer destroys the app. If no flash starts, the
  board goes back to the app.

## Non-goals

- Replacing the bootloader over the link. It is installed once, and replaced
  only with the ROM's USB DFU (BOOT button, a PC on the USB-C port) or an
  ST-Link (owner's choice).
- Any change to the analog, pulse or iDryer builds. They keep linking at
  0x08000000 with no bootloader.
- The Remote's new flash job. That belongs in the Remote repo; this doc sets
  the contract it builds against.
- Signed images, rollback, A/B slots.

## Anti-goals

- A bootloader that can turn the heater on. It never drives PA1 or PA2 high.
- A flash or entry that clears a latched fault, or touches pages 30–31.
- A bootloader that can be bricked over the link.
- A flasher that has to tell lost replies from refused ones to stay safe.

## Constraints

- STM32F042F6: 32 KB flash in 1 KB pages, 6 KB RAM, Cortex-M0 (no VTOR).
- The bootloader must fit pages 0–1 (2048 B). A size spike (register-level,
  polled, `-Os`) came to 1,272 B code and 264 B RAM.
- The app gets pages 2–29: 0x08000800–0x080077FF, 28,672 B. The UART app is
  21,468 B today (after the float-only `ln`, commit 829c479).
- IWDG about 3.2 s: every loop that waits refreshes it.
- The entry gate in the app (0x0102 = `0xB007`: target 0, readings valid,
  heater ≤ 50 °C, allowed with a fault latched) is unchanged.
- AGENTS.md: logic that can be HAL-free lives under `Lib/` with native tests.

## Approaches

1. **A Modbus bootloader (chosen).** Slave 1 at 115200 8N1, the app's framing
   and timing. Status by FC04, commands by FC06, 128-byte chunks by FC10, each
   frame covered by its own CRC-16. Chunk writes are idempotent, and the boot
   command checks the image's CRC-32 first. The Remote keeps one protocol.
2. A bootloader that imitates AN3155 at 8N1. Rejected: the Remote's ROM flash
   job would mostly carry over, but it keeps the protocol's XOR checksum and
   the realign dance a lost byte forces, and keeps a second protocol beside
   Modbus for no gain.
3. The app rewrites itself, or stages a new image. Rejected: no spare flash
   for a second copy, and 6 KB of RAM can't hold an image.

## Memory map

| Range | Size | Holds |
|---|---|---|
| 0x08000000–0x080007FF | 2 KB (pages 0–1) | bootloader: four vectors at 0x08000000, its own build record at 0x080000C0 |
| 0x08000800–0x080077FF | 28 KB (pages 2–29) | app: vector table at 0x08000800, build record at 0x080008C0 |
| 0x08007800–0x08007FFF | 2 KB (pages 30–31) | NVS, latched fault (unchanged, never touched) |
| 0x20000000–0x200000BF | 192 B | app's vector table copy (see "App changes") |
| 0x200000C0–0x200000FF | 64 B | handoff block: the entry flag and the app's existing `.noinit` words |
| rest of RAM | | each image's own `.data`, `.bss` and stack |

The bootloader never writes 0x20000000–0x200000FF except to clear the entry
flag, so the app's `.noinit` clear counter and last fault survive a pass
through the bootloader. Both linker scripts reserve these ranges and assert
them.

## Bootloader

### Its own build record

The bootloader carries a build record at offset 0xC0 in the same layout as
the app's (`2026-11-22-build-marker-design.md`), with `build_type` 3 ("link
bootloader"), `fw_version` and `fw_patch` set to the bootloader's version,
`protocol_version` set to the bootloader protocol (1), and `image_length` and
`image_crc32` covering the bootloader's own bytes (up to 2048). The same
post-build patch fills it. It costs 32 bytes and lets a flasher check the
bootloader half of the combined image, and lets the app report the installed
bootloader's version (input 0x16). Layout: four vectors at 0x00, code
may fill the gap up to 0xC0, the record at 0xC0–0xDF, more code after. The
bootloader linker script asserts the record's place and size, as the app's
does.

### Reset path

1. Drive PA1 (heater) and PA2 (fan) low as push-pull outputs. Nothing else
   first.
2. Read the entry flag (a magic word and its complement in the handoff
   block). If valid, clear it and **stay** (reason: asked).
3. Otherwise, if the app is valid, **jump** to it at once: still on the 8 MHz
   HSI, IWDG not started, no other peripheral touched except the CRC unit if
   used (its clock off again before the jump).
4. Otherwise **stay** (reason: no valid app).

The app is valid when all of these hold:

- the word at 0x08000800 (initial SP) is inside RAM;
- the reset vector at 0x08000804 is odd (Thumb) and inside the app range;
- the build record at 0x080008C0 has the magic, record version 1, and
  `build_type` 2 (below);
- `image_length` fits the app range, and the CRC-32 over the image, with the
  CRC field as 0, equals `image_crc32`.

At 8 MHz a bitwise CRC over about 21 KB takes roughly 130 ms per power-up;
the F042's CRC unit (same polynomial as zlib, with bit reversal set) takes
under 10 ms. Builder's call, measured against the 2 KB budget.

### Staying

- Start the IWDG (same timeout as the app) and refresh it in every loop.
- Switch to HSI48 and set up USART1 exactly as `Core/Src/link_uart.c` does:
  BRR 417, 8N1, ONEBIT, receiver timeout 202 bits, PA9 TX push-pull with no
  pull, PA10 RX with pull-up, AF1. Polled, no interrupts.
- A frame ends on the receiver timeout. Frames with a framing, noise or
  overrun error, a bad CRC, or another slave address are dropped silently, as
  in the app.
- LEDs: a pattern no fault uses, so the user can see the board is in the
  bootloader (my call; the builder picks one that fits the budget, for
  example LED2 alone blinking at 1 Hz).
- **Timeout back to the app (my call):** if the bootloader stayed because it
  was asked, the app is still valid and no erase has been accepted within
  30 s, it resets and boots the app. Once an erase is accepted, or if it
  stayed because there was no valid app, it waits for ever, heater off.
- To start the app (boot command or the 30 s timeout), it resets
  (`NVIC_SystemReset`). The reset path then checks the app again and jumps
  with every peripheral in its reset state. There is no jump from the
  stay loop.

### Registers (bootloader protocol 1)

**Input registers (FC04)**, any range inside 0x0000–0x001F. Unused addresses
read 0, so the Remote's normal app poll gets an answer and can see where it
is.

| Addr | Name | Meaning |
|---|---|---|
| 0x00 | `proto_version` | `0x8001`: bit 15 set = bootloader, low bits = bootloader protocol 1. The app's register 0x00 reads 1, so one read tells the Remote which side answers. |
| 0x01 | `bl_version` | bootloader version, major << 8 \| minor |
| 0x02 | `bl_state` | 1 waiting, app valid (timeout running); 2 waiting, no valid app; 3 erased; 4 writing |
| 0x03 | `why` | 1 asked (entry flag); 2 no valid app |
| 0x04 | `app_check` | why the app is not valid: 0 valid, 1 bad SP or reset vector, 2 no record or wrong build type, 3 bad length, 4 CRC mismatch |
| 0x05 | `last_error` | 0 none; 1 erase failed; 2 chunk out of range or misaligned; 3 chunk target not blank and not equal; 4 program or verify failed; 5 boot refused (`app_check` says why) |
| 0x06 | `timeout_s` | seconds left before the timeout back to the app, 0 when none runs |
| 0x07 | `chunks_written` | accepted 128-byte chunk writes (FC10) since the last erase, resends included |

**Command register 0x0300 (FC06)**

| Value | Action |
|---|---|
| 1 | Erase pages 2–29, then reply. Fails (exception 0x04, `last_error` 1) if a page won't erase. Takes up to about 1.2 s (28 pages at up to 40 ms): flashers wait 2 s for this reply. |
| 2 | Check the app. If valid, reply, then reset into it. If not, exception 0x04 with `last_error` 5. |
| other | exception 0x03 |

**Chunk write 0x0310 (FC10, exactly 65 registers)**: register 0 is the chunk
index *n* (byte offset 128·*n* from 0x08000800), registers 1–64 the 128 bytes
in file order, two per register, the first byte as the register's high byte
(Modbus is big-endian). So the frame's data bytes are exactly the file's
bytes, and register *i* is `byte[2i-2] << 8 | byte[2i-1]`. The chunk is accepted
if every half-word already equals the data, or is blank and programs and
verifies to it. *n* must satisfy 128·(*n*+1) ≤ 28,672 (*n* ≤ 223).
Otherwise exception 0x04 and `last_error` 2, 3 or 4. A last chunk shorter
than 128 bytes is padded with 0xFF by the flasher.

Any other function code: exception 0x01. Any other address or count:
exception 0x02.

Because a resent chunk that already landed is accepted, a flasher that gets no
reply, or a damaged one, simply sends the same frame again. Order does not
matter. An incomplete image fails the CRC check, so there is no need to write
the first bytes last.

## App changes (UART build only)

- Links at 0x08000800, length 28 KB, with the build record at app offset
  0xC0. The linker script asserts both, and that the image ends at or below
  0x08007800.
- Startup, before anything can take an interrupt: copy the 48-word vector
  table from 0x08000800 to 0x20000000, then set `SYSCFG_CFGR1.MEM_MODE` to
  SRAM (0b11). Cortex-M0 has no VTOR; without this, interrupts would use the
  bootloader's table.
- `build_type` in the record becomes 2: "UART build for the link
  bootloader". A flasher that only knows type 1 (the ROM path, the Remote's
  current job) refuses it, which is what we want: written at 0x08000000 it
  would not run.
- 0x0102 = `0xB007`: same gate, same order (heater off, fan off, reply, set
  the entry flag, `NVIC_SystemReset`). The flag moves to the handoff block.
  No erase, no jump to the ROM.
- `LinkApp_EarlyBoot` and the `.RamFunc` erase-and-jump go away, with the
  ROM-return reset logic in `Lib/LinkCore/boot_entry.*` and its tests (no
  build uses them any more).
- New input register 0x16 `bootloader_version`: the app reads the
  bootloader's record at 0x080000C0 and reports `fw_version` from it
  (major << 8 | minor) if the record's magic and `build_type` 3 are there,
  else 0. `PROTO_VERSION` stays 1: the register is additive, and raising the
  protocol version would make the Remote's current code refuse the new app.
- This register is also the flasher's guard: today's firmware answers a read
  of 0x16 with exception 0x02, and on that firmware `0xB007` wipes the app
  and leaves the board in the ROM, so a link-bootloader flasher must not send
  it there (flasher contract, step 2).

## Build

- New PlatformIO env `iheater_rev1_1_linkboot` (bootloader only): its own
  sources (`Bootloader/`), linker script and startup, register-level, no
  HAL, built at `-Os` whatever the build type. The linker script asserts it
  fits 2048 B.
- `iheater_rev1_1_uart` builds the app as now, plus a combined image for the
  first install: the bootloader padded to 2 KB, then the app, as one `.bin`
  at 0x08000000 (for example `Firmware/iheater_rev1_1_uart_full_<ver>.bin`).
  The app-only `.bin` is what flashers send over the link.
- HAL-free bootloader logic (the frame handler, register map, command and
  chunk rules, the app check) lives under `Lib/LinkBoot/` with native tests,
  on a flash interface the tests fake. The bootloader env compiles it in.
- Gates: `pio run` covers six envs.

## Install and migration

- Only bench boards run the UART build; it has not been released.
- First install over the link (owner's choice): `tools/link_flash.py` keeps
  its ROM path and learns the combined image. It recognizes the combined
  image by its records, not a flag: a record at 0xC0 with `build_type` 3 and
  a record at 0x8C0 with `build_type` 2, both lengths and CRCs right, the
  bootloader's length at most 2048 and the app's starting at 0x800. It checks
  both halves before sending anything, enters the ROM with `0xB007` on
  today's firmware (or finds the ROM already there), and flashes the whole
  image at 0x08000000 with the existing rules (pages 0 to N−1 only, first
  256 bytes last, verify, Go). Pages 30–31 are kept.
- `link_flash.py` refuses the combined image when the board already runs the
  new firmware (input 0x16 reads non-zero, or input 0x00 reads `0x8001`):
  `0xB007` there lands in our bootloader, which refuses pages 0–1, and
  replacing the bootloader over the link is a non-goal.
- `build_type` 1 images (older UART releases) still go over the ROM path as
  today. `build_type` 2 app-only images go over the link-bootloader path
  only. `build_type` 3 alone (a bootloader without an app) is refused: it is
  for DFU or ST-Link.
- An ST-Link can write the combined image too.
- Bootloader replacement later: ROM USB DFU (BOOT button, a PC on the USB-C
  port; the Remote unplugged) writing pages 0–1 only, or an ST-Link.

## Flasher contract (Remote and `tools/link_flash.py`)

1. Check the image: build record present, `build_type` 2, length and CRC
   right. Refuse anything else before sending a frame.
2. Read input 0x00. If it reads 1 (app): read input 0x16. If that read is
   refused or returns 0, the board has no link bootloader: stop, and never
   send `0xB007` (on that firmware it wipes the app). Otherwise read the air
   target, write 0 if it isn't, wait for the heater to read 50 °C or less,
   then write `0xB007` to 0x0102 and wait for the reply. Poll input 0x00 (every 100 ms, up to 3 s)
   until it reads `0x8001`. If 0x00 already reads `0x8001`, skip the entry.
3. Write 1 to 0x0300 (erase) and wait up to 2 s for the reply.
4. Send every chunk with FC10 to 0x0310. On a timeout, a bad reply or a
   dropped frame, send the same frame again, up to 5 tries. An exception 0x04
   with `last_error` 3 means the board holds other data: start again from
   step 3.
5. Write 2 to 0x0300 (boot). On exception 0x04, read `app_check`, and start
   again from step 3 at most once.
6. Poll input 0x00 until it reads 1 again (the app), up to 5 s.
7. Never mass erase, never address pages 30–31 (the bootloader refuses
   anyway), and never send the ROM's commands.

A board found in the bootloader at power-up (input 0x00 reads `0x8001` with
`why` 2) needs a flash: the Remote offers one from its firmware page.

## Consequences the owner should accept

- The update path no longer uses the ROM at all. The ROM remains for USB DFU
  and as a last resort with the BOOT button.
- The UART build's app `.bin` no longer runs on its own at 0x08000000; a
  board needs the bootloader first (the combined image does both).
- Every power-up spends the app CRC check before the app starts (under
  10 ms with the CRC unit, about 130 ms bitwise).
- The trust boundary moves onto the chip: AGENTS.md's "any flasher must never
  erase pages 30–31" rule now describes the bootloader, and still binds
  ST-Link and DFU use.

## Tests

Native (`Lib/LinkBoot/`, fake flash):

- Reset decision: flag valid → stay; flag invalid and app valid → jump; app
  invalid for each `app_check` reason → stay.
- App check: a good image; each field wrong; the CRC with the field zeroed.
- Frames: bad CRC, other slave, short frame dropped; wrong function 0x01;
  wrong address or count 0x02.
- Chunks: blank → written; equal → accepted, nothing programmed; different →
  exception, `last_error` 3; index 223 accepted, 224 refused; nothing ever
  addressed at or above 0x08007800.
- Erase: pages 2–29 only, in order; a failing page stops with `last_error` 1.
- Timeout: runs only when asked with a valid app, stops after an erase.

Tools: `tools/test_link_flash.py` gets a fake link bootloader beside the fake
ROM: lost replies, bad CRCs, a resent chunk that already landed, a refused
boot, and no `0xB007` sent when input 0x16 is refused. The combined image:
both records checked, a damaged half refused, refused on a board that
already reports a bootloader, and flashed over the fake ROM with nothing at
or above 0x08007800. `tools/build_marker.py` learns `build_type` 2 and 3.

## Bench checks (owner)

1. Install the combined image; the app runs, and input 0x16 shows the
   bootloader version.
2. Interrupts work in the app (link, timers, ADC): the vector copy is right.
3. `0xB007` → bootloader answers `0x8001` within 3 s; LEDs show the pattern;
   with no erase, the app is back after 30 s.
4. Full flash with `link_flash.py`, then from the Remote.
5. Unplug mid-flash, power up: the bootloader answers with `why` 2, the
   heater pin stays low, and a reflash recovers it.
6. A latched fault and the NVS calibration survive a flash.
7. Power-up time to the first app reply, with the CRC check.
8. DFU: with the BOOT button, `dfu-util` rewrites pages 0–1 and leaves the
   app and pages 30–31 alone.

## Docs

- uart-link design: 0x0102 row, new 0x16 row, a pointer to this doc.
- `2026-11-22-bootloader-entry-design.md`: status "superseded for the update
  path by 2026-11-24-link-bootloader-design.md".
- AGENTS.md: six envs, the memory map, the new trust-boundary wording, the
  bootloader's 2 KB limit.
- en/ru READMEs: the update section rewritten, first-install steps, DFU for
  the bootloader.
- `CHANGELOG.md` Unreleased.

## Left to the builder

- Bitwise CRC or the CRC unit, by size and power-up time.
- The LED pattern.
- File layout under `Bootloader/` and `Lib/LinkBoot/`, and how the combined
  image is produced in the post-build step.

## Deviations from this design

- **`boot_entry`.** The design removes `Lib/LinkCore/boot_entry.*` with the
  ROM-return logic. The rule it held (reset again if `SYSCFG` `MEM_MODE` is not
  0 or the reset has no reset flags, so a return from the ROM or a stale
  remap never runs the app) was kept, not dropped: it moved into
  `lb_boot_decide` in `Lib/LinkBoot/`, so the bootloader applies it before the
  jump. The app-side `boot_entry` module and `test/test_boot_entry/` were
  deleted, along with `LinkApp_EarlyBoot` and the `.RamFunc` erase routine.
