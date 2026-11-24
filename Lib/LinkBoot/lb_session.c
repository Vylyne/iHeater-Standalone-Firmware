/* Link bootloader session: input registers, command register, chunk writes.
 * HAL-free; flash goes through LbFlash. Kept small: it shares 2 KB with the
 * rest of the bootloader.
 *
 * Order of checks, the same for every function: the frame must be ours
 * (silence otherwise); then the function code (0x01); then address and count
 * (0x02), where the frame is long enough to carry them; then the frame length,
 * byte count and value (0x03); then the action (0x04 on failure). A frame too
 * short to carry address and count is 0x03. */
#include "linkboot.h"
#include "modbus_rtu.h"

#define FC_READ_INPUT 0x04u
#define FC_WRITE_REG  0x06u
#define FC_WRITE_MULT 0x10u

#define FRAME_SIMPLE 8u   /* FC04 / FC06 request, and FC10 reply */
#define FRAME_CHUNK  139u /* slave, fc, addr, count, byte count, 130 data, crc */
#define MIN_RESP_CAP 69u  /* FC04 of 32 registers */

void lb_init(LinkBoot *b, const LbFlash *f, uint8_t why, uint8_t app_check)
{
    b->f = f;
    b->why = why;
    b->app_check = app_check;
    b->state = (app_check == LB_APP_OK) ? LB_ST_WAIT_APP : LB_ST_WAIT_NO_APP;
    b->last_error = LB_ERR_NONE;
    b->chunks = 0;
    b->timeout_ms = (why == LB_WHY_ASKED && app_check == LB_APP_OK) ? LB_TIMEOUT_MS : 0;
    b->reset_now = false;
}

void lb_tick(LinkBoot *b, uint32_t elapsed_ms)
{
    if (b->timeout_ms == 0) {
        return;
    }
    if (elapsed_ms >= b->timeout_ms) {
        b->timeout_ms = 0;
        b->reset_now = true;
    } else {
        b->timeout_ms -= elapsed_ms;
    }
}

bool lb_reset_requested(const LinkBoot *b) { return b->reset_now; }

static uint16_t be16(const uint8_t *p) { return (uint16_t)(p[0] << 8 | p[1]); }

static int finish(uint8_t *resp, size_t body)
{
    uint16_t c = modbus_crc16(resp, body);
    resp[body] = (uint8_t)c;
    resp[body + 1U] = (uint8_t)(c >> 8);
    return (int)body + 2;
}

static int fail(const uint8_t *req, uint8_t code, uint8_t *resp, size_t cap)
{
    return modbus_exception(req[1], code, resp, cap);
}

/* A fail the flasher can read back through last_error. */
static int fail_err(LinkBoot *b, const uint8_t *req, uint8_t err, uint8_t *resp, size_t cap)
{
    b->last_error = err;
    return fail(req, MODBUS_EX_SERVER_FAILURE, resp, cap);
}

/* Whole seconds left, rounded up. Counted, not divided: a division would
 * pull libgcc's 280-byte divider into the 2 KB bootloader. */
static uint16_t timeout_s(const LinkBoot *b)
{
    uint16_t s = 0;
    for (uint32_t t = b->timeout_ms; t > 0U; t = (t > 1000U) ? t - 1000U : 0U) {
        s++;
    }
    return s;
}

static uint16_t read_reg(const LinkBoot *b, uint16_t a)
{
    switch (a) {
    case 0: return LB_PROTO;
    case 1: return (uint16_t)(LB_VERSION_MAJOR << 8 | LB_VERSION_MINOR);
    case 2: return b->state;
    case 3: return b->why;
    case 4: return b->app_check;
    case 5: return b->last_error;
    case 6: return timeout_s(b);
    case 7: return b->chunks;
    default: return 0;
    }
}

static int do_read(const LinkBoot *b, const uint8_t *req, size_t n, uint8_t *resp, size_t cap)
{
    if (n < FRAME_SIMPLE) {
        return fail(req, MODBUS_EX_ILLEGAL_VALUE, resp, cap);
    }
    uint16_t a = be16(&req[2]), cnt = be16(&req[4]);
    if (cnt == 0U || cnt > LB_INPUT_REGS || a >= LB_INPUT_REGS || a + cnt > LB_INPUT_REGS) {
        return fail(req, MODBUS_EX_ILLEGAL_ADDRESS, resp, cap);
    }
    if (n != FRAME_SIMPLE) {
        return fail(req, MODBUS_EX_ILLEGAL_VALUE, resp, cap);
    }
    resp[0] = req[0];
    resp[1] = req[1];
    resp[2] = (uint8_t)(cnt * 2U);
    for (uint16_t i = 0; i < cnt; i++) {
        uint16_t v = read_reg(b, (uint16_t)(a + i));
        resp[3U + 2U * i] = (uint8_t)(v >> 8);
        resp[4U + 2U * i] = (uint8_t)v;
    }
    return finish(resp, 3U + 2U * cnt);
}

