#ifndef AIR_WATCH_H
#define AIR_WATCH_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    float last_target_c; /* target value last seen; a different value re-arms */
    float start_c;       /* air temperature when tracking started */
    uint32_t start_ms;
    bool tracking, satisfied, faulted;
} AirWatch;

void air_watch_init(AirWatch *w);

/* Call once per loop pass. Returns true when fault 0x01 must be raised. */
bool air_watch_tick(AirWatch *w, float target_c, float air_c, uint32_t now_ms);

#endif
