# Bootloader Entry over the Link (UART build) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In the UART build, writing `0xB007` to holding register 0x0102 puts the board in the STM32 ROM bootloader, but only when it is cool. A Remote, or the PC reference tool, can then reflash the application over the link wires.

**Architecture:**
- HAL-free policy lives in `Lib/LinkCore`, with native tests:
  - the cool-down gate, in `fault_policy`;
  - the register write, in `link_regs`;
  - the early-boot decision, a new `boot_entry` module.
- `Core/Src/link_app.c` acts on the approved write: heater off, reply, set the RAM flag, reset. Its new `LinkApp_EarlyBoot()` runs first in `main()` and jumps into the ROM.
- `tools/link_flash.py` is the PC reference flasher, using the AN3155 protocol.

**Tech Stack:** C (gnu11), STM32Cube HAL / CMSIS, PlatformIO, Unity (`pio test -e native`), Python 3 with pyserial and pymodbus 3.x.

**Spec:** `docs/design/2026-11-22-bootloader-entry-design.md`

## Global Constraints

- Only the UART build changes behaviour. All new firmware code in `Core/` sits under `#if INPUT_MODE == INPUT_MODE_UART`. The other four envs must compile exactly as today.
- Use the existing `LINK_BOOTLOADER_MAGIC` (0xB007U, `Core/Inc/config.h:122`). Add `#define BOOTLOADER_SAFE_TEMP 50.0f` next to it.
- Exception codes: gate refused → `MODBUS_EX_ILLEGAL_ADDRESS` (0x02); any value other than the magic → `MODBUS_EX_ILLEGAL_VALUE` (0x03). Reads of 0x0102 stay 0.
- Never write the fault page (0x08007C00) or NVS (0x08007800). The flasher erases pages 0–29 at most, never mass erase.
- IWDG: the early-boot path runs before `MX_IWDG_Init`, so it starts no watchdog. Every new wait loop in the firmware must refresh the IWDG.
- UART image ≤ 30720 B (it is about 26.3 KB now).
- Gates: `pio run` (all 5 envs) and `pio test -e native` (all pass). On Windows, the native tests need `export PATH="$HOME/scoop/apps/mingw/current/bin:$PATH"`.
- LF line endings. Canadian spelling in new English text. The en and ru READMEs stay in step.
- Commits: conventional subjects, on branch `feature/bootloader-entry`, trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Do not push.

## Review Focus

1. **A write while heating.** The Remote writes `0xB007` while the target is non-zero, or while the element is 51 °C. Expected: exception 0x02, no flag set. Tests: `test_gate_target_nonzero`, `test_gate_heater_edge`, `test_bootloader_refused_by_gate`.
2. **A latched fault.** The fault is latched and the element is cool: entry is allowed. With a thermistor open it is refused. Tests: `test_bootloader_allowed_in_fault`, `test_gate_invalid_readings`.
3. **Random RAM at power-on.** It must never enter the ROM, which needs the flag, its complement and a software reset. Test: `test_boot_decision_needs_all_three`.
4. **The return from the ROM's Go, with no reset.** Expected: exactly one reset, and no loop on a normal boot. Tests: `test_boot_decision_go_return_resets`, `test_boot_decision_normal_boot`.
5. **The PC flasher given a too-large or non-firmware file.** Expected: it refuses before it erases anything. Covered by `check_image` in Task 3, run in Step 3.

---

### Task 1: HAL-free gate, register write and boot decision

**Files:**
- Modify: `Core/Inc/config.h` (add `BOOTLOADER_SAFE_TEMP`)
- Modify: `Lib/LinkCore/fault_policy.{c,h}`, `Lib/LinkCore/link_regs.{c,h}`
- Create: `Lib/LinkCore/boot_entry.{c,h}`
- Test:
  - `test/test_fault_policy/test_main.c`
  - `test/test_link_regs/test_main.c`: replace `test_bootloader_reserved`
  - Create `test/test_boot_entry/test_main.c`, in the same layout as `test/test_air_watch/test_main.c`

**Interfaces (produces):**

