#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <unity.h>

#include "build_record.h"
#include "linkboot.h"
#include "modbus_rtu.h"

#define CRC_OFF (BUILD_RECORD_OFFSET + offsetof(BuildInfo, image_crc32))

/* ---- fake flash: a host buffer that refuses to program over non-0xFFFF ---- */

static uint8_t mem[LB_APP_SIZE];
static LbFlash fake;
static LinkBoot lb;
static unsigned erases, programs;
static uint32_t erase_log[64];
static int fail_page;     /* offset of the page that fails to erase, -1 = none */
static int fail_prog;     /* offset of the half-word that fails to program, -1 = none */
static bool out_of_range; /* something outside the application area was touched */

static bool f_erase(void *ctx, uint32_t off)
{
    (void)ctx;
    if (off % LB_PAGE != 0 || off >= LB_APP_SIZE) {
        out_of_range = true;
        return false;
    }
    if (erases < 64) {
        erase_log[erases] = off;
    }
    erases++;
    if ((int)off == fail_page) {
        return false;
    }
    memset(&mem[off], 0xFF, LB_PAGE);
    return true;
}

static bool f_prog(void *ctx, uint32_t off, uint16_t v)
{
    (void)ctx;
    if (off % 2 != 0 || off + 2 > LB_APP_SIZE) {
        out_of_range = true;
        return false;
    }
    programs++;
    if ((int)off == fail_prog) {
        return false;
    }
    if (mem[off] != 0xFF || mem[off + 1] != 0xFF) {
        return false; /* PGERR */
    }
    mem[off] = (uint8_t)v;
    mem[off + 1] = (uint8_t)(v >> 8);
    return true;
}

static void new_session(uint8_t why, uint8_t chk)
{
    memset(&fake, 0, sizeof fake);
    fake.app = mem;
    fake.erase_page = f_erase;
    fake.program_half = f_prog;
    fake.crc32 = lb_crc32_sw;
    lb_init(&lb, &fake, why, chk);
}

void setUp(void)
{
    memset(mem, 0xFF, sizeof mem);
    erases = programs = 0;
    fail_page = fail_prog = -1;
    out_of_range = false;
    new_session(LB_WHY_ASKED, LB_APP_OK);
}
void tearDown(void) { TEST_ASSERT_FALSE(out_of_range); }

/* ---- frame helpers ---- */

static size_t seal(uint8_t *f, size_t body)
{
    uint16_t c = modbus_crc16(f, body);
    f[body] = (uint8_t)c;
    f[body + 1] = (uint8_t)(c >> 8);
    return body + 2;
}

static uint8_t rsp[80];

static int send(const uint8_t *f, size_t n) { return lb_handle_frame(&lb, f, n, rsp, sizeof rsp); }

static int fc04(uint16_t addr, uint16_t cnt)
{
    uint8_t f[8] = {1, 4, (uint8_t)(addr >> 8), (uint8_t)addr, (uint8_t)(cnt >> 8), (uint8_t)cnt};
    return send(f, seal(f, 6));
}

static uint16_t reg(uint16_t addr)
{
    TEST_ASSERT_EQUAL(7, fc04(addr, 1));
    return (uint16_t)(rsp[3] << 8 | rsp[4]);
}

static int fc06(uint16_t addr, uint16_t val)
{
    uint8_t f[8] = {1, 6, (uint8_t)(addr >> 8), (uint8_t)addr, (uint8_t)(val >> 8), (uint8_t)val};
    return send(f, seal(f, 6));
}

static int cmd(uint16_t v) { return fc06(LB_REG_CMD, v); }

static size_t chunk_frame(uint8_t *f, uint16_t idx, const uint8_t *data)
{
    f[0] = 1;
    f[1] = 0x10;
    f[2] = LB_REG_CHUNK >> 8;
    f[3] = (uint8_t)LB_REG_CHUNK;
    f[4] = 0;
    f[5] = LB_CHUNK_REGS;
    f[6] = 130;
    f[7] = (uint8_t)(idx >> 8);
    f[8] = (uint8_t)idx;
    memcpy(&f[9], data, 128);
    return seal(f, 137);
}

static int chunk(uint16_t idx, const uint8_t *data)
{
    uint8_t f[139];
    return send(f, chunk_frame(f, idx, data));
}

static void assert_exception(int r, uint8_t fc, uint8_t code)
{
    TEST_ASSERT_EQUAL(5, r);
    TEST_ASSERT_EQUAL_HEX8(fc | 0x80, rsp[1]);
    TEST_ASSERT_EQUAL_HEX8(code, rsp[2]);
}

