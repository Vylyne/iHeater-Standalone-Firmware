#include <unity.h>
#include <stdint.h>
#include "boot_entry.h"

#define F   ((uint32_t)BOOT_ENTRY_FLAG)
#define NF  ((uint32_t)~BOOT_ENTRY_FLAG)
#define SFT BOOT_CSR_SFTRSTF
#define POR (1u << 27)
#define PIN (1u << 26)

void setUp(void) {}
void tearDown(void) {}

static void test_boot_decision_normal_boot(void)
{
    TEST_ASSERT_EQUAL_INT(BOOT_NORMAL, boot_entry_decide(0, 0, POR | PIN, 0));
    TEST_ASSERT_EQUAL_INT(BOOT_NORMAL, boot_entry_decide(F, NF, POR | PIN, 0));
}

static void test_boot_decision_enter(void)
{
    TEST_ASSERT_EQUAL_INT(BOOT_ENTER_ROM, boot_entry_decide(F, NF, SFT, 0));
    TEST_ASSERT_EQUAL_INT(BOOT_ENTER_ROM, boot_entry_decide(F, NF, SFT | PIN, 0));
}

static void test_boot_decision_needs_all_three(void)
{
    TEST_ASSERT_EQUAL_INT(BOOT_NORMAL, boot_entry_decide(F, 0, SFT, 0));
    TEST_ASSERT_EQUAL_INT(BOOT_NORMAL, boot_entry_decide(0, NF, SFT, 0));
    TEST_ASSERT_EQUAL_INT(BOOT_NORMAL, boot_entry_decide(F, F, SFT, 0));
}

static void test_boot_decision_go_return_resets(void)
{
    TEST_ASSERT_EQUAL_INT(BOOT_RESET, boot_entry_decide(0, 0, 0, 0));
    TEST_ASSERT_EQUAL_INT(BOOT_RESET, boot_entry_decide(F, NF, 0, 0));
    TEST_ASSERT_EQUAL_INT(BOOT_RESET, boot_entry_decide(0, 0, SFT, 1));
    TEST_ASSERT_EQUAL_INT(BOOT_RESET, boot_entry_decide(F, NF, SFT, 1));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_boot_decision_normal_boot);
    RUN_TEST(test_boot_decision_enter);
    RUN_TEST(test_boot_decision_needs_all_three);
    RUN_TEST(test_boot_decision_go_return_resets);
    return UNITY_END();
}
