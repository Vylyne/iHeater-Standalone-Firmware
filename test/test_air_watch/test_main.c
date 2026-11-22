#include <unity.h>
#include "config.h"
#include "air_watch.h"

#define T ((uint32_t)AIR_RESPONSE_TIMEOUT_MS)

void setUp(void) {}
void tearDown(void) {}

static void test_target_zero_never_faults(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 0, 20, 0));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 0, 20, 10 * T));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20, 1000));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 0, 20, 1000 + T + 1));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20, 1000 + T + 2));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20, 1000 + 2 * T + 2));
    TEST_ASSERT_TRUE(air_watch_tick(&w, 60, 20, 1000 + 2 * T + 3));
}

static void test_no_rise_faults_after_timeout(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20, 0));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20.5f, T));
    TEST_ASSERT_TRUE(air_watch_tick(&w, 60, 20.5f, T + 1));
}

static void test_rise_then_plateau_never_faults(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20, 0));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 21.1f, 1000));
    for (uint32_t k = 1; k <= 10; k++) {
        TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 21.1f, 1000 + k * T));
    }
    TEST_ASSERT_TRUE(w.satisfied);
}

static void test_same_target_rewrite_does_not_rearm(void)
{
    AirWatch w;
    air_watch_init(&w);
    air_watch_tick(&w, 60, 20, 0);
    air_watch_tick(&w, 60, 21.1f, 1000);
    for (uint32_t k = 0; k < 100; k++) {
        TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 21.1f, 2000 + k * T));
    }
}

static void test_new_target_rearms(void)
{
    AirWatch w;
    air_watch_init(&w);
    air_watch_tick(&w, 60, 20, 0);
    air_watch_tick(&w, 60, 21.1f, 1000);
    TEST_ASSERT_TRUE(w.satisfied);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 70, 21.1f, 5000));
    TEST_ASSERT_TRUE(w.tracking);
    TEST_ASSERT_FALSE(w.satisfied);
    TEST_ASSERT_TRUE(air_watch_tick(&w, 70, 21.1f, 5000 + T + 1));
}

static void test_within_band_satisfies(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 55.0f, 0));
    TEST_ASSERT_TRUE(w.satisfied);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 30, 10 * T));
}

static void test_drop_after_satisfied_no_fault(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 56, 0));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 40, 1));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 40, 5 * T));
}

static void test_fault_latches_until_target_change(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20, 0));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20.5f, T));
    TEST_ASSERT_TRUE(air_watch_tick(&w, 60, 20.5f, T + 1));
    TEST_ASSERT_TRUE(air_watch_tick(&w, 60, 30, T + 2));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 0, 30, T + 3));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 30, T + 4));
}

static void test_tick_wrap(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20, 0xFFFFF000u));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20, 0xFFFFF000u + T));
    TEST_ASSERT_TRUE(air_watch_tick(&w, 60, 20, 0xFFFFF000u + T + 1));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_target_zero_never_faults);
    RUN_TEST(test_no_rise_faults_after_timeout);
    RUN_TEST(test_rise_then_plateau_never_faults);
    RUN_TEST(test_same_target_rewrite_does_not_rearm);
    RUN_TEST(test_new_target_rearms);
    RUN_TEST(test_within_band_satisfies);
    RUN_TEST(test_drop_after_satisfied_no_fault);
    RUN_TEST(test_fault_latches_until_target_change);
    RUN_TEST(test_tick_wrap);
    return UNITY_END();
}
