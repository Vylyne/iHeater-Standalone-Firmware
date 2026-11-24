# Link bootloader — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A 2 KB Modbus bootloader in pages 0–1 that flashes the UART build's app (pages 2–29) over the link, replacing the ROM bootloader in the update path.

**Architecture:** Protocol and policy logic in a HAL-free library `Lib/LinkBoot/` with native tests (fake flash). A thin register-level bootloader in `Bootloader/` (own PlatformIO env, no framework, `-Os`). The UART app relinks at 0x08000800, copies its vectors to RAM and hands the entry flag to the bootloader through a fixed RAM block. Flashers: a stdlib Modbus RTU master and a link-bootloader flash path in `tools/`, plus the existing ROM path learning the combined (bootloader + app) image for the first install.

**Tech Stack:** C11, CMSIS registers (STM32F042), PlatformIO (ststm32, stm32cube for the app), Unity native tests, Python 3 stdlib + pyserial (tools), `unittest`.

**Spec:** `docs/design/2026-11-24-link-bootloader-design.md` (approved). Read it first; this plan does not repeat it.

## Global Constraints

- Bootloader ≤ 2048 B, linker-asserted. App range 0x08000800–0x080077FF (28,672 B). Nothing, in any image or tool, writes or erases 0x08007800 and up.
- No new code path drives PA1 (heater) or PA2 (fan) high. The bootloader drives both low before anything else.
- IWDG: the bootloader's stay loop starts it with the app's values (`IWDG->PR = 3`, `IWDG->RLR = 2000`) and refreshes it in every loop, including the flash busy-waits.
- Modbus at 115200 8N1, slave 1, BRR 417 on HSI48, ONEBIT, RTO 202 bits, PA9 TX push-pull no pull, PA10 RX pull-up, AF1 (as `Core/Src/link_uart.c`).
- Bootloader registers, values and exception codes exactly as the spec's tables; `proto_version` 0x8001; app input 0x00 stays 1 (`PROTO_VERSION` unchanged).
- Build types: 1 UART (ROM path, old), 2 UART for the link bootloader, 3 link bootloader.
- Entry flag: words at 0x200000C0 (flag) and 0x200000C4 (complement), magic `0xB007B007`; set only by the app's 0x0102 flow; valid only with a software reset.
- Analog, pulse and iDryer builds stay byte-for-byte as today (check their `.bin` sizes against `main` in the final gate).
- Gates: `pio run` (now 6 envs), `pio test -e native`, `python -m unittest discover -s tools`. LF line endings, Canadian spelling, conventional commit subjects, no build outputs committed, no push.

## Review Focus

1. **Return from the ROM's Go after the first install.** The ROM jumps to the bootloader with system memory possibly still mapped and peripherals left in ROM state. Expected: the bootloader resets once (MEM_MODE not main flash, or no reset flags), then boots cleanly. Test in Task 2 (`test_decide_resets_after_rom_go`).
2. **A board on today's firmware handed an app-only (type 2) image.** Expected: the flasher reads input 0x16, gets exception 0x02 and stops without sending `0xB007`. Test in Task 7 (`test_refuses_board_without_linkboot`).
3. **The last chunk of an image that isn't a multiple of 128.** Expected: padded with 0xFF, accepted, and the CRC still matches (the CRC covers `image_length` only). Test in Task 3 (`test_short_last_chunk_padded`) and Task 7 (`test_odd_length_image`).
4. **A chunk resent after its reply was lost.** Expected: accepted with nothing programmed again. Test in Task 3 (`test_chunk_resend_is_idempotent`) and Task 7 (`test_lost_reply_resends_same_frame`).
5. **The fault-clear counter and last fault across a pass through the bootloader** (software reset after a clear, then a direct jump). Expected: unchanged, because the bootloader never writes 0x200000C8–0x200000FF. Checked in Task 4 Step 2 (the bootloader `.elf` writes no RAM below 0x20000100 except 0x200000C0 and 0x200000C4) and by bench check 6.

## Deviation from the spec (recorded in Task 9)

