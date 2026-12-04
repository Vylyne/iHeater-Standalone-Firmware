#include <unity.h>
#include "config.h"
#include "heater_watch.h"

#define T ((uint32_t)HEATER_RESPONSE_TIMEOUT_MS)
#define AIR 25.0f
#define FULL 100.0f

void setUp(void) {}
void tearDown(void) {}

static void test_off_never_faults(void)
{
    HeaterWatch w;
    heater_watch_init(&w);
    TEST_ASSERT_FALSE(heater_watch_tick(&w, false, FULL, AIR, AIR, 0));
    TEST_ASSERT_FALSE(heater_watch_tick(&w, false, FULL, AIR, AIR, 10 * T));
}

static void test_no_rise_at_full_power_faults_after_timeout(void)
{
    HeaterWatch w;
    heater_watch_init(&w);
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, AIR, AIR, 0));
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, AIR + 0.1f, AIR, T));
    TEST_ASSERT_TRUE(heater_watch_tick(&w, true, FULL, AIR + 0.1f, AIR, T + 1));
}

static void test_rise_rearms_from_new_temperature(void)
{
    HeaterWatch w;
    heater_watch_init(&w);
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, 25.0f, AIR, 0));
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, 25.2f, AIR, 1000));     /* rise: re-arm */
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, 25.2f, AIR, 2000));     /* tracking from 25.2 */
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, 25.2f, AIR, 2000 + T));
    TEST_ASSERT_TRUE(heater_watch_tick(&w, true, FULL, 25.2f, AIR, 2000 + T + 1));
}

static void test_low_pwm_drops_tracking(void)
{
    HeaterWatch w;
    heater_watch_init(&w);
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, AIR, AIR, 0));
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, HEATER_MIN_PWM, AIR, AIR, 1000));
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, AIR, AIR, T + 1));      /* starts again */
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, AIR, AIR, 2 * T + 1));
    TEST_ASSERT_TRUE(heater_watch_tick(&w, true, FULL, AIR, AIR, 2 * T + 2));
}

/* The bug behind the field reports: heat turned off while tracking a hot
 * heater, back on more than the timeout later with the heater cold. */
static void test_heat_off_drops_tracking(void)
{
    HeaterWatch w;
    heater_watch_init(&w);
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, 35.0f, 30.0f, 0));
    TEST_ASSERT_FALSE(heater_watch_tick(&w, false, FULL, 35.0f, 30.0f, 1000));
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, AIR, AIR, 3 * T));
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, AIR, AIR, 3 * T + 1000));
}

static void test_hot_heater_never_faults(void)
{
    HeaterWatch w;
    heater_watch_init(&w);
    float hot = AIR + HEATER_HOT_DELTA_C;
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, hot, AIR, 0));
    for (uint32_t k = 1; k <= 10; k++) {
        TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, hot, AIR, k * T));
    }
}

static void test_hot_heater_drops_tracking(void)
{
    HeaterWatch w;
    heater_watch_init(&w);
    float hot = AIR + HEATER_HOT_DELTA_C;
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, hot - 0.05f, AIR, 0));  /* tracking */
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, hot, AIR, 1000));        /* hot: dropped */
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, hot - 0.05f, AIR, T + 1)); /* starts again */
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, hot - 0.05f, AIR, 2 * T + 1));
    TEST_ASSERT_TRUE(heater_watch_tick(&w, true, FULL, hot - 0.05f, AIR, 2 * T + 2));
}

/* A dead element: the heater cools from hot towards the air at full power. */
static void test_cooling_heater_faults_once_no_longer_hot(void)
{
    HeaterWatch w;
    heater_watch_init(&w);
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, 90.0f, 50.0f, 0));
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, 64.0f, 50.0f, 1000));    /* tracking from 64 */
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, 55.0f, 50.0f, 1000 + T));
    TEST_ASSERT_TRUE(heater_watch_tick(&w, true, FULL, 52.0f, 50.0f, 1000 + T + 1));
}

static void test_tick_wraparound(void)
{
    HeaterWatch w;
    heater_watch_init(&w);
    uint32_t t0 = 0xFFFFFFFFu - 1000u;
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, AIR, AIR, t0));
    TEST_ASSERT_FALSE(heater_watch_tick(&w, true, FULL, AIR, AIR, t0 + T));
    TEST_ASSERT_TRUE(heater_watch_tick(&w, true, FULL, AIR, AIR, t0 + T + 1));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_off_never_faults);
    RUN_TEST(test_no_rise_at_full_power_faults_after_timeout);
    RUN_TEST(test_rise_rearms_from_new_temperature);
    RUN_TEST(test_low_pwm_drops_tracking);
    RUN_TEST(test_heat_off_drops_tracking);
    RUN_TEST(test_hot_heater_never_faults);
    RUN_TEST(test_hot_heater_drops_tracking);
    RUN_TEST(test_cooling_heater_faults_once_no_longer_hot);
    RUN_TEST(test_tick_wraparound);
    return UNITY_END();
}