```c
/* fault_policy.h */
/* true when entering the ROM bootloader is safe: target_c == 0, both
 * readings finite and above MIN_AIR_TEMP / MIN_TEMP, heater_c <= BOOTLOADER_SAFE_TEMP. */
bool fault_bootloader_allowed(float target_c, float air_c, float heater_c);

/* link_regs.h: LinkCommands gains one field */
typedef struct { bool target_written; uint16_t target_c10; bool clear_approved; bool bootloader_approved; } LinkCommands;

/* boot_entry.h */
#define BOOT_ENTRY_FLAG      0x524F4D21UL  /* "ROM!" */
#define BOOT_CSR_RESET_FLAGS 0xFE000000UL  /* RCC_CSR bits 25..31: OBL, PIN, POR, SFT, IWDG, WWDG, LPWR */
#define BOOT_CSR_SFTRSTF     (1UL << 28)
typedef enum { BOOT_NORMAL = 0, BOOT_RESET = 1, BOOT_ENTER_ROM = 2 } BootDecision;
BootDecision boot_entry_decide(uint32_t flag, uint32_t flag_inv, uint32_t rcc_csr, uint32_t mem_mode);
```

`boot_entry_decide` applies these rules in order:
1. `mem_mode != 0` → `BOOT_RESET`.
2. `(rcc_csr & BOOT_CSR_RESET_FLAGS) == 0` → `BOOT_RESET`.
3. `flag == BOOT_ENTRY_FLAG && flag_inv == ~BOOT_ENTRY_FLAG && (rcc_csr & BOOT_CSR_SFTRSTF)` → `BOOT_ENTER_ROM`.
4. Otherwise → `BOOT_NORMAL`.

`link_regs_write_holding`, case 0x0102:
- If `value != LINK_BOOTLOADER_MAGIC`, return `MODBUS_EX_ILLEGAL_VALUE`.
- If `!fault_bootloader_allowed(r->snap.air_target_c, r->snap.air_c, r->snap.heater_c)`, return `MODBUS_EX_ILLEGAL_ADDRESS`.
- Otherwise set `r->cmd.bootloader_approved = true` and return 0.
- `active_fault` does not matter here.

- [ ] **Step 1: Write the failing tests.**
  - `test_fault_policy`:
    - `test_gate_ok`: `fault_bootloader_allowed(0, 25, 40)` is true.
    - `test_gate_target_nonzero`: `(53, 25, 40)` is false.
    - `test_gate_heater_edge`: `(0, 25, BOOTLOADER_SAFE_TEMP)` is true; `(0, 25, BOOTLOADER_SAFE_TEMP + 0.1f)` is false.
    - `test_gate_invalid_readings`: each of these is false: `(0, NAN, 40)`, `(0, 25, NAN)`, `(0, MIN_AIR_TEMP, 40)`, `(0, 25, MIN_TEMP)`, `(0, 25, INFINITY)`.
  - `test_link_regs`, replacing `test_bootloader_reserved`. Each test calls `fill()`, then sets `snap.air_target_c = 0`, `air_c = 25`, `heater_c = 40` and `active_fault = 0` unless it says otherwise.
    - `test_bootloader_magic_accepted`: the write returns 0, `cmd.bootloader_approved` is true, and `rd_hold(0x0102)` is 0.
    - `test_bootloader_wrong_value`: values 0, 1 and 0xB006 each return `MODBUS_EX_ILLEGAL_VALUE`, and the flag stays false.
    - `test_bootloader_refused_by_gate`: with `air_target_c = 53`, the write returns `MODBUS_EX_ILLEGAL_ADDRESS`; with the target at 0 and `heater_c = 51`, it does too. The flag stays false.
    - `test_bootloader_allowed_in_fault`: with `active_fault = 0x06`, the write returns 0 and the flag is true.
  - `test_boot_entry`, with `F = BOOT_ENTRY_FLAG`, `SFT = BOOT_CSR_SFTRSTF`, `POR = 1u<<27`, `PIN = 1u<<26`:
    - `test_boot_decision_normal_boot`: `(0, 0, POR|PIN, 0)` and `(F, ~F, POR|PIN, 0)` are both `BOOT_NORMAL`.
    - `test_boot_decision_enter`: `(F, ~F, SFT, 0)` is `BOOT_ENTER_ROM`.
    - `test_boot_decision_needs_all_three`: `(F, 0, SFT, 0)`, `(0, ~F, SFT, 0)` and `(F, F, SFT, 0)` are all `BOOT_NORMAL`.
    - `test_boot_decision_go_return_resets`: `(0, 0, 0, 0)` is `BOOT_RESET`; `(0, 0, SFT, 1)` is `BOOT_RESET`; `(F, ~F, SFT, 1)` is `BOOT_RESET`, because rule 1 comes first.
