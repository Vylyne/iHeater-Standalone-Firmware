#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <unity.h>

#include "build_record.h"
#include "linkboot.h"

#define REC_OFF  BUILD_RECORD_OFFSET
#define CRC_OFF  (BUILD_RECORD_OFFSET + offsetof(BuildInfo, image_crc32))

static uint8_t app[LB_APP_SIZE];
static LbFlash fake;

static void put32(uint32_t off, uint32_t v) { memcpy(&app[off], &v, 4); }

static void seal(uint32_t len)
{
    BuildInfo bi;
    memcpy(&bi, &app[REC_OFF], sizeof bi);
    bi.image_length = len;
    bi.image_crc32 = 0;
    memcpy(&app[REC_OFF], &bi, sizeof bi);
    bi.image_crc32 = lb_crc32_sw(NULL, app, len, (uint32_t)CRC_OFF);
    memcpy(&app[REC_OFF], &bi, sizeof bi);
}

static void make_valid(void)
{
    BuildInfo bi;
    memset(app, 0xFF, sizeof app);
    memset(&bi, 0, sizeof bi);
    bi.magic = BUILD_INFO_MAGIC;
    bi.record_version = BUILD_INFO_VERSION;
    bi.record_size = sizeof bi;
    bi.build_type = BUILD_TYPE_UART_LINKBOOT;
    memcpy(&app[REC_OFF], &bi, sizeof bi);
    put32(0, LB_RAM_END);
    put32(4, LB_APP_BASE + 0x101u);
    seal(3000);
    memset(&fake, 0, sizeof fake);
    fake.app = app;
    fake.crc32 = lb_crc32_sw;
}

void setUp(void) { make_valid(); }
void tearDown(void) {}

static void patch_record(uint32_t field_off, const void *v, size_t n)
{
    memcpy(&app[REC_OFF + field_off], v, n);
    seal(3000);
}

void test_crc_matches_zlib(void)
{
    TEST_ASSERT_EQUAL_HEX32(0xCBF43926u, lb_crc32_sw(NULL, (const uint8_t *)"123456789", 9, 100));
}

void test_crc_zero_off_treats_bytes_as_zero(void)
{
    uint8_t a[8] = {1, 2, 3, 4, 5, 6, 7, 8}, b[8] = {1, 2, 0, 0, 0, 0, 7, 8};
    TEST_ASSERT_EQUAL_HEX32(lb_crc32_sw(NULL, b, 8, 100), lb_crc32_sw(NULL, a, 8, 2));
}

void test_app_ok(void) { TEST_ASSERT_EQUAL_UINT8(LB_APP_OK, lb_app_check(&fake)); }

void test_app_bad_sp(void)
{
    put32(0, 0x1FFFFFFCu);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_VECTORS, lb_app_check(&fake));
    put32(0, 0x20001804u);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_VECTORS, lb_app_check(&fake));
}

void test_app_even_or_outside_reset_vector(void)
{
    put32(4, LB_APP_BASE + 0x100u);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_VECTORS, lb_app_check(&fake));
    put32(4, LB_APP_BASE - 1u);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_VECTORS, lb_app_check(&fake));
    put32(4, LB_APP_BASE + LB_APP_SIZE + 1u);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_VECTORS, lb_app_check(&fake));
    put32(4, 0xFFFFFFFFu);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_VECTORS, lb_app_check(&fake));
}

void test_app_wrong_magic_or_type(void)
{
    uint16_t t = BUILD_TYPE_UART;
    patch_record(offsetof(BuildInfo, build_type), &t, 2);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_RECORD, lb_app_check(&fake));
    t = BUILD_TYPE_LINKBOOT;
    patch_record(offsetof(BuildInfo, build_type), &t, 2);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_RECORD, lb_app_check(&fake));
    make_valid();
    uint32_t m = 0;
    patch_record(0, &m, 4);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_RECORD, lb_app_check(&fake));
}

/* Design: the record must be version 1; a CRC-sealed image with any other
 * record version is not ours to run. */
void test_app_wrong_record_version(void)
{
    uint16_t v = 0;
    patch_record(offsetof(BuildInfo, record_version), &v, 2);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_RECORD, lb_app_check(&fake));
    v = BUILD_INFO_VERSION + 1u;
    patch_record(offsetof(BuildInfo, record_version), &v, 2);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_RECORD, lb_app_check(&fake));
    v = BUILD_INFO_VERSION;
    patch_record(offsetof(BuildInfo, record_version), &v, 2);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_OK, lb_app_check(&fake));
}

void test_app_bad_length(void)
{
    uint32_t lens[] = {0, 0xDFu, LB_APP_SIZE + 1u, 0xFFFFFFFFu};
    for (unsigned i = 0; i < sizeof lens / sizeof lens[0]; i++) {
        make_valid();
        memcpy(&app[REC_OFF + offsetof(BuildInfo, image_length)], &lens[i], 4);
        TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_LENGTH, lb_app_check(&fake));
    }
}

void test_app_length_bounds_ok(void)
{
    seal(0xE0u);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_OK, lb_app_check(&fake));
    seal(LB_APP_SIZE);
    TEST_ASSERT_EQUAL_UINT8(LB_APP_OK, lb_app_check(&fake));
}