static void pattern(uint8_t *d, uint8_t seed)
{
    for (int i = 0; i < 128; i++) {
        d[i] = (uint8_t)(seed + i * 7);
    }
}

/* record, vectors and CRC for an image of len bytes in img (already holding its content) */
static void seal_image(uint8_t *img, uint32_t len)
{
    BuildInfo bi;
    memset(&bi, 0, sizeof bi);
    bi.magic = BUILD_INFO_MAGIC;
    bi.record_version = BUILD_INFO_VERSION;
    bi.record_size = sizeof bi;
    bi.build_type = BUILD_TYPE_UART_LINKBOOT;
    bi.image_length = len;
    uint32_t sp = LB_RAM_END, rv = LB_APP_BASE + 0x101u;
    memcpy(&img[0], &sp, 4);
    memcpy(&img[4], &rv, 4);
    memcpy(&img[BUILD_RECORD_OFFSET], &bi, sizeof bi);
    bi.image_crc32 = lb_crc32_sw(NULL, img, len, (uint32_t)CRC_OFF);
    memcpy(&img[BUILD_RECORD_OFFSET], &bi, sizeof bi);
}

/* ---- reads ---- */

void test_read_status_regs(void)
{
    TEST_ASSERT_EQUAL(69, fc04(0, 32));
    TEST_ASSERT_EQUAL_HEX8(1, rsp[0]);
    TEST_ASSERT_EQUAL_HEX8(4, rsp[1]);
    TEST_ASSERT_EQUAL_HEX8(64, rsp[2]);
    TEST_ASSERT_TRUE(modbus_frame_is_ours(rsp, 69));
    TEST_ASSERT_EQUAL_HEX16(0x8001, reg(0));
    TEST_ASSERT_EQUAL_HEX16(0x0100, reg(1));
    TEST_ASSERT_EQUAL_UINT16(LB_ST_WAIT_APP, reg(2));
    TEST_ASSERT_EQUAL_UINT16(LB_WHY_ASKED, reg(3));
    TEST_ASSERT_EQUAL_UINT16(LB_APP_OK, reg(4));
    TEST_ASSERT_EQUAL_UINT16(0, reg(5));
    TEST_ASSERT_EQUAL_UINT16(30, reg(6));
    TEST_ASSERT_EQUAL_UINT16(0, reg(7));

    new_session(LB_WHY_NO_APP, LB_APP_BAD_CRC);
    TEST_ASSERT_EQUAL_UINT16(LB_ST_WAIT_NO_APP, reg(2));
    TEST_ASSERT_EQUAL_UINT16(LB_WHY_NO_APP, reg(3));
    TEST_ASSERT_EQUAL_UINT16(LB_APP_BAD_CRC, reg(4));
    TEST_ASSERT_EQUAL_UINT16(0, reg(6));
}

void test_timeout_s_rounds_up(void)
{
    lb_tick(&lb, 1);
    TEST_ASSERT_EQUAL_UINT16(30, reg(6));
    lb_tick(&lb, 28999);
    TEST_ASSERT_EQUAL_UINT16(1, reg(6));
}

/* Counted in whole seconds, not divided: check the edges of a second. */
void test_timeout_s_second_edges(void)
{
    lb_tick(&lb, 28999); /* 1001 ms left */
    TEST_ASSERT_EQUAL_UINT16(2, reg(6));
    lb_tick(&lb, 1); /* 1000 */
    TEST_ASSERT_EQUAL_UINT16(1, reg(6));
    lb_tick(&lb, 999); /* 1 */
    TEST_ASSERT_EQUAL_UINT16(1, reg(6));
}

void test_read_past_0x1f_refused(void)
{
    assert_exception(fc04(0x1F, 2), 4, 2);
    assert_exception(fc04(0x20, 1), 4, 2);
    assert_exception(fc04(0, 33), 4, 2);
    assert_exception(fc04(0, 0), 4, 2);
    TEST_ASSERT_EQUAL(7, fc04(0x1F, 1));
}

void test_unused_regs_read_zero(void)
{
    TEST_ASSERT_EQUAL(69, fc04(0, 32));
    for (int i = 8; i < 32; i++) {
        TEST_ASSERT_EQUAL_HEX8(0, rsp[3 + 2 * i]);
        TEST_ASSERT_EQUAL_HEX8(0, rsp[4 + 2 * i]);
    }
}

