Changelog

**Unreleased**
- New build `iheater_rev1_1_uart`: Modbus RTU link (slave 1, 115200 8N1) over USART1 for an external iHeater Remote; wiring on the USB-C pins (D− = iHeater TX, D+ = iHeater RX)
- Remote sets the air target, reads state and temperatures, and can clear allow-listed faults (3 per power cycle, readings safe for 5 s)
- Link hold after 3 s of silence; 60 s later (63 s after the last frame) the target drops to 0 (not a fault)
- A remote clear is replied to only after the fault page is erased and verified; if the erase fails the reply is exception 0x04, the board stays in the fault and the clear is spent
- Bench tool `tools/link_probe.py`; see the README section "Working with iHeater Remote (UART build)"
- UART build: fault 0x01 now checks the air warm-up only: after heating starts (target 0 to a value) the air must rise 1 °C within 30 min; changing the target while heating does not restart the check; a fall of more than 5 °C below the air's peak restarts it; a chamber that levels off below target no longer faults
- UART build: writing 0xB007 to 0x0102 enters a bootloader once the heater is at or below 50 °C and the target is 0, for firmware updates over the link; the first version entered the STM32 ROM bootloader and erased the application (flash page 0), which the link bootloader below replaces; `tools/link_flash.py` is a reference flasher (cools down first)
- UART build: the image carries a 32-byte build record at 0xC0 (build type, protocol and firmware versions, commit SHA, CRC-32 of the image); the post-build step fills in the length, SHA and CRC after linking, and `tools/link_flash.py` checks it and refuses a marked image that is damaged, truncated or not a UART build before sending anything (an image without a record, such as the analog, pulse and iDryer builds, only gets a warning)
- `tools/link_flash.py` retries a refused or lost ROM bootloader exchange (up to 5 tries; after a timeout it first gets back in step with the ROM) and writes a chunk again only if it reads back blank, so a single bad byte on the line no longer stops a flash
- New build `iheater_rev1_1_linkboot`: a link bootloader in flash pages 0-1 (at most 2048 B) that speaks the same Modbus RTU as the app (slave 1, 115200 8N1), so firmware updates no longer go through the ROM bootloader; it refuses to erase or write pages 30-31, holds the heater and fan low, checks the app's CRC-32 before it starts it, and a board with no valid app stays in it until reflashed
- UART build: the app now links at 0x08000800 (build type 2, at most 28672 B) and copies its vector table to RAM; `iheater_rev1_1_uart` also writes a combined image `Firmware/iheater_rev1_1_uart_full_v<ver>.bin` (bootloader, padding, app) for the first install over the ROM path or an ST-Link; the app-only image is for updates over the link, and the bootloader itself is replaced only by DFU or ST-Link
- UART build: 0xB007 now sets a RAM flag and resets into the link bootloader without erasing anything; the app returns after 30 s unless a flash starts
- UART build: new input register 0x16 `bootloader_version` (0 when there is no link bootloader; older firmware answers exception 0x02)
- New tools `tools/linkboot_flash.py` (flashes an app image through the link bootloader) and `tools/rtu.py` (stdlib Modbus RTU master); `tools/link_flash.py` picks the path by the image's build record and refuses a combined image on a board that already has the link bootloader
- All builds: the thermistor maths uses a float-only natural log instead of newlib `logf`, which works in double and pulled in about 5.6 KB of soft double maths; readings are unchanged (within a few float ulps), and open or shorted sensors read exactly as before
- `tools/link_probe.py bootloader` reads input 0x16 first and refuses to send 0xB007 to firmware without the link bootloader (that firmware would erase its application); `--force` overrides. `link_probe.py read` shows the bootloader's own registers and input 0x16
- `tools/link_flash.py --enter` on the ROM path now refuses a board with the link bootloader for every ROM-path image, not only combined ones
- All builds: fixed a false fault 0x02 (heater not responding) the moment heating was turned back on: turning heat off left the check's start time and temperature in place, so after more than 30 min off a cold heater was compared with the old hot one and faulted at once; turning heat off (or calibration) now drops the check
- All builds: fault 0x02 no longer checks a heater more than 15 °C (`HEATER_HOT_DELTA_C`) above the air, which proves the element and its thermistor work; a heater that levels off below its setpoint at full power no longer faults, while a dead element still faults once it cools to within 15 °C of the air

**v0.5.0**
- New build `iheater_rev1_1_pulse` for pairing with the ESP-based iHeater-link module
- Chamber setpoint is received over a single GPIO line as a pulse train on the TH2 connector (PB1, EXTI); code equals air temperature in °C
- Accepted command range: `0` = off, `10` = off (agreed with iHeater-link), `45..90` = heating setpoint in °C, other values ignored
- Heater and air thermistors stay on their normal connectors (TH0/PA3 and TH1/PA0); trigger feature is disabled in the pulse build
- New dedicated mode `MODE_PULSE` with its own LED pattern (chasing light LED1→LED2→LED3 at 500 ms step); in `MODE_0` LED1 stays solid as a link-alive heartbeat and LED3 flashes ~80 ms on every accepted frame
- New fault `ERROR_LINK_LOST` (0x08): all three LEDs blink at 0.25 Hz when no pulse frames arrive within 1.5 s; device resets with heater off
- 20-second boot grace window on the pulse build: link-lost is suppressed while waiting for the very first frame from iHeater-link (slow chasing light, 1000 ms step). After 20 s without a frame the fault fires as usual.
- In the pulse build the MODE button no longer cycles modes or triggers calibration — it only clears a persisted error at startup
- Standard protections (overheat, open thermistor, heater-no-response) remain active in the pulse build
- Existing analog builds (`iheater_rev1_0`, `iheater_rev1_1`, `idryer_rev1_1`) are unchanged except for the version string

**v0.3.0**
- Trigger temperature calibration mode via button
- Long press in MODE_0 enters calibration
- Step 1: set TRIGGER_ON_TEMP (1 LED blinks 10Hz)
- Step 2: set TRIGGER_OFF_TEMP (2 LEDs blink 10Hz)
- Success indication: all 3 LEDs blink 3 times
- Short press cancels calibration and rolls back changes
- Settings saved to NVS (flash memory)

**v0.2.2**
 - Fixed temperature data source
 - comments translated to English

**v0.2.1**
- Thermistor Steinhart-Hart coefficients have been adapted from Klipper's configuration

**v0.2.0**
 - Selectable automatic activation temperature
 - Selectable automatic deactivation temperature
 - Selectable heating mode for automatic activation

**v0.1.3**
 - Correction of PID controller
 - Fix ERROR_OVERHEAT_HEATER error
 - General fixes to improve stability
 - Air temperature fluctuations +-0.5C


**v0.1.0 - Initial Public Draft**

- Basic standalone firmware structure for iHeater

- Temperature mode control

- Temperature mode indication using 3 LEDs

- Dual thermistor support (air + heater)

- Basic error detection and reset logic

- Default config: Generic 3950 thermistor

- The firmware is ready for initial testing