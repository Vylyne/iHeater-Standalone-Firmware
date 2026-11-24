# AGENTS.md

Ground rules for anyone (human or agent) changing this repo. Read before editing.

## What this is

Standalone firmware for the iHeater chamber heater: STM32F042F6 (32 KB flash, 6 KB RAM, HSI48), STM32Cube HAL, PlatformIO. It is a fork of `pavluchenkor/iHeater-Standalone-Firmware`, so keep changes easy to send upstream.

## Builds

`platformio.ini` lists six environments; all of them must build:

| Env | What it is |
|---|---|
| `iheater_rev1_0`, `iheater_rev1_1` | Analog trigger builds |
| `idryer_rev1_1` | iDryer profile (currently the same binary as iheater, because `config.h` overrides `DEVICE_PROFILE`) |
| `iheater_rev1_1_pulse` | Setpoint by pulse train on TH2 (iHeater-link) |
| `iheater_rev1_1_uart` | Modbus RTU link to iHeater Remote over USB-C D+/D−; the app, linked at 0x08000800 behind the link bootloader. Also writes the combined first-install image `Firmware/iheater_rev1_1_uart_full_v<ver>.bin` (bootloader, padding to 2048 B, app) |
| `iheater_rev1_1_linkboot` | The link bootloader (pages 0-1), register-level, no HAL; listed first in `default_envs` so it builds first |

Builds really compile at `-Og`: PlatformIO's debug build type drops `-O0`.

## Gates (run before every commit)

```sh
pio run                 # all 6 envs must succeed
pio test -e native      # host unit tests (Unity); all must pass
python -m unittest discover -s tools  # tools tests (stdlib)
```

`pio test -e native` needs a host gcc on PATH (on Windows, MinGW from scoop: `export PATH="$HOME/scoop/apps/mingw/current/bin:$PATH"`).

## Hard constraints

- **Flash:** the UART app must stay at or under 28672 B (`board_upload.maximum_size`; pages 2-29, 0x08000800-0x080077FF) and the link bootloader at or under 2048 B (pages 0-1; its linker script asserts it). The last two pages are reserved: NVS (trigger calibration) at 0x08007800 and the stored fault code at 0x08007C00. The linker scripts are `ld/STM32F042F6_iheater_link.ld` (app) and `ld/STM32F042F6_linkboot.ld` (bootloader). The other builds still link at 0x08000000.
- **Watchdog:** IWDG is about 3.2 s. Every loop, including fault loops and anything that waits, must refresh it.
- **Heater safety:**
  - No new code path may turn the heater on while a fault is latched.
  - Faults fail closed.
  - Which faults the link may clear is set only by `FAULT_TABLE` in `Core/Inc/config.h`; codes above 0x0F are never remotely clearable.
- **Bootloader entry trust boundary:** UART bootloader entry (`0xB007`) sets a RAM flag and resets into the link bootloader; it erases nothing and is allowed with a fault latched. The link bootloader refuses to erase or write pages 30-31 (0x08007800 and up) and has no mass erase, so a link update cannot touch the latched fault (0x08007C00) or the calibration (0x08007800). The rule still binds anyone who bypasses it: an ST-Link, DFU or the ROM path (`link_flash.py` with a build type 1 or combined image) must never mass erase and never erase or write pages 30-31. Over the ROM, flashers must Go to 0x08000000 (the bootloader), never straight to 0x08000800. The bootloader is replaced only by DFU or ST-Link, never over the link. See `docs/design/2026-11-24-link-bootloader-design.md` (and `docs/design/2026-11-22-bootloader-entry-design.md` for the older ROM path).
- **Build record:** the UART build carries a 32-byte record at 0xC0 (the linker script asserts its place and size). `convert_to_bin.py` fills `image_length`, `git_sha`, `flags` and `image_crc32` after linking and patches the `.elf` so `.elf` and `.bin` match. Flashers check it (`tools/build_marker.py`).
- **Existing builds:** changes for one input mode go under `#if INPUT_MODE == ...`. The other builds must behave as before.
- **Logic:** protocol and policy logic lives in HAL-free code under `Lib/` and gets native tests. HAL glue stays thin (`Core/Src/link_uart.c`, `Core/Src/link_app.c`).

## Hardware checks

The native tests cannot cover the chip. Bench-check changes to:

- link timing
- flash
- reset
- LEDs

Use these:

- `tools/link_probe.py` (pymodbus 3.8+ and pyserial)
- `Testing protocol.md` (fault scenarios, in Russian)

## Docs

- User docs live in `docs/<lang>/README.md`.
  - `en` and `ru` are full and must stay in step.
  - The other languages are `i18n-placeholder` stubs. Leave them alone unless you are translating the whole page.
- Design specs and plans go in `docs/design/YYYY-MM-DD-<topic>-{design,plan}.md`.
- Add user-visible changes to `CHANGELOG.md` under **Unreleased**, in its existing style.
- Write new English text in Canadian spelling.

## Git

- Conventional-style subjects: `feat(link): …`, `fix: …`, `docs: …`, `refactor: …`, `build: …`.
- Work on a feature branch, never directly on `main`. Do not push without the owner's say-so.
- **Line endings:** LF everywhere, enforced by `.gitattributes` (`* text=auto eol=lf`; images and binaries are marked `binary`). Write new files with LF. If `git diff --stat` shows a whole file changed for a small edit, the line endings are wrong.
- Never commit build outputs (`Firmware/`, `.pio/`, `*.bin`, `*.elf`, `*.hex`).
