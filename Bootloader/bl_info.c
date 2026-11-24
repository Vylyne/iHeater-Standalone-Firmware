/* The link bootloader's own build record (type 3), at image offset 0xC0. */
#include "build_record.h"
#include "linkboot.h"

/* Placed at 0x080000C0 by ld/STM32F042F6_linkboot.ld. */
const BuildInfo g_bl_info __attribute__((used, section(".build_info"))) = {
    .magic = BUILD_INFO_MAGIC,
    .record_version = BUILD_INFO_VERSION,
    .record_size = sizeof(BuildInfo),
    .build_type = BUILD_TYPE_LINKBOOT,
    .protocol_version = LB_PROTO & 0x7FFFu, /* bootloader protocol 1 (register 0x00 without bit 15) */
    .fw_version = (LB_VERSION_MAJOR << 8) | LB_VERSION_MINOR,
    .fw_patch = 0,
    /* image_length, image_crc32, git_sha, flags: filled in after the build */
};
