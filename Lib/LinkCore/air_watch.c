#include "air_watch.h"
#include "config.h"

void air_watch_init(AirWatch *w)
{
    w->last_target_c = 0.0f;
    w->peak_c = 0.0f;
    w->start_c = 0.0f;
    w->start_ms = 0;
    w->tracking = false;
    w->satisfied = false;
    w->faulted = false;
}

bool air_watch_tick(AirWatch *w, float target_c, float air_c, uint32_t now_ms)
{
    if (target_c != w->last_target_c) {
        if (w->last_target_c <= 0.0f || target_c <= 0.0f) {
            w->tracking = false;
            w->satisfied = false;
            w->faulted = false;
        }
        w->last_target_c = target_c;
    }
    if (w->faulted) {
        return true;
    }
    if (target_c <= 0.0f) {
        w->tracking = false;
        return false;
    }
    if (w->satisfied) {
        if (air_c > w->peak_c) {
            w->peak_c = air_c;
        }
        if (air_c < w->peak_c - AIR_DROP_REARM_C) {
            w->satisfied = false;
        } else {
            return false;
        }
    }
    if (air_c >= target_c - 5.0f) {
        w->satisfied = true;
        w->peak_c = air_c;
        w->tracking = false;
        return false;
    }
    if (!w->tracking) {
        w->start_c = air_c;
        w->start_ms = now_ms;
        w->tracking = true;
        return false;
    }
    if (air_c > w->start_c + AIR_MIN_TEMP_DELTA) {
        w->satisfied = true;
        w->peak_c = air_c;
        w->tracking = false;
        return false;
    }
    if ((uint32_t)(now_ms - w->start_ms) > (uint32_t)AIR_RESPONSE_TIMEOUT_MS) {
        w->faulted = true;
        w->tracking = false;
        return true;
    }
    return false;
}
