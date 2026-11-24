#ifndef BUILD_INFO_H
#define BUILD_INFO_H

#include "build_record.h"
#include "config.h"

#if INPUT_MODE == INPUT_MODE_UART
extern const BuildInfo g_build_info;
#endif

#endif /* BUILD_INFO_H */