static bool erase_all(const LbFlash *f)
{
    for (uint32_t off = 0; off < LB_APP_SIZE; off += LB_PAGE) {
        if (!f->erase_page(f->ctx, off)) {
            return false;
        }
    }
    return true;
}

static int do_cmd(LinkBoot *b, const uint8_t *req, size_t n, uint8_t *resp, size_t cap)
{
    if (n < FRAME_SIMPLE) {
        return fail(req, MODBUS_EX_ILLEGAL_VALUE, resp, cap);
    }
    if (be16(&req[2]) != LB_REG_CMD) {
        return fail(req, MODBUS_EX_ILLEGAL_ADDRESS, resp, cap);
    }
    uint16_t v = be16(&req[4]);
    if (n != FRAME_SIMPLE || (v != 1U && v != 2U)) {
        return fail(req, MODBUS_EX_ILLEGAL_VALUE, resp, cap);
    }
    if (v == 1U) {
        b->timeout_ms = 0; /* some pages may be gone: no going back to the app on a timer */
        if (!erase_all(b->f)) {
            return fail_err(b, req, LB_ERR_ERASE, resp, cap);
        }
        b->state = LB_ST_ERASED;
        b->chunks = 0;
        b->last_error = LB_ERR_NONE;
    } else {
        b->app_check = lb_app_check(b->f);
        if (b->app_check != LB_APP_OK) {
            return fail_err(b, req, LB_ERR_BOOT, resp, cap);
        }
        b->reset_now = true; /* the glue sends the reply, then resets */
    }
    for (size_t i = 0; i < FRAME_SIMPLE; i++) {
        resp[i] = req[i];
    }
    return (int)FRAME_SIMPLE;
}

static int do_chunk(LinkBoot *b, const uint8_t *req, size_t n, uint8_t *resp, size_t cap)
{
    if (n < 9U) {
        return fail(req, MODBUS_EX_ILLEGAL_VALUE, resp, cap);
    }
    if (be16(&req[2]) != LB_REG_CHUNK || be16(&req[4]) != LB_CHUNK_REGS) {
        return fail(req, MODBUS_EX_ILLEGAL_ADDRESS, resp, cap);
    }
    if (n != FRAME_CHUNK || req[6] != 2U * LB_CHUNK_REGS) {
        return fail(req, MODBUS_EX_ILLEGAL_VALUE, resp, cap);
    }
    uint16_t idx = be16(&req[7]);
    if (idx > LB_MAX_CHUNK_INDEX) {
        return fail_err(b, req, LB_ERR_RANGE, resp, cap);
    }
    const uint8_t *d = &req[9];
    uint32_t base = (uint32_t)idx * LB_CHUNK;
    for (uint32_t i = 0; i < LB_CHUNK; i += 2U) {
        /* the file's first byte is the low byte of the half-word, as in flash */
        uint16_t want = (uint16_t)(d[i] | d[i + 1U] << 8);
        uint16_t have = (uint16_t)(b->f->app[base + i] | b->f->app[base + i + 1U] << 8);
        if (have == want) {
            continue;
        }
        if (have != 0xFFFFU) {
            return fail_err(b, req, LB_ERR_NOT_BLANK, resp, cap);
        }
        if (!b->f->program_half(b->f->ctx, base + i, want)) {
            return fail_err(b, req, LB_ERR_PROGRAM, resp, cap);
        }
    }
    b->chunks++;
    b->state = LB_ST_WRITING;
    for (size_t i = 0; i < 6U; i++) {
        resp[i] = req[i];
    }
    return finish(resp, 6U);
}

int lb_handle_frame(LinkBoot *b, const uint8_t *req, size_t n, uint8_t *resp, size_t cap)
{
    if (cap < MIN_RESP_CAP || !modbus_frame_is_ours(req, n)) {
        return -1;
    }
    switch (req[1]) {
    case FC_READ_INPUT: return do_read(b, req, n, resp, cap);
    case FC_WRITE_REG:  return do_cmd(b, req, n, resp, cap);
    case FC_WRITE_MULT: return do_chunk(b, req, n, resp, cap);
    default:            return fail(req, MODBUS_EX_ILLEGAL_FUNCTION, resp, cap);
    }
}
