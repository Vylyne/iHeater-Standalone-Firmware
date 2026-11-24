#ifndef LINKBOOT_H
#define LINKBOOT_H

/* HAL-free logic of the link bootloader: boot decision and application check. */
#include <stdbool.h>
#include <stddef.h>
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

/* fw_version of a link bootloader record (magic, record version 1, build
 * type 3) at rec, or 0 if it is not one. */
uint16_t lb_record_version(const uint8_t *rec);

/* ---- Modbus session (lb_session.c) ---- */

enum { LB_WHY_ASKED = 1, LB_WHY_NO_APP = 2 };
enum { LB_ST_WAIT_APP = 1, LB_ST_WAIT_NO_APP = 2, LB_ST_ERASED = 3, LB_ST_WRITING = 4 };
enum {
    LB_ERR_NONE = 0,
    LB_ERR_ERASE = 1,
    LB_ERR_RANGE = 2,
    LB_ERR_NOT_BLANK = 3,
    LB_ERR_PROGRAM = 4,
    LB_ERR_BOOT = 5
};

#define LB_REG_CMD         0x0300u
#define LB_REG_CHUNK       0x0310u
#define LB_CHUNK_REGS      65u
#define LB_MAX_CHUNK_INDEX 223u
#define LB_INPUT_REGS      0x20u
#define LB_TIMEOUT_MS      30000u

typedef struct {
    const LbFlash *f;
    uint8_t why, state, app_check, last_error;
    uint16_t chunks;
    uint32_t timeout_ms; /* time left before the timeout back to the app; 0 = not running */
    bool reset_now;
} LinkBoot;

void lb_init(LinkBoot *b, const LbFlash *f, uint8_t why, uint8_t app_check);

/* -1: no reply (not ours); else the reply length. resp needs cap >= 69. */
int lb_handle_frame(LinkBoot *b, const uint8_t *req, size_t n, uint8_t *resp, size_t cap);

void lb_tick(LinkBoot *b, uint32_t elapsed_ms);
bool lb_reset_requested(const LinkBoot *b);

#endif /* LINKBOOT_H */
