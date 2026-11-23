#ifndef BUILD_INFO_H
#define BUILD_INFO_H

#include <stddef.h>
#include <stdint.h>
#include "config.h"

#define BUILD_INFO_MAGIC   0x57464869u /* "iHFW", little-endian */
#define BUILD_INFO_VERSION 1u
#define BUILD_TYPE_UART    1u

/* Fixed 32-byte record at image offset 0xC0 of the UART build. The post-build
 * step fills image_length, image_crc32, git_sha and flags. */
typedef struct {
    uint32_t magic;
    uint16_t record_version, record_size, build_type, protocol_version, fw_version, fw_patch;
    uint32_t image_length, image_crc32, git_sha;
    uint16_t flags, reserved;
} BuildInfo;

_Static_assert(sizeof(BuildInfo) == 32, "BuildInfo must be 32 bytes");
_Static_assert(offsetof(BuildInfo, magic) == 0x00, "magic offset");
_Static_assert(offsetof(BuildInfo, record_version) == 0x04, "record_version offset");
_Static_assert(offsetof(BuildInfo, record_size) == 0x06, "record_size offset");
_Static_assert(offsetof(BuildInfo, build_type) == 0x08, "build_type offset");
_Static_assert(offsetof(BuildInfo, protocol_version) == 0x0A, "protocol_version offset");
_Static_assert(offsetof(BuildInfo, fw_version) == 0x0C, "fw_version offset");
_Static_assert(offsetof(BuildInfo, fw_patch) == 0x0E, "fw_patch offset");
_Static_assert(offsetof(BuildInfo, image_length) == 0x10, "image_length offset");
_Static_assert(offsetof(BuildInfo, image_crc32) == 0x14, "image_crc32 offset");
_Static_assert(offsetof(BuildInfo, git_sha) == 0x18, "git_sha offset");
_Static_assert(offsetof(BuildInfo, flags) == 0x1C, "flags offset");
_Static_assert(offsetof(BuildInfo, reserved) == 0x1E, "reserved offset");

#if INPUT_MODE == INPUT_MODE_UART
extern const BuildInfo g_build_info;
#endif

#endif /* BUILD_INFO_H */
