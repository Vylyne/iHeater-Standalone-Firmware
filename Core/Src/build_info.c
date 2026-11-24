#include "config.h"

#if INPUT_MODE == INPUT_MODE_UART

#include "build_info.h"
#include "link_regs.h"
#include "version.h"

/* Placed at image offset 0xC0 by the linker script. */
const BuildInfo g_build_info __attribute__((used, section(".build_info"))) = {
    .magic = BUILD_INFO_MAGIC,
    .record_version = BUILD_INFO_VERSION,
    .record_size = sizeof(BuildInfo),
    .build_type = BUILD_TYPE_UART_LINKBOOT,
    .protocol_version = PROTO_VERSION,
    .fw_version = (VERSION_MAJOR << 8) | VERSION_MINOR,
    .fw_patch = VERSION_PATCH,
    /* image_length, image_crc32, git_sha, flags: filled in after the build */
};

#endif /* INPUT_MODE == INPUT_MODE_UART */