The spec drops `Lib/LinkCore/boot_entry.*`. Its reset-on-return rule (MEM_MODE not main flash, or no reset flags → reset once) is still needed, now in the bootloader, because the first install ends with the ROM's Go into the bootloader. It moves into `Lib/LinkBoot/` (Task 2); the ROM-entry decision is deleted.

---

### Task 1: Build record types and combined images (tools)

**Files:**
- Create: `Lib/LinkBoot/build_record.h`
- Modify: `Core/Inc/build_info.h` (include `build_record.h`; keep `g_build_info` extern), `tools/build_marker.py`, `tools/link_flash.py` (`check_image` call site only)
- Test: `tools/test_build_marker.py`

**Interfaces:**
- Produces (C, `build_record.h`, HAL-free): the `BuildInfo` struct and its `_Static_assert`s moved from `build_info.h`; `BUILD_INFO_MAGIC`, `BUILD_INFO_VERSION`; `BUILD_TYPE_UART 1u`, `BUILD_TYPE_UART_LINKBOOT 2u`, `BUILD_TYPE_LINKBOOT 3u`; `#define BUILD_RECORD_OFFSET 0xC0u`.
- Produces (Python, `build_marker`): `BUILD_UART = 1`, `BUILD_UART_LINKBOOT = 2`, `BUILD_LINKBOOT = 3`, `BL_SIZE = 2048`; `check(data, build_types=(BUILD_UART,)) -> Record` (default keeps today's behaviour); `check_combined(data) -> tuple[Record, Record]` (bootloader, app); `combine(bl: bytes, app: bytes) -> bytes`; `kind(data) -> str` returning `"rom"` (no record or type 1), `"app"` (type 2), `"combined"` (type 3 at 0xC0 and type 2 at 0x800 + 0xC0), raising `MarkerError` for type 3 alone.

- [ ] **Step 1: Write the failing tests** in `tools/test_build_marker.py`: `test_check_accepts_listed_types` (a patched type-2 image passes `check(img, (2,))` and fails `check(img)` with "wrong build type 2"); `test_combine_pads_and_checks` (`combine(bl, app)` is `bl + b"\xFF" * (2048 - len(bl)) + app`, and `check_combined` returns records of types 3 and 2); `test_combined_refuses_bad_half` (a flipped byte in either half → `MarkerError` naming "bootloader" or "app"); `test_combined_refuses_non_ff_padding`; `test_combine_refuses_oversize_bootloader` (2049 B → `MarkerError`); `test_kind` (all four outcomes, type 3 alone raises).
- [ ] **Step 2:** `python -m unittest tools.test_build_marker` — FAIL (names undefined).
- [ ] **Step 3:** Implement in `tools/build_marker.py`. `check_combined` checks the bootloader slice `data[:bl.image_length]` as type 3 with length ≤ 2048, the padding is all 0xFF, and `data[0x800:]` as type 2. Move the C struct to `build_record.h` and include it from `build_info.h`; `link_flash.check_image` keeps calling `check(data)` for now.
- [ ] **Step 4:** `python -m unittest discover -s tools` and `pio run -e iheater_rev1_1_uart` — PASS, and the UART `.bin` is byte-identical to before (same SHA state).
- [ ] **Step 5: Commit** `feat(tools): build marker knows link-bootloader build types and combined images`

### Task 2: Boot decision and app check (`Lib/LinkBoot`)

**Files:**
- Create: `Lib/LinkBoot/linkboot.h`, `Lib/LinkBoot/lb_boot.c`, `Lib/LinkBoot/lb_crc32.c`
- Test: `test/test_linkboot_boot/test_main.c`

**Interfaces:**
- Produces (`linkboot.h`):
  - Constants: `LB_APP_BASE 0x08000800u`, `LB_APP_SIZE 28672u`, `LB_PAGE 1024u`, `LB_CHUNK 128u`, `LB_RAM_BASE 0x20000000u`, `LB_RAM_END 0x20001800u`, `LB_ENTRY_FLAG_ADDR 0x200000C0u`, `LB_ENTRY_FLAG 0xB007B007u`, `LB_VERSION_MAJOR 1`, `LB_VERSION_MINOR 0`, `LB_PROTO 0x8001u`, `LB_CSR_RESET_FLAGS 0xFE000000u`, `LB_CSR_SFTRSTF (1u << 28)`.
  - `typedef struct { const uint8_t *app; bool (*erase_page)(void *ctx, uint32_t off); bool (*program_half)(void *ctx, uint32_t off, uint16_t v); uint32_t (*crc32)(void *ctx, const uint8_t *p, uint32_t len, uint32_t zero_off); void *ctx; } LbFlash;` — `app` points at the app area as the CPU sees it; offsets are from `LB_APP_BASE`; `erase_page` gets a multiple of 1024 below `LB_APP_SIZE`; `program_half` returns true only when the half-word reads back as `v`; `crc32` is zlib's CRC-32 of `p[0..len)` with the four bytes at `zero_off` taken as 0.
  - `enum { LB_APP_OK = 0, LB_APP_BAD_VECTORS = 1, LB_APP_BAD_RECORD = 2, LB_APP_BAD_LENGTH = 3, LB_APP_BAD_CRC = 4 };`
  - `uint8_t lb_app_check(const LbFlash *f);`
  - `typedef enum { LB_BOOT_RESET, LB_BOOT_JUMP, LB_BOOT_STAY_ASKED, LB_BOOT_STAY_NO_APP } LbBoot;`
  - `LbBoot lb_boot_decide(uint32_t flag, uint32_t flag_inv, uint32_t rcc_csr, uint32_t mem_mode, const LbFlash *f, uint8_t *app_check);` — rules in order: `mem_mode != 0` → RESET; no `LB_CSR_RESET_FLAGS` bit → RESET; flag == `LB_ENTRY_FLAG` and flag_inv == ~flag and SFTRSTF set → STAY_ASKED (app check still run, result in `*app_check`); app check OK → JUMP; else STAY_NO_APP. `*app_check` is written whenever the check ran.
  - `uint32_t lb_crc32_sw(void *ctx, const uint8_t *p, uint32_t len, uint32_t zero_off);` (bitwise, `lb_crc32.c`; used by tests and as the fallback).
  - `uint16_t lb_record_version(const uint8_t *rec);` — `fw_version` of a `BuildInfo` at `rec` if its magic and `build_type` 3 are right, else 0 (used by the app for input 0x16).

- [ ] **Step 1: Write the failing tests** with a host fake (`uint8_t app[LB_APP_SIZE]` filled with 0xFF, a helper that builds a valid image: SP 0x20001800, reset vector `LB_APP_BASE + 0x101`, type-2 record at 0xC0, length 3000, CRC from `lb_crc32_sw`): `test_crc_matches_zlib` (CRC of "123456789" with `zero_off` past the end is 0xCBF43926); `test_app_ok`; `test_app_bad_sp` (0x1FFFFFFC and 0x20001804); `test_app_even_or_outside_reset_vector`; `test_app_wrong_magic_or_type` (types 1 and 3 → BAD_RECORD); `test_app_bad_length` (0, < 0xE0, > 28672); `test_app_bad_crc`; `test_decide_resets_after_rom_go` (mem_mode 1 → RESET; csr 0 → RESET; both before any flash read: the fake's `app` is NULL and must not be touched); `test_decide_stay_when_asked` (needs SFTRSTF; POR with the flag → JUMP); `test_decide_flag_needs_complement`; `test_decide_jump`; `test_decide_no_app`; `test_record_version` (type 3 → `0x0100`, type 2 → 0).
- [ ] **Step 2:** `pio test -e native -f test_linkboot_boot` — FAIL (no `linkboot.h`).
- [ ] **Step 3:** Implement `lb_boot.c` and `lb_crc32.c`. Include `build_record.h` for the record layout. No HAL, no `config.h`.
- [ ] **Step 4:** `pio test -e native` — all PASS.
- [ ] **Step 5: Commit** `feat(linkboot): boot decision and app check`

### Task 3: Bootloader session and registers (`Lib/LinkBoot`)

**Files:**
- Create: `Lib/LinkBoot/lb_session.c`
- Modify: `Lib/LinkBoot/linkboot.h`
- Test: `test/test_linkboot_session/test_main.c`

**Interfaces:**
- Consumes: Task 2's `LbFlash`, `lb_app_check`; `modbus_frame_is_ours`, `modbus_crc16`, `modbus_exception` from `Lib/ModbusRtu` (not `modbus_handle_frame`: the bootloader keeps its own small dispatcher for size).
- Produces:
  - `enum { LB_WHY_ASKED = 1, LB_WHY_NO_APP = 2 };` `enum { LB_ST_WAIT_APP = 1, LB_ST_WAIT_NO_APP = 2, LB_ST_ERASED = 3, LB_ST_WRITING = 4 };` `enum { LB_ERR_NONE = 0, LB_ERR_ERASE = 1, LB_ERR_RANGE = 2, LB_ERR_NOT_BLANK = 3, LB_ERR_PROGRAM = 4, LB_ERR_BOOT = 5 };`
  - Registers: `LB_REG_CMD 0x0300u`, `LB_REG_CHUNK 0x0310u`, `LB_CHUNK_REGS 65u`, `LB_MAX_CHUNK_INDEX 223u`, `LB_INPUT_REGS 0x20u`, `LB_TIMEOUT_MS 30000u`.
  - `typedef struct { const LbFlash *f; uint8_t why, state, app_check, last_error; uint16_t chunks; uint32_t timeout_ms; bool reset_now; } LinkBoot;`
  - `void lb_init(LinkBoot *b, const LbFlash *f, uint8_t why, uint8_t app_check);` — state WAIT_APP if `app_check == LB_APP_OK` else WAIT_NO_APP; timeout runs only for WHY_ASKED with a valid app.
  - `int lb_handle_frame(LinkBoot *b, const uint8_t *req, size_t n, uint8_t *resp, size_t cap);` — −1 means silent; else reply length. Needs `cap ≥ 69` (FC04 of 32 registers).
  - `void lb_tick(LinkBoot *b, uint32_t elapsed_ms);` `bool lb_reset_requested(const LinkBoot *b);`

Rules the tests pin (from the spec's tables): FC04 any range inside 0x00–0x1F (else 0x02; frame length ≠ 8 → 0x03), registers 0x00–0x07 as the spec, the rest 0, `timeout_s` = ceil(ms / 1000). FC06 only at 0x0300 (else 0x02), values 1 and 2 (else 0x03). FC10 only at 0x0310 with 65 registers (else 0x02), byte count 130 and frame length 139 (else 0x03). Other function codes 0x01. Erase: pages 0x000–0x6C00 in order, stops at the first failure (0x04, `LB_ERR_ERASE`), sets state ERASED, `chunks` 0, stops the timeout, clears `last_error` on success. Chunk *i* (register 0) at offset 128·*i*, data big-endian per register (first file byte = high byte); each half-word: equal → skip, 0xFFFF → `program_half`, else stop with 0x04 / `LB_ERR_NOT_BLANK`; a failed program → 0x04 / `LB_ERR_PROGRAM`; index > 223 → 0x04 / `LB_ERR_RANGE`; success → `chunks++`, state WRITING. Boot: `app_check = lb_app_check(f)`; OK → normal reply and `reset_now`; else 0x04 / `LB_ERR_BOOT`. `last_error` stays until the next error or a successful erase.

- [ ] **Step 1: Write the failing tests** (a fake `LbFlash` over a host buffer counting erases and programs, refusing programs over non-0xFFFF like PGERR, with a "fail page N" and "fail program at offset" switch; frames built with `modbus_crc16`): `test_read_status_regs`; `test_read_past_0x1f_refused`; `test_unused_regs_read_zero`; `test_bad_crc_and_other_slave_silent`; `test_unknown_function`; `test_erase_all_pages_in_order`; `test_erase_failure_stops`; `test_chunk_written`; `test_chunk_resend_is_idempotent` (second identical frame: OK, zero new programs); `test_chunk_conflict` (`LB_ERR_NOT_BLANK`); `test_chunk_index_223_ok_224_refused` (and the fake asserts no offset ≥ 28672 is ever touched); `test_short_last_chunk_padded` (a 3000-byte image sent as 24 chunks with 0xFF padding boots); `test_chunk_wrong_count_or_address`; `test_boot_valid_requests_reset`; `test_boot_invalid_refused` (`app_check` and `last_error` readable after); `test_timeout_only_when_asked_with_app` (30 s of ticks → reset; WHY_NO_APP → never); `test_timeout_stops_after_erase`.
- [ ] **Step 2:** `pio test -e native -f test_linkboot_session` — FAIL.
- [ ] **Step 3:** Implement `lb_session.c`.
- [ ] **Step 4:** `pio test -e native` — all PASS.
- [ ] **Step 5: Commit** `feat(linkboot): Modbus session, registers, erase and chunk writes`

### Task 4: Bootloader firmware and its build

**Files:**
- Create: `Bootloader/bl_main.c` (vectors, reset path, stay loop, UART, LEDs), `Bootloader/bl_flash.c` (FLASH register glue, CRC unit), `Bootloader/bl_info.c` (the type-3 record), `Bootloader/bl_env.py` (adds the CMSIS include paths from the `framework-stm32cubef0` package), `ld/STM32F042F6_linkboot.ld`
- Modify: `platformio.ini` (new env, `default_envs` with it first), `convert_to_bin.py`

**Interfaces:**
- Consumes: everything in `linkboot.h`; `BuildInfo` from `build_record.h`; `build_marker.patch` in the post-build step.
- Produces: `Firmware/iheater_rev1_1_linkboot_v1.0.bin` and `.pio/build/iheater_rev1_1_linkboot/firmware.bin` (patched record, type 3), used by Task 5's combined image.

Env `iheater_rev1_1_linkboot`: `framework =` (none), `build_type = release`, `build_flags = -Os -DLINKBOOT_BUILD -ICore/Inc`, `build_src_filter = -<*> +<../../Bootloader/>`, `board_build.ldscript = ld/STM32F042F6_linkboot.ld`, `board_upload.maximum_size = 2048`, `extra_scripts = pre:Bootloader/bl_env.py, post:convert_to_bin.py`, `platform_packages` listing `framework-stm32cubef0` so the headers are installed even when this env builds alone. Verify the include paths and that `-mcpu=cortex-m0 -mthumb` reach the compile lines (`pio run -e iheater_rev1_1_linkboot -v`).

Linker script: FLASH 0x08000000 length 2K; `.isr_vector` (4 words: `_estack`, `Reset_Handler`, NMI, HardFault) at 0; `.build_info` asserted at 0xC0, 32 B; `.text`/`.rodata` after it (small functions may go in the gap with a `.text.gap` section, builder's call); RAM: `VECTRAM` 0x20000000 (192 B) and `HANDOFF` 0x200000C0 (64 B) declared and unused by the bootloader except the two flag words, `RAM` from 0x20000100; `.data` discarded or asserted empty (no initialised data); `ASSERT(. <= 0x08000800)`.

Glue behaviour (spec "Reset path" and "Staying"): PA1/PA2 low first; `lb_boot_decide` with the flag words read from `LB_ENTRY_FLAG_ADDR`; clear both words always; RESET → `NVIC_SystemReset`; JUMP → CRC clock off, `__set_MSP(sp)`, branch to the reset vector, reset flags untouched (the app reports them); stay → IWDG (PR 3, RLR 2000), HSI48, USART1 as the constraints, LED pattern (builder's call, for example LED2 blinking 1 Hz; LED pins PA5/PA6/PA7), SysTick polled (`COUNTFLAG`, 1 ms at 48 MHz) feeding `lb_tick`, frames ended by RTOF and handed to `lb_handle_frame`, reply sent and TC awaited, then `NVIC_SystemReset` if `lb_reset_requested`. `bl_flash.c` refuses any address outside `[LB_APP_BASE, LB_APP_BASE + LB_APP_SIZE)` on its own (defence in depth), refreshes the IWDG while BSY, and provides `crc32` from the CRC unit (REV_IN byte, REV_OUT, init 0xFFFFFFFF, final XOR) or `lb_crc32_sw` if the unit doesn't fit the budget.

`convert_to_bin.py`: detect `LINKBOOT_BUILD` like `_is_uart_build`; name the output `<env>_v<LB_VERSION_MAJOR>.<LB_VERSION_MINOR>.bin` (parsed from `linkboot.h`); patch and check the record with `build_types=(3,)`.

- [ ] **Step 1:** Write the env, linker script and sources; `pio run -e iheater_rev1_1_linkboot` — SUCCESS; record the size (must be ≤ 2048; if over, first drop the LED pattern to one LED toggle, then move small functions into the gap).
- [ ] **Step 2:** `arm-none-eabi-objdump -d` the `.elf`: confirm nothing writes `PA1`/`PA2` high (no `BSRR` write with bits 1 or 2), and the only RAM addresses below 0x20000100 written are 0x200000C0 and 0x200000C4.
- [ ] **Step 3:** `python tools/build_marker.py`-style check from a REPL: `build_marker.check(open(bin,"rb").read(), (3,))` passes.
- [ ] **Step 4:** All gates.
- [ ] **Step 5: Commit** `feat(linkboot): bootloader firmware and build env`

### Task 5: The UART app behind the bootloader

**Files:**
- Modify: `ld/STM32F042F6_iheater_link.ld`, `platformio.ini` (`board_upload.maximum_size = 28672` for the UART env), `Core/Src/build_info.c` (type 2), `Core/Src/link_app.c`, `Core/Inc/link_app.h`, `Core/Src/main.c:225`, `Lib/LinkCore/link_regs.{c,h}`, `convert_to_bin.py`
- Delete: `Lib/LinkCore/boot_entry.{c,h}`, `test/test_boot_entry/`
- Test: `test/test_link_regs/test_main.c`

**Interfaces:**
- Consumes: `LB_ENTRY_FLAG_ADDR`, `LB_ENTRY_FLAG`, `lb_record_version` (Task 2); `build_marker.combine` (Task 1).
- Produces: `void LinkApp_RemapVectors(void);` (replaces `LinkApp_EarlyBoot`, first call in `main()` for the UART build); `LinkSnapshot.bootloader_version` (`uint16_t`); input register 0x16; `Firmware/iheater_rev1_1_uart_full_v<ver>.bin`.

- [ ] **Step 1: Write the failing test** in `test_link_regs`: `test_input_0x16_bootloader_version` (snapshot value 0x0100 reads back at 0x16; 0x17 still exception 0x02; 0x00 still 1).
- [ ] **Step 2:** `pio test -e native -f test_link_regs` — FAIL.
- [ ] **Step 3:** Add the field and register. In `LinkApp_Init`, fill it with `lb_record_version((const uint8_t *)0x080000C0)`.
- [ ] **Step 4:** Linker script: FLASH ORIGIN 0x08000800 LENGTH 28K; RAM `VECTRAM` 0x20000000/192 B (reserved, `.vectram (NOLOAD)` of 192 B), `HANDOFF` 0x200000C0/64 B with the app's `.noinit` placed at 0x200000C8 onward (the flag words at 0x200000C0–C7 are reserved, not variables), `RAM` from 0x20000100 length 6K − 256; keep the `.build_info` asserts (now ORIGIN(FLASH) + 0xC0); assert `.isr_vector` is exactly 192 B.
- [ ] **Step 5:** `LinkApp_RemapVectors`: copy 48 words from 0x08000800 to 0x20000000, enable the SYSCFG clock, set `MEM_MODE` to 0b11. The 0x0102 flow writes `LB_ENTRY_FLAG` and its complement through `LB_ENTRY_FLAG_ADDR` instead of `s_boot_flag`, then resets as today. Delete `LinkApp_EarlyBoot`, `boot_rom_erase_and_jump` (`.RamFunc`) and `boot_entry.*`. `build_info.c`: `BUILD_TYPE_UART_LINKBOOT`. Everything under `#if INPUT_MODE == INPUT_MODE_UART`.
- [ ] **Step 6:** `convert_to_bin.py`, UART build only: after the marker check, if `$PROJECT_BUILD_DIR/iheater_rev1_1_linkboot/firmware.bin` exists, write `build_marker.combine(bl, app)` to `Firmware/<env>_full_v<ver>.bin` and check it with `check_combined`; if it is missing, print a warning naming `pio run -e iheater_rev1_1_linkboot` (not an error). The app check in the marker step uses `build_types=(2,)`.
- [ ] **Step 7:** `pio run` (6 envs) — SUCCESS, UART app ≤ 28,672 B; the other four `.bin` sizes equal `main`'s (16,648 / 16,880 / 17,192 / 16,880). `pio test -e native` — PASS. `objdump` of the app: `Reset_Handler` and the vectors at 0x08000800, `.build_info` at 0x080008C0, no `.RamFunc`.
- [ ] **Step 8: Commit** `feat(link): UART app runs behind the link bootloader`

### Task 6: Modbus RTU master (tools)

**Files:**
- Create: `tools/rtu.py`
- Test: `tools/test_rtu.py`

**Interfaces:**
- Produces: `class RtuError(link_probe.ProbeError)`, `class RtuException(link_probe.ExceptionReply)` (has `.code`); `crc16(data: bytes) -> int`; `class RtuMaster(port, slave=1, timeout=1.0)` with `read(holding: bool, address: int, count: int) -> list[int]`, `write(address: int, value: int, timeout: float | None = None) -> None` (FC06), `write_many(address: int, values: list[int], timeout: float | None = None) -> None` (FC10), `close()`. Same `read`/`write` shape as `link_probe.Link`, so `link_flash.cool_down` works with it unchanged. Single shot: no retries inside; flushes input before each request; a timeout, short reply, bad CRC, wrong slave or function → `RtuError`; an exception reply → `RtuException`.

- [ ] **Step 1: Write the failing tests** with a scripted fake port (records writes, returns canned bytes): `test_crc16_known` (`01 03 00 00 00 0A` → `C5 CD` on the wire), `test_read_input_frame_and_decode`, `test_write_single_echo`, `test_write_many_frame` (65 registers → 139-byte request), `test_exception_reply`, `test_bad_crc_reply`, `test_timeout`.
- [ ] **Step 2:** `python -m unittest tools.test_rtu` — FAIL.
- [ ] **Step 3:** Implement with pyserial's `read(n)`/`timeout`; `link_probe` imported at module level is fine (pymodbus is imported lazily there).
- [ ] **Step 4:** `python -m unittest discover -s tools` — PASS.
- [ ] **Step 5: Commit** `feat(tools): stdlib Modbus RTU master`

### Task 7: Link-bootloader flash path (tools)

**Files:**
- Create: `tools/linkboot_flash.py`
- Modify: `tools/link_flash.py` (`check_image`, `main` routing, docstring and `--help` text)
- Test: `tools/test_linkboot_flash.py`

**Interfaces:**
- Consumes: `RtuMaster` (Task 6), `build_marker.kind`/`check` (Task 1), `link_flash.cool_down`.
- Produces: `class LinkbootError(Exception)`; `flash_linkboot(master, image: bytes, cool_timeout: float, sleep=time.sleep, clock=time.monotonic) -> None` implementing the spec's flasher contract steps 2–6 (constants: `TRIES = 5`, `ERASE_TIMEOUT = 2.0`, `ENTRY_POLL = 0.1`, `ENTRY_WAIT = 3.0`, `BOOT_WAIT = 5.0`, one restart from erase on a refused boot or `LB_ERR_NOT_BLANK`). `link_flash.check_image(data) -> tuple[str, str]` returns `(kind, line)`. `main` routes `"app"` to `flash_linkboot` over an 8N1 `serial.Serial` (`--enter` accepted and ignored with a note: entry is automatic), `"rom"` and `"combined"` to the ROM path; type 3 alone exits 2.

- [ ] **Step 1: Write the failing tests** with `FakeBoard`, a serial-like fake that answers whole request frames: app mode (input 0x00 = 1, 0x0A heater, 0x0C target, 0x16 = 0x0100 or exception 0x02 when built "old"; 0x0100 and 0x0102 writes; `0xB007` switches to bootloader mode) and bootloader mode (the spec's registers; idempotent chunks; boot → app mode with the new image), with fault hooks to drop a request, drop a reply or corrupt a reply byte: `test_full_flash_from_app`; `test_already_in_bootloader_skips_entry`; `test_refuses_board_without_linkboot` (no `0xB007` ever written); `test_lost_reply_resends_same_frame`; `test_corrupt_reply_resends`; `test_gives_up_after_five_tries`; `test_not_blank_restarts_from_erase_once`; `test_refused_boot_restarts_once_then_fails`; `test_odd_length_image` (last chunk padded with 0xFF); `test_never_addresses_past_chunk_223`; `test_main_routes_by_kind` (type 3 alone → exit 2, nothing sent).
- [ ] **Step 2:** `python -m unittest tools.test_linkboot_flash` — FAIL.
- [ ] **Step 3:** Implement; keep the ROM path's behaviour and messages unchanged.
- [ ] **Step 4:** `python -m unittest discover -s tools` — PASS (existing `test_link_flash` still green).
- [ ] **Step 5: Commit** `feat(tools): flash the UART app through the link bootloader`

### Task 8: First install of the combined image over the ROM (tools)

**Files:**
- Modify: `tools/link_flash.py` (`enter_bootloader`, `check_image` for `"combined"`, `MAX_IMAGE` stays 30720)
- Test: `tools/test_link_flash.py`

**Interfaces:**
- Consumes: `build_marker.check_combined` (Task 1); `link_probe.Link`-shaped link via `link_factory`.
- Produces: `enter_bootloader(..., refuse_linkboot: bool = False)`: when true, before the cool-down it reads input 0x00 and 0x16; 0x00 = 0x8001, or 0x16 answering non-zero → `FlashError("the board already has the link bootloader; flash the app-only image (…_uart_v….bin) instead")`; 0x16 exception 0x02 → go on. `main` passes `refuse_linkboot=True` for `"combined"`.

- [ ] **Step 1: Write the failing tests**: `test_combined_flashes_over_rom` (FakeRom gets the whole combined image at 0x08000000, word 0 last, nothing at or above 0x08007800, Go to 0x08000000); `test_combined_refused_when_board_has_linkboot` (fake link reads 0x16 = 0x0100 → FlashError, no `0xB007` write); `test_combined_refused_when_bootloader_answers` (0x00 = 0x8001); `test_combined_proceeds_on_old_firmware` (0x16 → exception 0x02); `test_combined_bad_half_exit_2`.
- [ ] **Step 2:** `python -m unittest tools.test_link_flash` — FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** All gates.
- [ ] **Step 5: Commit** `feat(tools): install the bootloader and app over the ROM`

### Task 9: Docs

**Files:**
- Modify: `AGENTS.md` (six envs; memory map; bootloader ≤ 2048 B; trust boundary now enforced by the bootloader and still binding on ST-Link/DFU use; `.RamFunc` rule removed), `docs/en/README.md` and `docs/ru/README.md` (update section rewritten: app-only image over the link, first install with the full image, DFU for the bootloader, recovery when the bootloader answers at power-up), `docs/design/2026-11-19-uart-link-design.md` (0x0102 row, new 0x16 row), `docs/design/2026-11-22-bootloader-entry-design.md` (status line: superseded for the update path), `docs/design/2026-11-24-link-bootloader-design.md` (record the `boot_entry` deviation above), `tools/link_probe.py` (`bootloader` command text no longer says it erases the app), `CHANGELOG.md` (Unreleased, existing style).

- [ ] **Step 1:** Write the changes; en and ru stay in step.
- [ ] **Step 2:** All gates; `git diff --stat` shows no whole-file line-ending changes.
- [ ] **Step 3: Commit** `docs: link bootloader`

## Bench checks (owner, after Task 9)

The spec's list, in order: install the full image over the ROM with `link_flash.py --enter` (this is the first real Go into our bootloader — Review Focus 1), vectors and interrupts, entry and the 30 s timeout, a full flash, an interrupted flash, the fault and calibration surviving, power-up time, DFU.
