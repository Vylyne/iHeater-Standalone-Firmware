/* Link bootloader: vectors, reset path, stay loop (Modbus on USART1, LED).
 *
 * Register-level, polled, no interrupts, no C start-up: there is no .data or
 * .bss (the linker script asserts both empty), so all state lives on the
 * stack of stay(). The logic is in Lib/LinkBoot (lb_boot_decide,
 * lb_handle_frame); this file only drives the chip.
 *
 * GPIO and clock-enable registers are written whole, not read-modify-write
 * (2 KB is tight): every value below is the register's reset value plus our
 * bits, so the result is the same whatever state the chip was left in.
 *
 * See docs/design/2026-11-24-link-bootloader-design.md, "Reset path" and
 * "Staying". */
#include "bl_flash.h"

/* PA1 heater and PA2 fan: general-purpose outputs (MODER 01). PA13/PA14
 * keep their SWD alternate function (the MODER reset value). */
#define MODER_RESET     0x28000000u
#define MODER_OUT_PA1_2 ((1u << (1 * 2)) | (1u << (2 * 2)))
#define MODER_OUT_LEDS  ((1u << (5 * 2)) | (1u << (6 * 2)) | (1u << (7 * 2))) /* PA5-PA7 */
#define MODER_AF_UART   ((2u << (9 * 2)) | (2u << (10 * 2)))                  /* PA9, PA10 */
#define PUPDR_RESET     0x24000000u
#define PUPDR_PU_PA10   (1u << (10 * 2))
#define AFRH_AF1_UART   ((1u << ((9 - 8) * 4)) | (1u << ((10 - 8) * 4)))
#define AHBENR_RESET    (RCC_AHBENR_SRAMEN | RCC_AHBENR_FLITFEN)
#define HEATER_FAN_PINS ((1u << 1) | (1u << 2))
#define LED2_PIN        (1u << 6) /* PA6 */

/* USART1 as Core/Src/link_uart.c, on PCLK = HSI48. */
#define UART_BRR      417u /* 48 MHz / 115200 */
#define UART_RTO_BITS 202u /* 1.75 ms at 115200 */

#define RX_CAP 139u /* the longest frame we answer (chunk write); longer is dropped */
#define TX_CAP 69u  /* what lb_handle_frame needs (FC04 of 32 registers) */
#define RX_DROP (RX_CAP + 1u) /* rx length meaning "drop this frame at its timeout" */

#define LED_HALF_MS 512u /* LED2 alone, about 1 Hz: no UART-build pattern uses it (power of 2) */

extern uint32_t _estack;
void Reset_Handler(void) __attribute__((noreturn));

/* Also the NMI and HardFault handler: heater and fan are already low, so
 * start over. In the gap before the build record (ld script), as are a few
 * other small functions. */
static void __attribute__((noreturn, noinline, section(".text.gap.reset"))) bl_reset(void)
{
    NVIC_SystemReset();
}

__attribute__((used, section(".isr_vector"))) static void *const s_vectors[4] = {
    &_estack,
    (void *)Reset_Handler,
    (void *)bl_reset, /* NMI */
    (void *)bl_reset, /* HardFault */
};

/* lb_app_check copies the 32-byte record with memcpy. newlib's is 136 B;
 * this byte loop is all the bootloader needs. "used": with LTO, a function
 * the compiler may call on its own must not be dropped. */
__attribute__((used, section(".text.gap.memcpy"))) void *memcpy(void *dst, const void *src, size_t n)
{
    uint8_t *d = dst;
    const uint8_t *s = src;
    while (n--) {
        *d++ = *s++;
    }
    return dst;
}

/* Still on HSI 8 MHz, IWDG not started, USART and SysTick untouched; the CRC
 * unit's clock is already off again (bl_flash.c). Reset flags stay for the
 * app to report. __set_MSP and the branch in one asm statement, so nothing
 * can touch the stack between them. */
static void __attribute__((noreturn)) jump(void)
{
    const uint32_t *v = (const uint32_t *)LB_APP_BASE;
    __asm volatile("msr msp, %0\n\tbx %1" : : "r"(v[0]), "r"(v[1]) : "memory");
    __builtin_unreachable();
}

/* The receiver is off while we talk (an echo cannot come back as a request);
 * back on once the last stop bit is out. */
static void send(const uint8_t *p, int n)
{
    USART1->CR1 &= ~USART_CR1_RE;
    while (n-- > 0) {
        while (!(USART1->ISR & USART_ISR_TXE)) {
            bl_wdg();
        }
        USART1->TDR = *p++;
    }
    while (!(USART1->ISR & USART_ISR_TC)) {
        bl_wdg();
    }
    USART1->CR1 |= USART_CR1_RE;
}

