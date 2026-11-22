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
    TEST_ASSERT_TRUE(w.satisfied);
    for (uint32_t k = 0; k < 100; k++) {
        TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 21.1f, 2000 + k * T));
    }
}

static void test_target_change_while_heating_keeps_satisfied(void)
{
    AirWatch w;
    air_watch_init(&w);
    air_watch_tick(&w, 60, 20, 0);
    air_watch_tick(&w, 60, 21.1f, 1000);
    TEST_ASSERT_TRUE(w.satisfied);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 70, 21.1f, 5000));
    TEST_ASSERT_TRUE(w.satisfied);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 70, 21.1f, 5000 + 10 * T));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 50, 21.1f, 5000 + 10 * T + 1));
}

static void test_zero_to_target_rearms(void)
{
    AirWatch w;
    air_watch_init(&w);
    air_watch_tick(&w, 60, 20, 0);
    air_watch_tick(&w, 60, 21.1f, 1000);
    TEST_ASSERT_TRUE(w.satisfied);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 0, 21.1f, 2000));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 21.1f, 3000));
    TEST_ASSERT_TRUE(w.tracking);
    TEST_ASSERT_TRUE(air_watch_tick(&w, 60, 21.1f, 3000 + T + 1));
}

static void test_target_change_while_tracking_keeps_window(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20, 0));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 70, 20, 1000));
    TEST_ASSERT_TRUE(w.tracking);
    TEST_ASSERT_EQUAL_UINT32(0, w.start_ms);
    TEST_ASSERT_TRUE(air_watch_tick(&w, 70, 20, T + 1));
}

static void test_within_band_satisfies(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 55.0f, 0));
    TEST_ASSERT_TRUE(w.satisfied);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 30, 10 * T));
}

static void test_drop_beyond_threshold_rearms_and_faults(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 56, 0));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 50.9f, 1));
    TEST_ASSERT_FALSE(w.satisfied);
    TEST_ASSERT_TRUE(w.tracking);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 50.9f, 1 + T));
    TEST_ASSERT_TRUE(air_watch_tick(&w, 60, 50.9f, 1 + T + 1));
}

static void test_drop_then_recovery_no_fault(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 56, 0));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 45, 1));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 46.1f, 1000));
    TEST_ASSERT_TRUE(w.satisfied);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 46.1f, 1000 + 10 * T));
}

static void test_small_drop_no_rearm(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 56, 0));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 51.5f, 1));
    TEST_ASSERT_TRUE(w.satisfied);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 51.5f, 10 * T));
}

static void test_peak_follows_rise(void)
{
    AirWatch w;
    air_watch_init(&w);
    air_watch_tick(&w, 80, 20, 0);
    air_watch_tick(&w, 80, 21.1f, 1);
    TEST_ASSERT_TRUE(w.satisfied);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 80, 60, 2));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 80, 55.5f, 3));
    TEST_ASSERT_TRUE(w.satisfied);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 80, 54.9f, 4));
    TEST_ASSERT_FALSE(w.satisfied);
    TEST_ASSERT_TRUE(w.tracking);
    TEST_ASSERT_TRUE(air_watch_tick(&w, 80, 54.9f, 4 + T + 1));
}

static void test_fault_latches_until_target_change(void)
{
    AirWatch w;
    air_watch_init(&w);
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20, 0));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 20.5f, T));
    TEST_ASSERT_TRUE(air_watch_tick(&w, 60, 20.5f, T + 1));
    TEST_ASSERT_TRUE(air_watch_tick(&w, 60, 30, T + 2));
    TEST_ASSERT_TRUE(air_watch_tick(&w, 70, 30, T + 3));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 0, 30, T + 4));
    TEST_ASSERT_FALSE(air_watch_tick(&w, 60, 30, T + 5));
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
    RUN_TEST(test_target_change_while_heating_keeps_satisfied);
    RUN_TEST(test_zero_to_target_rearms);
    RUN_TEST(test_target_change_while_tracking_keeps_window);
    RUN_TEST(test_within_band_satisfies);
    RUN_TEST(test_drop_beyond_threshold_rearms_and_faults);
    RUN_TEST(test_drop_then_recovery_no_fault);
    RUN_TEST(test_small_drop_no_rearm);
    RUN_TEST(test_peak_follows_rise);
    RUN_TEST(test_fault_latches_until_target_change);
    RUN_TEST(test_tick_wrap);
    return UNITY_END();
}
