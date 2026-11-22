#ifndef BOOT_ENTRY_H
#define BOOT_ENTRY_H

#include <stdint.h>

#define BOOT_ENTRY_FLAG      0x524F4D21UL  /* "ROM!" */
#define BOOT_CSR_RESET_FLAGS 0xFE000000UL  /* RCC_CSR bits 25..31: OBL, PIN, POR, SFT, IWDG, WWDG, LPWR */
#define BOOT_CSR_SFTRSTF     (1UL << 28)

typedef enum { BOOT_NORMAL = 0, BOOT_RESET = 1, BOOT_ENTER_ROM = 2 } BootDecision;

/* Decide what early startup does. Rules, in order:
 * 1. mem_mode != 0 (system memory mapped at 0): BOOT_RESET.
 * 2. no reset flags set in rcc_csr (flags already cleared): BOOT_RESET.
 * 3. flag and its complement are intact and the reset was a software reset:
 *    BOOT_ENTER_ROM.
 * 4. otherwise BOOT_NORMAL. */
BootDecision boot_entry_decide(uint32_t flag, uint32_t flag_inv, uint32_t rcc_csr, uint32_t mem_mode);

#endif