void test_bad_crc_and_other_slave_silent(void)
{
    uint8_t f[8] = {1, 4, 0, 0, 0, 1};
    size_t n = seal(f, 6);
    f[7] ^= 1;
    TEST_ASSERT_EQUAL(-1, send(f, n));
    uint8_t g[8] = {2, 4, 0, 0, 0, 1};
    n = seal(g, 6);
    TEST_ASSERT_EQUAL(-1, send(g, n));
    TEST_ASSERT_EQUAL(-1, send(g, 3));
    uint8_t h[8] = {1, 0x84, 0, 0, 0, 1};
    n = seal(h, 6);
    TEST_ASSERT_EQUAL(-1, send(h, n));
}

void test_unknown_function(void)
{
    uint8_t f[8] = {1, 3, 0, 0, 0, 1};
    assert_exception(send(f, seal(f, 6)), 3, 1);
    uint8_t g[8] = {1, 0x11, 0, 0, 0, 0};
    assert_exception(send(g, seal(g, 6)), 0x11, 1);
}

void test_fc06_rules(void)
{
    assert_exception(fc06(0x0301, 1), 6, 2);
    assert_exception(fc06(0x0000, 1), 6, 2);
    assert_exception(fc06(LB_REG_CMD, 0), 6, 3);
    assert_exception(fc06(LB_REG_CMD, 3), 6, 3);
    TEST_ASSERT_EQUAL_UINT(0, erases);
}

void test_read_and_write_length_rules(void)
{
    /* FC04/FC06: address and count first, then length */
    uint8_t f[10] = {1, 4, 0, 0, 0, 1};
    assert_exception(send(f, seal(f, 8)), 4, 3); /* good address, 10 bytes */
    uint8_t g[10] = {1, 4, 0, 0x30, 0, 1};
    assert_exception(send(g, seal(g, 8)), 4, 2); /* bad address wins */
    uint8_t h[10] = {1, 6, 3, 0, 0, 1};
    assert_exception(send(h, seal(h, 8)), 6, 3);
    uint8_t k[6] = {1, 4, 0, 0};
    assert_exception(send(k, seal(k, 4)), 4, 3); /* too short to carry address and count */
    TEST_ASSERT_EQUAL_UINT(0, erases);
}

/* ---- erase ---- */

void test_erase_all_pages_in_order(void)
{
    memset(mem, 0, sizeof mem);
    TEST_ASSERT_EQUAL(8, cmd(1));
    TEST_ASSERT_EQUAL_HEX8(6, rsp[1]);
    TEST_ASSERT_TRUE(modbus_frame_is_ours(rsp, 8));
    TEST_ASSERT_EQUAL_UINT(28, erases);
    for (uint32_t i = 0; i < 28; i++) {
        TEST_ASSERT_EQUAL_UINT32(i * LB_PAGE, erase_log[i]);
    }
    TEST_ASSERT_EQUAL_UINT16(LB_ST_ERASED, reg(2));
    TEST_ASSERT_EQUAL_UINT16(0, reg(5));
    TEST_ASSERT_EQUAL_UINT16(0, reg(6));
    TEST_ASSERT_EQUAL_UINT16(0, reg(7));
}

void test_erase_failure_stops(void)
{
    fail_page = 5 * LB_PAGE;
    assert_exception(cmd(1), 6, 4);
    TEST_ASSERT_EQUAL_UINT(6, erases);
    TEST_ASSERT_EQUAL_UINT16(LB_ERR_ERASE, reg(5));
    TEST_ASSERT_EQUAL_UINT16(LB_ST_WAIT_APP, reg(2));
}

void test_erase_failure_stops_timeout(void)
{
    fail_page = 0;
    assert_exception(cmd(1), 6, 4);
    TEST_ASSERT_EQUAL_UINT16(0, reg(6));
    lb_tick(&lb, 60000);
    TEST_ASSERT_FALSE(lb_reset_requested(&lb));
}

void test_erase_clears_last_error(void)
{
    fail_page = 0;
    cmd(1);
    fail_page = -1;
    TEST_ASSERT_EQUAL(8, cmd(1));
    TEST_ASSERT_EQUAL_UINT16(0, reg(5));
}

/* ---- chunks ---- */

