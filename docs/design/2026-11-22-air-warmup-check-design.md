# Air warm-up check (UART build) — design

Status: draft, awaiting approval.

## Why

In the UART build the air-response check trips fault 0x01 (`ERROR_FAULT_TEMP_TIMEOUT`) mid-print when the chamber levels off more than 5 °C below the target. The heater is working; it has reached the most it can deliver with full fan airflow. The Remote then clears 0x01, the board resets and heats again, and the check trips again about 30 minutes later, until the 3 remote clears are spent and the chamber cools.

Today's rule (all builds, `Core/Src/main.c`): while `air_temp < air_target - 5`, the air must gain `AIR_MIN_TEMP_DELTA` (1 °C) every `AIR_RESPONSE_TIMEOUT_MS` (30 min). After each gain the window restarts, so a plateau below target always faults.

## Goal

The UART build checks the air once per target, during warm-up, and never faults on a plateau.

## Non-goals

- Other builds keep today's rule unchanged.
- No change to `AIR_MIN_TEMP_DELTA`, `AIR_RESPONSE_TIMEOUT_MS`, the 5 °C band, the fault code, or the fault table.
- No "cannot reach target" flag or register (could come later with the settings work).
- No change to the remote-clear limit.

## Approaches

1. **Warm-up only (chosen).** After the target changes, the air must gain 1 °C within the timeout once; then the check stays satisfied until the target changes again. It still catches "the heater runs but the chamber never warms" (a dead element, a blown fuse, an air thermistor outside the chamber).
2. Warm-up only plus a "cannot reach target" register for Klipper. Deferred: more surface, and the Remote can infer it from `air_temp` and `air_target`.
3. Longer timeout only. Rejected: a plateau still faults, just later.

## Design

- New HAL-free module `Lib/LinkCore/air_watch.{c,h}` with native tests (`test/test_air_watch`).
- The state is: the last target seen, a satisfied flag, a tracking flag, the start time and the start temperature.
- One call per loop pass: `air_watch_tick(watch, target_c, air_c, now_ms)` returns true when the fault must be raised.
  - A target **value** change (including 0 → X, or X → Y) re-arms the check. Rewriting the same value does not.
  - Target 0 means not heating: nothing is tracked.
  - Air at or above `target - 5`: not tracked, and the check counts as satisfied (warm-up done).
  - Otherwise, while not yet satisfied: start tracking at the current air temperature, satisfied once the air exceeds the start temperature by `AIR_MIN_TEMP_DELTA`, fault once `AIR_RESPONSE_TIMEOUT_MS` passes without that.
  - Once satisfied, it never faults until the target value changes.
  - Timing uses unsigned subtraction, so it is safe across the `HAL_GetTick` wrap.
- `main.c`: under `#if INPUT_MODE == INPUT_MODE_UART` the existing air block is replaced by a call to the module. The fault path (save 0x01, reset) is unchanged. All other builds compile the existing code.
- The check re-arms after every reset, because the board boots with target 0. So a clear followed by a new target gets one fresh warm-up window, as today.

## What stays protecting the hardware

- The heater checks: overheat 0x06 and no-response 0x02. The heater PID is capped at `MAX_TEMP`.
- Air overheat 0x07, the thermistor open checks 0x04 and 0x05, and the KSD thermal cut-off.

## Tests

- Plateau below target after an initial rise: no fault, even after hours.
- No rise within the timeout after a new target: fault.
- Rewriting the same target does not re-arm; a different target does.
- Air already within 5 °C when the target is set: no tracking, no fault.
- Air drops (door opened) after warm-up was satisfied: no fault.
- Behaviour across a tick wrap.
- Target 0 never faults.

## Docs

- `CHANGELOG.md` Unreleased.
- The en/ru README "Working with iHeater Remote" section: one line on the warm-up-only air check.
- This design doc.