void test_app_bad_crc(void)
{
    app[1000] ^= 1;
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_CRC, lb_app_check(&fake));
}

void test_decide_resets_after_rom_go(void)
{
    LbFlash none = {0};
    uint8_t chk = 0x55;
    uint32_t flag = LB_ENTRY_FLAG;
    TEST_ASSERT_EQUAL(LB_BOOT_RESET, lb_boot_decide(flag, ~flag, LB_CSR_SFTRSTF, 1, &none, &chk));
    TEST_ASSERT_EQUAL(LB_BOOT_RESET, lb_boot_decide(flag, ~flag, 0, 0, &none, &chk));
    TEST_ASSERT_EQUAL(LB_BOOT_RESET, lb_boot_decide(flag, ~flag, 0, 1, NULL, &chk));
    TEST_ASSERT_EQUAL_UINT8(0x55, chk);
}

void test_decide_stay_when_asked(void)
{
    uint8_t chk = 0xAA;
    uint32_t flag = LB_ENTRY_FLAG;
    TEST_ASSERT_EQUAL(LB_BOOT_STAY_ASKED,
                      lb_boot_decide(flag, ~flag, LB_CSR_SFTRSTF, 0, &fake, &chk));
    TEST_ASSERT_EQUAL_UINT8(LB_APP_OK, chk);
    /* power-on reset with a leftover flag: no entry request */
    TEST_ASSERT_EQUAL(LB_BOOT_JUMP, lb_boot_decide(flag, ~flag, 1u << 27, 0, &fake, &chk));
}

void test_decide_flag_needs_complement(void)
{
    uint8_t chk = 0;
    uint32_t flag = LB_ENTRY_FLAG;
    TEST_ASSERT_EQUAL(LB_BOOT_JUMP, lb_boot_decide(flag, flag, LB_CSR_SFTRSTF, 0, &fake, &chk));
    TEST_ASSERT_EQUAL(LB_BOOT_JUMP, lb_boot_decide(0, ~0u, LB_CSR_SFTRSTF, 0, &fake, &chk));
}

void test_decide_jump(void)
{
    uint8_t chk = 0xFF;
    TEST_ASSERT_EQUAL(LB_BOOT_JUMP, lb_boot_decide(0, 0, 1u << 26, 0, &fake, &chk));
    TEST_ASSERT_EQUAL_UINT8(LB_APP_OK, chk);
}

void test_decide_no_app(void)
{
    uint8_t chk = 0;
    app[1000] ^= 1;
    TEST_ASSERT_EQUAL(LB_BOOT_STAY_NO_APP, lb_boot_decide(0, 0, 1u << 26, 0, &fake, &chk));
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_CRC, chk);
}

void test_decide_asked_with_invalid_app_still_stays_asked(void)
{
    uint8_t chk = 0;
    uint32_t flag = LB_ENTRY_FLAG;
    app[1000] ^= 1;
    TEST_ASSERT_EQUAL(LB_BOOT_STAY_ASKED, lb_boot_decide(flag, ~flag, LB_CSR_SFTRSTF, 0, &fake, &chk));
    TEST_ASSERT_EQUAL_UINT8(LB_APP_BAD_CRC, chk);
}

void test_record_version(void)
{
    BuildInfo bi;
    memset(&bi, 0, sizeof bi);
    bi.magic = BUILD_INFO_MAGIC;
    bi.record_version = BUILD_INFO_VERSION;
    bi.build_type = BUILD_TYPE_LINKBOOT;
    bi.fw_version = 0x0100;
    TEST_ASSERT_EQUAL_HEX16(0x0100, lb_record_version((const uint8_t *)&bi));
    bi.record_version = BUILD_INFO_VERSION + 1u;
    TEST_ASSERT_EQUAL_HEX16(0, lb_record_version((const uint8_t *)&bi));
    bi.record_version = BUILD_INFO_VERSION;
    bi.build_type = BUILD_TYPE_UART_LINKBOOT;
    TEST_ASSERT_EQUAL_HEX16(0, lb_record_version((const uint8_t *)&bi));
    bi.build_type = BUILD_TYPE_LINKBOOT;
    bi.magic = 0;
    TEST_ASSERT_EQUAL_HEX16(0, lb_record_version((const uint8_t *)&bi));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_crc_matches_zlib);
    RUN_TEST(test_crc_zero_off_treats_bytes_as_zero);
    RUN_TEST(test_app_ok);
    RUN_TEST(test_app_bad_sp);
    RUN_TEST(test_app_even_or_outside_reset_vector);
    RUN_TEST(test_app_wrong_magic_or_type);
    RUN_TEST(test_app_wrong_record_version);
    RUN_TEST(test_app_bad_length);
    RUN_TEST(test_app_length_bounds_ok);
    RUN_TEST(test_app_bad_crc);
    RUN_TEST(test_decide_resets_after_rom_go);
    RUN_TEST(test_decide_stay_when_asked);
    RUN_TEST(test_decide_flag_needs_complement);
    RUN_TEST(test_decide_jump);
    RUN_TEST(test_decide_no_app);
    RUN_TEST(test_decide_asked_with_invalid_app_still_stays_asked);
    RUN_TEST(test_record_version);
    return UNITY_END();
}
