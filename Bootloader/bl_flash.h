#ifndef BL_FLASH_H
#define BL_FLASH_H

/* Link bootloader glue shared by bl_main.c and bl_flash.c. */
#include "linkboot.h"
#include "stm32f0xx.h"

/* Flash access for Lib/LinkBoot: the application area only, CRC unit for the
 * CRC-32. Lives in .rodata (no initialised data in this image). */
extern const LbFlash bl_flash;

/* Refresh the IWDG. Harmless before it is started (the jump path). */
static inline void bl_wdg(void) { IWDG->KR = 0xAAAAu; }

#endif /* BL_FLASH_H */
