# Bootloader entry over the link (UART build) — design

Status: approved. Superseded for the update path by `2026-11-24-link-bootloader-design.md`: `0xB007` now enters the link bootloader and erases nothing. This design still describes the ROM path used to install the combined image (and build type 1 images) with `tools/link_flash.py`.

## Why

The UART build reserves holding register 0x0102 `enter_bootloader`, but writes to it are refused. Today the only way to reflash is the BOOT button, and it can't be reached without taking the enclosure apart. The owner wants the iHeater Remote to update the firmware over the link with no hands on the board.

## Goal

When the Remote writes `0xB007` to 0x0102 and the board is cool, the board enters the STM32 ROM bootloader. The Remote then flashes the application over the same two wires with the standard ST USART protocol (AN3155), and starts the new firmware with the Go command.

## Non-goals

- The Remote's flasher. This doc sets the contract it builds against. `tools/link_flash.py` is a PC reference implementation for bench tests.
- Signed or verified images, rollback, or A/B slots.
- Any change to the other four builds.

## Anti-goals

- Entering the bootloader with the element hot. The ROM bootloader can't run the fan or watch temperatures.
- A reflash that clears a latched fault. Only `FAULT_TABLE` decides what the link may clear.

## Approaches

1. **Reset, then jump to ROM early (chosen).** The board accepts the write, replies, sets a RAM flag and resets. At the top of `main()`, before the clocks or the watchdog start, it sees the flag and jumps into the ROM bootloader.
2. Jump straight from the running firmware. Not possible: once the IWDG starts, only a reset stops it. The ROM bootloader doesn't refresh it, so the board would reset about 3 s into the flash.
3. Our own bootloader in flash. No room: the image is up to 30 KB of 32 KB, and the last two pages are reserved.

## Facts this rests on (AN2606, STM32F04xxx)

- On TSSOP20, the ROM bootloader runs USART1 on pins 17/18, the same pins as the link and USB DFU. It uses 8E1 and finds the baud rate from a `0x7F` sync byte.
- System memory starts at 0x1FFFC400. With `SYSCFG_CFGR1.MEM_MODE = 01`, it is also mapped at 0x00000000. The jump reads the stack pointer and reset vector from there.
- **Empty check (found in final review).** On STM32F04x a jump from user code into the ROM goes straight back to user flash unless the first word of flash (0x08000000) is erased at the moment of the jump. So the firmware erases page 0 before it jumps. With page 0 erased and BOOT0 low, the chip also boots into the ROM after a power cycle, which makes an interrupted flash retryable over the link.
- Cortex-M0 has no VTOR. After Go, the new firmware starts with system memory still mapped at 0, so its interrupts would use the ROM's vector table. Startup must fix this.

## Design

### Register 0x0102 (write)

- `0xB007`: accepted only when all of these hold. Otherwise exception 0x02, as the uart-link spec already says.
  - The link air target is 0.
  - The air and heater readings are both valid: finite, and above `MIN_AIR_TEMP` and `MIN_TEMP`.
  - The heater reads at or below `BOOTLOADER_SAFE_TEMP`, a new 50 °C constant in `config.h`.
