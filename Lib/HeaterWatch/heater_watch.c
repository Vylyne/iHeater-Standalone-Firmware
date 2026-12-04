#include "heater_watch.h"
#include "config.h"

void heater_watch_init(HeaterWatch *w)
{
    w->start_c = 0.0f;
    w->start_ms = 0;
    w->tracking = false;
}

bool heater_watch_tick(HeaterWatch *w, bool heating, float pwm_pct,
                       float heater_c, float air_c, uint32_t now_ms)
{
    if (!heating || pwm_pct <= HEATER_MIN_PWM || heater_c >= air_c + HEATER_HOT_DELTA_C) {
        w->tracking = false;
        return false;
    }
    if (!w->tracking) {
        w->start_c = heater_c;
        w->start_ms = now_ms;
        w->tracking = true;
        return false;
    }
    if (heater_c > w->start_c + HEATER_MIN_TEMP_DELTA) {
        w->tracking = false;
        return false;
    }
    return (uint32_t)(now_ms - w->start_ms) > (uint32_t)HEATER_RESPONSE_TIMEOUT_MS;
}
