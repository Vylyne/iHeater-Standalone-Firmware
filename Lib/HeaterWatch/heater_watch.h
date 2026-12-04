#ifndef HEATER_WATCH_H
#define HEATER_WATCH_H

#include <stdbool.h>
#include <stdint.h>

/* Fault 0x02 (heater not responding): the heater is driven hard but does not warm. */
typedef struct {
    float start_c;     /* heater temperature when tracking started */
    uint32_t start_ms;
    bool tracking;
} HeaterWatch;

void heater_watch_init(HeaterWatch *w);

/* Call once per loop pass. Returns true when fault 0x02 must be raised.
 *
 * heating: heat is requested (the heater may be driven); false drops any
 * tracking, so an earlier session never counts against the next one.
 *
 * Tracking runs while heating, pwm_pct > HEATER_MIN_PWM and the heater is less
 * than HEATER_HOT_DELTA_C above the air. A heater that hot proves the element
 * and its thermistor work, so it is never tracked. While tracking, a rise of
 * more than HEATER_MIN_TEMP_DELTA re-arms the check from the new temperature;
 * no rise within HEATER_RESPONSE_TIMEOUT_MS is the fault. */
bool heater_watch_tick(HeaterWatch *w, bool heating, float pwm_pct,
                       float heater_c, float air_c, uint32_t now_ms);

#endif
