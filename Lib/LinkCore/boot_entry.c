#include "boot_entry.h"

BootDecision boot_entry_decide(uint32_t flag, uint32_t flag_inv, uint32_t rcc_csr, uint32_t mem_mode)
{
    if (mem_mode != 0U) return BOOT_RESET;
    if ((rcc_csr & BOOT_CSR_RESET_FLAGS) == 0U) return BOOT_RESET;
    if (flag == (uint32_t)BOOT_ENTRY_FLAG && flag_inv == (uint32_t)~BOOT_ENTRY_FLAG &&
        (rcc_csr & BOOT_CSR_SFTRSTF) != 0U)
        return BOOT_ENTER_ROM;
    return BOOT_NORMAL;
}
