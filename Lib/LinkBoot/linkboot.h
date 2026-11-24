#ifndef LINKBOOT_H
#define LINKBOOT_H

/* HAL-free logic of the link bootloader: boot decision and application check. */
#include <stdbool.h>
#include <stdint.h>

#define LB_APP_BASE        0x08000800u
#define LB_APP_SIZE        28672u
#define LB_PAGE            1024u
#define LB_CHUNK           128u
#define LB_RAM_BASE        0x20000000u
#define LB_RAM_END         0x20001800u
#define LB_ENTRY_FLAG_ADDR 0x200000C0u
#define LB_ENTRY_FLAG      0xB007B007u
#define LB_VERSION_MAJOR   1
#define LB_VERSION_MINOR   0
#define LB_PROTO           0x8001u
#define LB_CSR_RESET_FLAGS 0xFE000000u
#define LB_CSR_SFTRSTF     (1u << 28)

/* Flash access seam. Offsets are from LB_APP_BASE. */
typedef struct {
    const uint8_t *app; /* the application area as the CPU sees it */
    bool (*erase_page)(void *ctx, uint32_t off); /* off: multiple of LB_PAGE, < LB_APP_SIZE */
    bool (*program_half)(void *ctx, uint32_t off, uint16_t v); /* true only if it reads back as v */
    /* zlib CRC-32 of p[0..len) with the four bytes at zero_off taken as 0 */
    uint32_t (*crc32)(void *ctx, const uint8_t *p, uint32_t len, uint32_t zero_off);
    void *ctx;
} LbFlash;

enum {
    LB_APP_OK = 0,
    LB_APP_BAD_VECTORS = 1,
    LB_APP_BAD_RECORD = 2,
    LB_APP_BAD_LENGTH = 3,
    LB_APP_BAD_CRC = 4
};

uint8_t lb_app_check(const LbFlash *f);

typedef enum { LB_BOOT_RESET, LB_BOOT_JUMP, LB_BOOT_STAY_ASKED, LB_BOOT_STAY_NO_APP } LbBoot;

/* Does not touch f unless a reset flag is set and mem_mode is 0.
 * *app_check is written whenever the application check ran. */
LbBoot lb_boot_decide(uint32_t flag, uint32_t flag_inv, uint32_t rcc_csr, uint32_t mem_mode,
                      const LbFlash *f, uint8_t *app_check);

/* Bitwise zlib CRC-32 (tests, and the fallback when no hardware unit is used). */
uint32_t lb_crc32_sw(void *ctx, const uint8_t *p, uint32_t len, uint32_t zero_off);

/* fw_version of a link bootloader record at rec, or 0 if it is not one. */
uint16_t lb_record_version(const uint8_t *rec);

#endif /* LINKBOOT_H */