void test_chunk_written(void)
{
    uint8_t d[128];
    pattern(d, 3);
    TEST_ASSERT_EQUAL(8, chunk(2, d));
    TEST_ASSERT_EQUAL_HEX8(0x10, rsp[1]);
    TEST_ASSERT_EQUAL_HEX8(LB_REG_CHUNK >> 8, rsp[2]);
    TEST_ASSERT_EQUAL_HEX8(LB_REG_CHUNK & 0xFF, rsp[3]);
    TEST_ASSERT_EQUAL_HEX8(0, rsp[4]);
    TEST_ASSERT_EQUAL_HEX8(65, rsp[5]);
    TEST_ASSERT_TRUE(modbus_frame_is_ours(rsp, 8));
    TEST_ASSERT_EQUAL_MEMORY(d, &mem[256], 128);
    TEST_ASSERT_EQUAL_UINT8(0xFF, mem[255]);
    TEST_ASSERT_EQUAL_UINT8(0xFF, mem[384]);
    TEST_ASSERT_EQUAL_UINT16(1, reg(7));
    TEST_ASSERT_EQUAL_UINT16(LB_ST_WRITING, reg(2));
    TEST_ASSERT_EQUAL_UINT16(30, reg(6)); /* a chunk alone does not stop the timeout */
}

void test_chunk_resend_is_idempotent(void)
{
    uint8_t d[128];
    pattern(d, 9);
    TEST_ASSERT_EQUAL(8, chunk(0, d));
    unsigned p = programs;
    TEST_ASSERT_EQUAL(8, chunk(0, d));
    TEST_ASSERT_EQUAL_UINT(p, programs);
    TEST_ASSERT_EQUAL_UINT16(0, reg(5));
}

void test_chunk_all_ff_programs_nothing(void)
{
    uint8_t d[128];
    memset(d, 0xFF, sizeof d);
    TEST_ASSERT_EQUAL(8, chunk(1, d));
    TEST_ASSERT_EQUAL_UINT(0, programs);
}

void test_chunk_conflict(void)
{
    uint8_t d[128], e[128];
    pattern(d, 1);
    pattern(e, 2);
    TEST_ASSERT_EQUAL(8, chunk(4, d));
    assert_exception(chunk(4, e), 0x10, 4);
    TEST_ASSERT_EQUAL_UINT16(LB_ERR_NOT_BLANK, reg(5));
    TEST_ASSERT_EQUAL_MEMORY(d, &mem[512], 128);
}

void test_chunk_program_failure(void)
{
    uint8_t d[128];
    pattern(d, 1);
    fail_prog = 2 * 128 + 10;
    assert_exception(chunk(2, d), 0x10, 4);
    TEST_ASSERT_EQUAL_UINT16(LB_ERR_PROGRAM, reg(5));
    TEST_ASSERT_EQUAL_UINT16(0, reg(7));
}

void test_chunk_index_223_ok_224_refused(void)
{
    uint8_t d[128];
    pattern(d, 5);
    TEST_ASSERT_EQUAL(8, chunk(223, d));
    TEST_ASSERT_EQUAL_MEMORY(d, &mem[223 * 128], 128);
    unsigned p = programs;
    assert_exception(chunk(224, d), 0x10, 4);
    TEST_ASSERT_EQUAL_UINT16(LB_ERR_RANGE, reg(5));
    assert_exception(chunk(0xFFFF, d), 0x10, 4);
    TEST_ASSERT_EQUAL_UINT(p, programs);
}

void test_short_last_chunk_padded(void)
{
    static uint8_t img[3072];
    memset(img, 0xFF, sizeof img);
    for (int i = 8; i < 3000; i++) {
        if (i < 0xC0 || i >= 0xE0) {
            img[i] = (uint8_t)(i * 31);
        }
    }
    seal_image(img, 3000);

    TEST_ASSERT_EQUAL(8, cmd(1));
    for (uint16_t i = 0; i < 24; i++) {
        TEST_ASSERT_EQUAL(8, chunk(i, &img[i * 128]));
    }
    TEST_ASSERT_EQUAL_UINT16(24, reg(7));
    TEST_ASSERT_EQUAL_MEMORY(img, mem, 3072);
    TEST_ASSERT_EQUAL(8, cmd(2));
    TEST_ASSERT_TRUE(lb_reset_requested(&lb));
}