- Any other value: exception 0x03.
- Reads still return 0.
- **Allowed while a fault is latched** (owner's choice: no touch). The same gate applies, so a thermistor fault (0x04, 0x05) still blocks entry, because a reading is invalid.

### Where the logic lives

- A HAL-free gate function in `Lib/LinkCore/fault_policy.{c,h}`: `bool fault_bootloader_allowed(float target_c, float air_c, float heater_c)`, with native tests.
- `link_regs_write_holding` handles 0x0102 and sets a new `LinkCommands.bootloader_approved` flag. Tests go in `test_link_regs`.
- A HAL-free boot decision in `Lib/LinkCore/boot_entry.{c,h}` (normal boot, reset, or enter the ROM), from the entry flag words, `RCC->CSR` and `MEM_MODE`, with native tests (`test_boot_entry`).
- `Core/Src/link_app.c` acts on the flag, in the same shape as the clear flow:
  1. Check the gate again.
  2. Heater PWM to 0, fan off.
  3. Send the reply. `link_uart_send` returns only after TC.
  4. Set the `.noinit` entry flag (a magic word plus its complement).
  5. `NVIC_SystemReset()`.
  This works from the main loop and from the fault loop, which both call `LinkApp_Service`.

### Early boot (`LinkApp_EarlyBoot()`, the first call in `main()`, UART build only)

1. Enable the SYSCFG clock.
2. If `MEM_MODE` isn't main flash, or `RCC->CSR` shows no reset flag at all, we came back from the ROM's Go without a reset. Reset once, so every peripheral starts clean with main flash at 0. (The jump clears the reset flags just before it, so the second test works even if the ROM restores `MEM_MODE` before Go. Every real reset sets at least one flag, so this can't loop.)
3. Jump only if the entry flag is valid and `RCC->CSR` shows a software reset. Leave the reset flags for `LinkApp_Init` to read and clear later.
4. To jump:
   - Clear the flag and the `RCC->CSR` reset flags.
   - Drive PA1 (heater) and PA2 (fan) low as push-pull outputs. GPIO state carries into the ROM, so the heater pin doesn't float for the whole flash.
   - From a function that runs from RAM (`.RamFunc`, no calls into flash): erase flash page 0 (0x08000000) with direct FLASH register access, set `MEM_MODE = 01`, load MSP from 0x1FFFC400 and branch to the vector at 0x1FFFC404.
   - From the erase on, the application is gone until it is reflashed. That is the price of no-touch entry on this chip (owner's choice, 2026-11-22).
5. Otherwise, return and boot as today.

### Flasher contract (for the Remote and `tools/link_flash.py`)

1. Read the air target and write 0 only if it isn't 0 already. (While a fault is latched the board refuses every target write, but the fault loop already holds target 0.) Poll until the heater reads 50 °C or less. Write `0xB007` to 0x0102 and wait for the normal reply.
2. Switch the UART to 8E1. After about 100 ms, send `0x7F` and expect ACK `0x79`. Retry the sync for a few seconds.
3. Erase only the pages the image needs, with Extended Erase page numbers, never mass erase. Page 29 (0x08007400) is the last one allowed. Pages 30 and 31 hold NVS calibration and the latched fault, and must survive.
4. Write, then read back and verify. Never send the write-protect, read-protect or option-byte commands.
5. Write the first 256 bytes (which hold word 0) last, after everything else is written and verified: bytes 4–255 first, verified, then word 0 alone as a final 4-byte write, verified. Until then word 0 stays erased, so a power loss leaves a board that boots into the ROM.
6. Go to 0x08000000. The new firmware resets once (step 2 of early boot) and then talks Modbus again.
7. If anything fails, the board stays in the ROM with no application, heater and fan off. Retrying from step 2 is safe. After a power cycle it boots straight into the ROM (the heater pin then floats; see bench check 3). So a Remote that gets no Modbus reply at power-up should try the ROM sync and offer a reflash. After such a recovery flash the chip may keep booting the ROM until the next power cycle: on F04x the empty flag may refresh only when the option bytes load at power-on (unverified; bench check 5). If Modbus stays silent after Go but the ROM sync answers, ask the user to power-cycle the board rather than reflash again.
8. Send nothing at 8N1 after the `0xB007` reply, and never resend `0xB007` blindly: stray frames may upset the ROM's autobaud.

**Trust boundary (owner's choice: entry allowed with any fault latched).** Only the flasher's discipline protects pages 30 and 31. A flasher that mass-erases, or erases page 30 or 31, wipes the latched fault and the calibration, and the board would heat again on the next target. The Remote must never send a global erase and must refuse any page above 29. AGENTS.md records this.

### Consequences the owner should accept

- A latched fault survives a reflash: the fault page is never erased. After the flash, the board boots back into the fault loop.
- The ROM bootloader uses some RAM, which may overwrite the `.noinit` clear counter. If the magic is lost, the counter re-arms to 3, the same as after a power cycle.
- Writing `0xB007` is destructive: the application is erased before the flash starts.
- Flashing a non-UART build over the link loses the link. Getting it back needs a power cycle and then the BOOT button. The Remote should refuse an image that isn't a UART build; how it tells is left to the Remote.

## Tests (native)

- The gate: target non-zero; NaN or open readings (at or below the MIN values); the heater at 50.0 (allowed) and 50.1 (refused).
- 0x0102 writes: `0xB007` with the gate passing sets the flag. The gate failing gives 0x02. Other values give 0x03. A fault latched with the gate passing still sets the flag.

## Bench checks (owner)

1. First, with `tools/link_flash.py` from a PC through a USB-UART on the link wires: entry, the ROM stays resident after the jump (empty check), sync, page erase, write, verify, Go. Confirm the ROM really talks on pins 17/18 with TX and RX the same way round as the link. This is the main open risk.
2. NVS calibration and a latched fault both survive a reflash.
3. The heater pin stays low during the flash: no triac conduction and the element doesn't warm. Also power-cycle a board left in the ROM (page 0 erased): it must boot into the ROM, and with PA1 floating the triac must not conduct.
4. The write is refused with the heater above 50 °C, with a target set, and with a thermistor unplugged.
5. Interrupt a flash (unplug mid-write), power-cycle, and recover with `link_flash.py` without `--enter`. Note whether the firmware runs right after Go or only after another power cycle; if the latter, consider an `OBL_LAUNCH` reset in early boot as a follow-up.
6. Run `link_flash.py --enter` with a fault latched: entry must work.

## Docs

- uart-link design doc: rewrite the 0x0102 row, and replace the non-goals note on reflashing.
- en/ru READMEs: a short "Firmware update over the link" section.
- `CHANGELOG.md` Unreleased.
- `tools/link_probe.py`: a `bootloader` command.
- `tools/link_flash.py`: the new reference flasher.