- [ ] **Step 2: Run them to verify they fail.** Run `pio test -e native`. Expected: compile errors (`fault_bootloader_allowed`, `boot_entry.h`, `bootloader_approved`).
- [ ] **Step 3: Implement** the three units per the interfaces. Add the `BOOTLOADER_SAFE_TEMP` define to `config.h` beside `LINK_BOOTLOADER_MAGIC`, with a comment saying the ROM bootloader cannot run the fan. `boot_entry.c` includes nothing from HAL.
- [ ] **Step 4: Run the full native suite.** Run `pio test -e native`. Expected: all suites pass. Then run `pio run`: 5/5, because firmware code may already use `LinkCommands`.
- [ ] **Step 5: Commit** with `feat(link): bootloader entry gate and boot decision`.

### Task 2: Firmware glue (UART build)

**Files:**
- Modify: `Core/Src/link_app.c`, `Core/Inc/link_app.h`, `Core/Src/main.c`

**Interfaces:**
- Consumes: `fault_bootloader_allowed`, `LinkCommands.bootloader_approved`, `boot_entry_decide`, and `BOOT_*` (Task 1).
- Produces: `void LinkApp_EarlyBoot(void);` in `link_app.h`. It is the first statement in `main()` under `#if INPUT_MODE == INPUT_MODE_UART`, before `HAL_Init()`.

- [ ] **Step 1: The entry flag.** In `link_app.c`, add two `static volatile uint32_t` words in `.noinit`, `s_boot_flag` and `s_boot_flag_inv`, next to the clears block. Add a comment saying why there are two words: RAM is random at power-on.

- [ ] **Step 2: Act on the approved write.** In `LinkApp_Service`, after the clear handling and before the normal reply send:
  - If `s_regs.cmd.bootloader_approved && resp_len > 0`:
    1. Clear the command flag.
    2. Check the gate again with live values: `fault_bootloader_allowed(s_target_c, air_temp, heater_temp)`.
       - If it fails, which should not happen, replace the reply with `modbus_exception(req[1], MODBUS_EX_ILLEGAL_ADDRESS, ...)` and carry on as normal.
    3. Otherwise:
       - Call `SetHeaterPWM(0.0f)`. It is defined in `main.c`; declare it extern beside `ClearErrorCode`.
       - Write the fan pin low.
       - `link_uart_send(resp, resp_len)`.
       - Set `s_boot_flag = BOOT_ENTRY_FLAG; s_boot_flag_inv = ~BOOT_ENTRY_FLAG;`.
       - `NVIC_SystemReset()`.
  - Always clear `bootloader_approved`, even when the reply length is 0.

- [ ] **Step 3: `LinkApp_EarlyBoot`.** Use only CMSIS register access (no HAL calls; `HAL_Init` has not run yet):

```c
void LinkApp_EarlyBoot(void)
{
    RCC->APB2ENR |= RCC_APB2ENR_SYSCFGEN;
    (void)RCC->APB2ENR;
    BootDecision d = boot_entry_decide(s_boot_flag, s_boot_flag_inv, RCC->CSR,
                                       SYSCFG->CFGR1 & SYSCFG_CFGR1_MEM_MODE);
    s_boot_flag = 0U;
    s_boot_flag_inv = 0U;
    if (d == BOOT_RESET) NVIC_SystemReset();
    if (d != BOOT_ENTER_ROM) return;

    RCC->CSR |= RCC_CSR_RMVF;            /* so a Go without a reset is seen as one */
    RCC->AHBENR |= RCC_AHBENR_GPIOAEN;   /* PA1 heater, PA2 fan: outputs, low */
    (void)RCC->AHBENR;
    GPIOA->BRR = (1U << 1) | (1U << 2);
    GPIOA->OTYPER &= ~((1U << 1) | (1U << 2));
    GPIOA->MODER = (GPIOA->MODER & ~((3U << 2) | (3U << 4))) | (1U << 2) | (1U << 4);

    SYSCFG->CFGR1 = (SYSCFG->CFGR1 & ~SYSCFG_CFGR1_MEM_MODE) | SYSCFG_CFGR1_MEM_MODE_0;
    uint32_t sp = *(volatile uint32_t *)0x00000000UL;  /* system memory, now at 0 */
    uint32_t pc = *(volatile uint32_t *)0x00000004UL;
    __set_MSP(sp);
    ((void (*)(void))pc)();
    for (;;) { }
}
```

  `LinkApp_Init` still reads and clears the reset flags later on normal boots. Clearing them here happens only on the path into the ROM.

- [ ] **Step 4: Call it from `main.c`.** Add the call as the first statement of `main()`, under `#if INPUT_MODE == INPUT_MODE_UART`, in a `USER CODE BEGIN 1` block so CubeMX keeps it.
- [ ] **Step 5: Build.** Run `pio run`. Expected: 5/5. Record the UART image size; it must be ≤ 30720 B. Run `pio test -e native`. Expected: all pass.
- [ ] **Step 6: Commit** with `feat(link): enter the ROM bootloader on 0x0102`.