void test_chunk_wrong_count_or_address(void)
{
    uint8_t d[128], f[139];
    pattern(d, 1);
    size_t n = chunk_frame(f, 0, d);
    TEST_ASSERT_EQUAL(139, n);

    f[3] = 0x11; /* address */
    assert_exception(send(f, seal(f, 137)), 0x10, 2);
    f[3] = 0x10;
    f[5] = 64; /* count */
    assert_exception(send(f, seal(f, 137)), 0x10, 2);
    f[5] = 65;
    f[4] = 1;
    assert_exception(send(f, seal(f, 137)), 0x10, 2);
    f[4] = 0;
    f[6] = 128; /* byte count */
    assert_exception(send(f, seal(f, 137)), 0x10, 3);
    f[6] = 130;
    /* frame shorter or longer than the byte count says */
    assert_exception(send(f, seal(f, 136)), 0x10, 3);
    assert_exception(send(f, seal(f, 138)), 0x10, 3);
    /* address wrong and length wrong: address wins */
    f[3] = 0x11;
    assert_exception(send(f, seal(f, 136)), 0x10, 2);
    /* too short to carry the header */
    uint8_t s[8] = {1, 0x10, 3, 0x10, 0, 65};
    assert_exception(send(s, seal(s, 6)), 0x10, 3);
    TEST_ASSERT_EQUAL_UINT(0, programs);
}

/* ---- boot ---- */

void test_boot_valid_requests_reset(void)
{
    seal_image(mem, 3000);
    TEST_ASSERT_FALSE(lb_reset_requested(&lb));
    TEST_ASSERT_EQUAL(8, cmd(2));
    TEST_ASSERT_EQUAL_HEX8(6, rsp[1]);
    TEST_ASSERT_TRUE(modbus_frame_is_ours(rsp, 8));
    TEST_ASSERT_TRUE(lb_reset_requested(&lb));
}

void test_boot_invalid_refused(void)
{
    assert_exception(cmd(2), 6, 4);
    TEST_ASSERT_FALSE(lb_reset_requested(&lb));
    TEST_ASSERT_EQUAL_UINT16(LB_APP_BAD_VECTORS, reg(4));
    TEST_ASSERT_EQUAL_UINT16(LB_ERR_BOOT, reg(5));
}

/* ---- timeout ---- */

void test_timeout_only_when_asked_with_app(void)
{
    lb_tick(&lb, 29999);
    TEST_ASSERT_FALSE(lb_reset_requested(&lb));
    lb_tick(&lb, 1);
    TEST_ASSERT_TRUE(lb_reset_requested(&lb));
    TEST_ASSERT_EQUAL_UINT16(0, reg(6));

    new_session(LB_WHY_NO_APP, LB_APP_BAD_CRC);
    lb_tick(&lb, 100000);
    lb_tick(&lb, 100000);
    TEST_ASSERT_FALSE(lb_reset_requested(&lb));

    new_session(LB_WHY_ASKED, LB_APP_BAD_CRC); /* asked, but nothing to go back to */
    lb_tick(&lb, 100000);
    TEST_ASSERT_FALSE(lb_reset_requested(&lb));
}

void test_timeout_stops_after_erase(void)
{
    lb_tick(&lb, 10000);
    TEST_ASSERT_EQUAL(8, cmd(1));
    lb_tick(&lb, 100000);
    TEST_ASSERT_FALSE(lb_reset_requested(&lb));
    TEST_ASSERT_EQUAL_UINT16(0, reg(6));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_read_status_regs);
    RUN_TEST(test_timeout_s_rounds_up);
    RUN_TEST(test_timeout_s_second_edges);
    RUN_TEST(test_read_past_0x1f_refused);
    RUN_TEST(test_unused_regs_read_zero);
    RUN_TEST(test_bad_crc_and_other_slave_silent);
    RUN_TEST(test_unknown_function);
    RUN_TEST(test_fc06_rules);
    RUN_TEST(test_read_and_write_length_rules);
    RUN_TEST(test_erase_all_pages_in_order);
    RUN_TEST(test_erase_failure_stops);
    RUN_TEST(test_erase_failure_stops_timeout);
    RUN_TEST(test_erase_clears_last_error);
    RUN_TEST(test_chunk_written);
    RUN_TEST(test_chunk_resend_is_idempotent);
    RUN_TEST(test_chunk_all_ff_programs_nothing);
    RUN_TEST(test_chunk_conflict);
    RUN_TEST(test_chunk_program_failure);
    RUN_TEST(test_chunk_index_223_ok_224_refused);
    RUN_TEST(test_short_last_chunk_padded);
    RUN_TEST(test_chunk_wrong_count_or_address);
    RUN_TEST(test_boot_valid_requests_reset);
    RUN_TEST(test_boot_invalid_refused);
    RUN_TEST(test_timeout_only_when_asked_with_app);
    RUN_TEST(test_timeout_stops_after_erase);
    return UNITY_END();
}
