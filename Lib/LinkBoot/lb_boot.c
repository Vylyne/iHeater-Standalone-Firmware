#include <stddef.h>
#include <string.h>

#include "build_record.h"
#include "linkboot.h"

#define MIN_IMAGE_LEN (BUILD_RECORD_OFFSET + (uint32_t)sizeof(BuildInfo))

static uint32_t rd32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

uint8_t lb_app_check(const LbFlash *f)
{
    BuildInfo bi;
    uint32_t sp = rd32(f->app);
    uint32_t rv = rd32(f->app + 4);

    if (sp < LB_RAM_BASE || sp > LB_RAM_END)
        return LB_APP_BAD_VECTORS;
    if (!(rv & 1u) || (rv & ~1u) < LB_APP_BASE || (rv & ~1u) >= LB_APP_BASE + LB_APP_SIZE)
        return LB_APP_BAD_VECTORS;

    memcpy(&bi, f->app + BUILD_RECORD_OFFSET, sizeof bi); /* byte copy: flash may be unaligned for the struct */
    if (bi.magic != BUILD_INFO_MAGIC || bi.record_version != BUILD_INFO_VERSION ||
        bi.build_type != BUILD_TYPE_UART_LINKBOOT)
        return LB_APP_BAD_RECORD;
    if (bi.image_length < MIN_IMAGE_LEN || bi.image_length > LB_APP_SIZE)
        return LB_APP_BAD_LENGTH;
    if (f->crc32(f->ctx, f->app, bi.image_length,
                 BUILD_RECORD_OFFSET + (uint32_t)offsetof(BuildInfo, image_crc32)) != bi.image_crc32)
        return LB_APP_BAD_CRC;
    return LB_APP_OK;
}

LbBoot lb_boot_decide(uint32_t flag, uint32_t flag_inv, uint32_t rcc_csr, uint32_t mem_mode,
                      const LbFlash *f, uint8_t *app_check)
{
    uint8_t chk;

    if (mem_mode != 0u)
        return LB_BOOT_RESET;
    if ((rcc_csr & LB_CSR_RESET_FLAGS) == 0u)
        return LB_BOOT_RESET;

    chk = lb_app_check(f);
    *app_check = chk;
    if (flag == LB_ENTRY_FLAG && flag_inv == ~flag && (rcc_csr & LB_CSR_SFTRSTF))
        return LB_BOOT_STAY_ASKED;
    return chk == LB_APP_OK ? LB_BOOT_JUMP : LB_BOOT_STAY_NO_APP;
}

uint16_t lb_record_version(const uint8_t *rec)
{
    BuildInfo bi;

    memcpy(&bi, rec, sizeof bi);
    if (bi.magic != BUILD_INFO_MAGIC || bi.record_version != BUILD_INFO_VERSION ||
        bi.build_type != BUILD_TYPE_LINKBOOT)
        return 0;
    return bi.fw_version;
}
