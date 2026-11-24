#include "linkboot.h"

uint32_t lb_crc32_sw(void *ctx, const uint8_t *p, uint32_t len, uint32_t zero_off)
{
    uint32_t crc = 0xFFFFFFFFu;
    (void)ctx;
    for (uint32_t i = 0; i < len; i++) {
        uint32_t b = (i >= zero_off && i - zero_off < 4u) ? 0u : p[i];
        crc ^= b;
        for (int k = 0; k < 8; k++)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}