static void __attribute__((noreturn)) stay(uint8_t why, uint8_t app_check)
{
    LinkBoot b;
    uint8_t rx[RX_CAP];
    uint8_t tx[TX_CAP];
    uint32_t n = 0;  /* bytes in rx, or RX_DROP */
    uint32_t ms = 0; /* free-running, for the LED */

    /* IWDG: the app's timeout, about 3.2 s (LSI 40 kHz / 64, 2000). */
    IWDG->KR = 0xCCCCu;
    IWDG->KR = 0x5555u;
    IWDG->PR = 3u;
    IWDG->RLR = 2000u;
    while (IWDG->SR != 0u) {
        bl_wdg();
    }

    /* SYSCLK from HSI48, one wait state and prefetch, as the app runs. The
     * 8 MHz HSI stays on: flash erase and programming run from it. */
    FLASH->ACR = FLASH_ACR_PRFTBE | FLASH_ACR_LATENCY;
    RCC->CR2 |= RCC_CR2_HSI48ON;
    while (!(RCC->CR2 & RCC_CR2_HSI48RDY)) {
        bl_wdg();
    }
    RCC->CFGR |= RCC_CFGR_SW_HSI48; /* SW = 0b11 whatever it was */
    while ((RCC->CFGR & RCC_CFGR_SWS) != RCC_CFGR_SWS_HSI48) {
        bl_wdg();
    }

    /* SysTick polled through COUNTFLAG: one flag per 1 ms. The first period
     * may be longer (VAL is not cleared); nothing depends on it. */
    SysTick->LOAD = 48000u - 1u;
    SysTick->CTRL = SysTick_CTRL_CLKSOURCE_Msk | SysTick_CTRL_ENABLE_Msk;

    /* USART1: 8N1, 115200, ONEBIT, receiver timeout 202 bits; polled. */
    RCC->APB2ENR = RCC_APB2ENR_USART1EN;
    (void)RCC->APB2ENR; /* let the clock reach the peripheral */
    USART1->BRR = UART_BRR;
    USART1->CR2 = USART_CR2_RTOEN;
    USART1->CR3 = USART_CR3_ONEBIT;
    USART1->RTOR = UART_RTO_BITS;
    USART1->CR1 = USART_CR1_RE | USART_CR1_TE | USART_CR1_UE;

    /* Pins last, so TX already idles high. PA9 TX push-pull (OTYPER 0, set
     * in Reset_Handler), no pull; PA10 RX pull-up; both AF1. PA5-PA7 (LEDs)
     * outputs, low (ODR is 0 from reset). PA1/PA2 stay low outputs. */
    GPIOA->PUPDR = PUPDR_RESET | PUPDR_PU_PA10;
    GPIOA->AFR[1] = AFRH_AF1_UART;
    GPIOA->MODER = MODER_RESET | MODER_OUT_PA1_2 | MODER_OUT_LEDS | MODER_AF_UART;

    lb_init(&b, &bl_flash, why, app_check);

    for (;;) {
        bl_wdg();

        if (SysTick->CTRL & SysTick_CTRL_COUNTFLAG_Msk) { /* reading clears it */
            lb_tick(&b, 1u);
            if ((++ms & (LED_HALF_MS - 1u)) == 0u) {
                GPIOA->ODR ^= LED2_PIN; /* PA1/PA2 are 0 in ODR and stay 0 */
            }
        }

        uint32_t isr = USART1->ISR;
        if (isr & (USART_ISR_ORE | USART_ISR_FE | USART_ISR_NE)) {
            USART1->ICR = USART_ICR_ORECF | USART_ICR_FECF | USART_ICR_NCF;
            n = RX_DROP; /* a lost or bad byte: this frame cannot pass */
        }
        if (isr & USART_ISR_RXNE) {
            uint8_t c = (uint8_t)USART1->RDR;
            if (n < RX_CAP) {
                rx[n++] = c;
            } else {
                n = RX_DROP; /* too long for any request we answer */
            }
        }
        if (isr & USART_ISR_RTOF) {
            USART1->ICR = USART_ICR_RTOCF;
            if (n - 1u < RX_CAP) { /* 1..RX_CAP bytes, not dropped */
                int r = lb_handle_frame(&b, rx, n, tx, sizeof tx);
                if (r > 0) {
                    send(tx, r);
                }
            }
            n = 0;
        }

        if (lb_reset_requested(&b)) {
            bl_reset(); /* boot command or timeout: the reset path checks the app again */
        }
    }
}

void Reset_Handler(void)
{
    /* Heater (PA1) and fan (PA2) low, push-pull outputs: nothing else first. */
    RCC->AHBENR = AHBENR_RESET | RCC_AHBENR_GPIOAEN;
    (void)RCC->AHBENR; /* let the clock reach the peripheral */
    GPIOA->BRR = HEATER_FAN_PINS;
    GPIOA->OTYPER = 0u;
    GPIOA->MODER = MODER_RESET | MODER_OUT_PA1_2;

    /* The entry flag and its complement: read, then clear both, on every
     * path. These are the only words below 0x20000100 the bootloader writes. */
    volatile uint32_t *flag = (volatile uint32_t *)LB_ENTRY_FLAG_ADDR;
    uint32_t f = flag[0];
    uint32_t f_inv = flag[1];
    flag[0] = 0u;
    flag[1] = 0u;

    /* MEM_MODE reads 0 with the SYSCFG clock off, so turn it on to read it
     * (not main flash at 0 means we came from the ROM's Go), then off again. */
    RCC->APB2ENR = RCC_APB2ENR_SYSCFGCOMPEN;
    (void)RCC->APB2ENR;
    uint32_t mem_mode = SYSCFG->CFGR1 & SYSCFG_CFGR1_MEM_MODE;
    RCC->APB2ENR = 0u;

    uint8_t app_check = LB_APP_BAD_VECTORS;
    LbBoot d = lb_boot_decide(f, f_inv, RCC->CSR, mem_mode, &bl_flash, &app_check);
    if (d == LB_BOOT_JUMP) {
        jump();
    }
    if (d == LB_BOOT_RESET) {
        bl_reset();
    }
    stay(d == LB_BOOT_STAY_ASKED ? LB_WHY_ASKED : LB_WHY_NO_APP, app_check);
}
