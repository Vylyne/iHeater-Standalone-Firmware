#ifndef AIR_WATCH_H
#define AIR_WATCH_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    float last_target_c; /* target value last seen */
    float peak_c;        /* highest air reading since the check was satisfied */
    float start_c;       /* air temperature when tracking started */
    uint32_t start_ms;
    bool tracking, satisfied, faulted;
} AirWatch;

void air_watch_init(AirWatch *w);

/* Call once per loop pass. Returns true when fault 0x01 must be raised.
 * Re-arms only when heating starts (target goes 0 -> X) or stops. A target
 * change while heating (X -> Y) keeps the state. Once satisfied, an air
 * reading more than AIR_DROP_REARM_C below its peak re-arms the check. */
bool air_watch_tick(AirWatch *w, float target_c, float air_c, uint32_t now_ms);

#endif
