/*
 * Link bootloader for the iHeater UART build: STM32F042F6, flash pages 0-1.
 * Used by the iheater_rev1_1_linkboot env only. See
 * docs/design/2026-11-24-link-bootloader-design.md ("Memory map", "Build").
 *
 * Flash: four vectors at 0x08000000, code may fill the gap up to 0xC0, the
 * build record at 0xC0-0xDF, the rest of the code after it; 2048 B in all.
 *
 * RAM: 0x20000000-0x200000BF is the app's vector table copy and
 * 0x200000C0-0x200000FF the handoff block (the entry flag and the app's
 * .noinit words). The bootloader never writes there except to clear the two
 * entry flag words (0x200000C0, 0x200000C4), so its own RAM starts at
 * 0x20000100.
 *
 * There is no C start-up code (no .data copy, no .bss clear), so the image
 * must have neither: all state lives on the stack. The asserts below hold
 * that.
 */

ENTRY(Reset_Handler)

MEMORY
{
  FLASH   (rx)  : ORIGIN = 0x08000000, LENGTH = 2K
  VECTRAM (rw)  : ORIGIN = 0x20000000, LENGTH = 192  /* app's vector copy: not ours */
  HANDOFF (rw)  : ORIGIN = 0x200000C0, LENGTH = 64   /* entry flag + app .noinit */
  RAM     (xrw) : ORIGIN = 0x20000100, LENGTH = 6K - 256
}

/* Top of the stack: end of RAM. */
_estack = ORIGIN(RAM) + LENGTH(RAM);

SECTIONS
{
  /* Vectors, then small functions in the gap (section .text.gap), padded
   * with 0xFF up to the build record. Too much in the gap fails the link
   * ("cannot move location counter backwards"). */
  .isr_vector :
  {
    KEEP(*(.isr_vector))
    __vectors_end = .;
    *(.text.gap .text.gap.*)
    . = 0xC0;
  } >FLASH =0xFFFFFFFF

  /* Build record: fixed at image offset 0xC0, 32 bytes. The post-build step
   * patches it in the .elf by name, so it stays its own output section. */
  .build_info :
  {
    KEEP(*(.build_info))
  } >FLASH

  .text :
  {
    . = ALIGN(4);
    *(.text .text.*)
    *(.rodata .rodata.*)
    . = ALIGN(4);
  } >FLASH

  ASSERT(. <= 0x08000800, "link bootloader: image is over 2048 bytes")

  /* No start-up code copies or clears these: both must stay empty. */
  .data :
  {
    *(.data .data.*)
  } >RAM AT> FLASH

  .bss (NOLOAD) :
  {
    *(.bss .bss.* COMMON)
  } >RAM

  ASSERT(__vectors_end == ORIGIN(FLASH) + 16, "link bootloader: four vectors expected")
  ASSERT(ADDR(.build_info) == ORIGIN(FLASH) + 0xC0, "build_info must start at image offset 0xC0")
  ASSERT(SIZEOF(.build_info) == 32, "build_info must be 32 bytes")
  ASSERT(SIZEOF(.data) == 0, "link bootloader: no initialised data (no start-up copy)")
  ASSERT(SIZEOF(.bss) == 0, "link bootloader: no .bss (no start-up clear); keep state on the stack")
  ASSERT(ORIGIN(HANDOFF) == 0x200000C0 && ORIGIN(RAM) == 0x20000100, "RAM map changed")

  /* No unwinding in a bootloader. */
  /DISCARD/ :
  {
    *(.ARM.exidx* .ARM.extab*)
  }

  .ARM.attributes 0 : { *(.ARM.attributes) }
}