### Task 3: Tools and docs

**Files:**
- Modify: `tools/link_probe.py`
- Create: `tools/link_flash.py`
- Modify: `docs/design/2026-11-19-uart-link-design.md`: the 0x0102 row (line 158) and the reflashing non-goal (about lines 40-45)
- Modify: `docs/en/README.md`, `docs/ru/README.md`, `CHANGELOG.md`

**Interfaces:**
- Consumes: the register contract from Task 1. The `Link` class and `ProbeError` in `tools/link_probe.py`.

- [ ] **Step 1: `link_probe.py bootloader`.**
  - Add the subcommand and add it to the usage docstring.
  - It writes `0xB007` to `CONTROL_BASE + 2`.
  - On a `ProbeError`, it reads `air_target` (0x0C) and `heater_temp` (0x0A), prints `bootloader refused: air_target …, heater_temp … (needs target 0 and heater <= 50 °C)`, and re-raises.
  - On success, it prints `entering ROM bootloader; switch to 8E1 and sync with 0x7F`.

- [ ] **Step 2: `tools/link_flash.py`**, the AN3155 reference flasher using pyserial.
  - Usage: `python tools/link_flash.py COM5 firmware.bin [--enter] [--baud 115200]`.
  - `check_image(data)`: before anything else, refuse a file that:
    - is empty or longer than 30720 B;
    - has a first word (the stack pointer) outside 0x20000000..0x20001800;
    - has a second word (the reset vector) outside 0x08000000..0x08007800.
  - `--enter`: write 0x0102 through `link_probe.Link`, close the port, then wait 0.2 s.
  - Open the port at 8E1 and sync:
    - send `0x7F`;
    - expect `0x79`;
    - retry up to 20 times, 0.1 s apart.
  - Get (0x00): pick Extended Erase (0x44) if listed, else Erase (0x43). Print the bootloader version.
  - Get ID (0x02): print the PID. It is expected to be 0x445; warn otherwise.
  - Erase pages `0..ceil(len/1024)-1` only, never mass erase. Assert that the last page is ≤ 29.
  - Write in 256-byte chunks, padding the last chunk to a multiple of 4 with 0xFF.
  - Read everything back and compare it.
  - Go to 0x08000000.
  - Framing: each command is a byte plus its complement. Addresses are 4 bytes big-endian plus an XOR checksum. Use a 10 s timeout for the erase ACK and 1 s for everything else.
  - Exit codes: 0 on success, 1 on any NACK or timeout (print which step), 2 on bad arguments.
  - Every message names the step: sync, get, erase, write at 0x…, verify at 0x…, go.

- [ ] **Step 3: Sanity-check the tools without hardware.**
  - `python -m py_compile tools/link_flash.py tools/link_probe.py`.
  - `python tools/link_flash.py --help` and `python tools/link_probe.py --help`.
  - `check_image` must refuse a 40000-byte file of zeros, then exit with code 1 or 2, before the port is used.

- [ ] **Step 4: Docs.**
  - uart-link design doc:
    - Rewrite the 0x0102 row: `0xB007` → gate (target 0, readings valid, heater ≤ `BOOTLOADER_SAFE_TEMP` 50 °C), else 0x02; other values 0x03; allowed with a fault latched. Point to `2026-11-22-bootloader-entry-design.md`.
    - Replace the reflashing non-goal bullet with one line pointing to that doc.
  - en and ru READMEs, in the UART chapter, a short "Firmware update over the link" / "Обновление прошивки по линку" section covering:
    - the cool-down rule;
    - that a latched fault survives a reflash;
    - that the flasher must erase pages 0–29 only;
    - `tools/link_flash.py` usage;
    - that flashing a non-UART build loses the link.
  - CHANGELOG Unreleased, one bullet in the existing style: "UART build: writing 0xB007 to 0x0102 enters the ROM bootloader once the heater is at or below 50 °C and the target is 0, for firmware updates over the link; `tools/link_flash.py` is a reference flasher".

- [ ] **Step 5: Gates.** Run `pio run` and `pio test -e native`. Expected: all pass.
- [ ] **Step 6: Commit** with `feat(tools): link bootloader command and reference flasher` (code and docs in one commit).

## Bench check (owner, after merge review)

Follow the design's "Bench checks" in order. Check 1, with `link_flash.py --enter`, decides whether the Remote work can start.
