/* Link bootloader: FLASH register glue and the CRC unit, behind LbFlash.
 *
 * Defence in depth: whatever the caller asks, flash_op() erases or programs
 * nothing outside the application area [LB_APP_BASE, LB_APP_BASE +
 * LB_APP_SIZE), so pages 0-1 (this bootloader) and pages 30-31 (NVS, the
 * latched fault) cannot be touched from here. */
#include "bl_flash.h"

#define FLASH_ERRORS (FLASH_SR_PGERR | FLASH_SR_WRPRTERR)

/* One page erase (erase true) or one half-word program at addr. Waits for
 * the end (refreshing the IWDG: a page erase takes up to 40 ms), clears the
 * status flags and locks the flash again, so it is locked on every return
 * and the unlock below always sees the key sequence from the locked state.
 * True if the hardware reports no error. */
static bool __attribute__((noinline)) flash_op(uint32_t addr, uint16_t v, bool erase)
{
    if (addr - LB_APP_BASE >= LB_APP_SIZE || (addr & 1u)) {
        return false;
    }
    FLASH->KEYR = FLASH_KEY1;
    FLASH->KEYR = FLASH_KEY2;
    if (erase) {
        FLASH->CR = FLASH_CR_PER;
        FLASH->AR = addr;
        FLASH->CR = FLASH_CR_PER | FLASH_CR_STRT;
    } else {
        FLASH->CR = FLASH_CR_PG;
        *(volatile uint16_t *)addr = v;
    }
    while (FLASH->SR & FLASH_SR_BSY) {
        bl_wdg();
    }
    uint32_t sr = FLASH->SR;
    FLASH->SR = sr;            /* write 1 to clear EOP and the error flags */
    FLASH->CR = FLASH_CR_LOCK; /* PER/PG off, locked */
    return (sr & FLASH_ERRORS) == 0u;
}

static bool __attribute__((section(".text.gap.erase_page"))) erase_page(void *ctx, uint32_t off)
{
    (void)ctx;
    const uint32_t *p = (const uint32_t *)(LB_APP_BASE + off);
    if (!flash_op((uint32_t)p, 0u, true)) {
        return false;
    }
    for (uint32_t i = 0; i < LB_PAGE / 4u; i++) { /* a page that did not erase fails here */
        if (p[i] != 0xFFFFFFFFu) {
            return false;
        }
    }
    return true;
}

static bool program_half(void *ctx, uint32_t off, uint16_t v)
{
    (void)ctx;
    volatile const uint16_t *p = (volatile const uint16_t *)(LB_APP_BASE + off);
    return flash_op((uint32_t)p, v, false) && *p == v;
}

/* zlib CRC-32 on the CRC unit: byte-reversed input, reversed output, initial
 * value 0xFFFFFFFF (CRC_INIT's reset value), final XOR. The unit's clock is
 * on only inside this call, so it is off again before a jump to the app. */
static uint32_t __attribute__((section(".text.gap.crc32_hw"))) crc32_hw(void *ctx, const uint8_t *p, uint32_t len, uint32_t zero_off)
{
    (void)ctx;
    RCC->AHBENR |= RCC_AHBENR_CRCEN;
    (void)RCC->AHBENR; /* let the clock reach the unit before CR is written */
    CRC->CR = CRC_CR_REV_OUT | CRC_CR_REV_IN_0 | CRC_CR_RESET;
    for (uint32_t i = 0; i < len; i++) {
        /* the four bytes at zero_off count as 0 (i < zero_off wraps high) */
        *(volatile uint8_t *)&CRC->DR = (i - zero_off < 4u) ? 0u : p[i];
    }
    uint32_t crc = ~CRC->DR;
    RCC->AHBENR &= ~RCC_AHBENR_CRCEN;
    return crc;
}

const LbFlash bl_flash = {
    .app = (const uint8_t *)LB_APP_BASE,
    .erase_page = erase_page,
    .program_half = program_half,
    .crc32 = crc32_hw,
    .ctx = 0,
};
