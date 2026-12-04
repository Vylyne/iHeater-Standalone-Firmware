# Heater response check (fault 0x02)

## Problem

Fault 0x02 (`ERROR_FAULT_HEATER_NORESP`) tripped often in the field, including the moment Klipper turned heating on at print start, which then aborted the print. The check (upstream code, all builds) was: while PWM is above `HEATER_MIN_PWM` (80 %), the heater must rise `HEATER_MIN_TEMP_DELTA` (0.1 °C) within `HEATER_RESPONSE_TIMEOUT_MS` (30 min); a rise re-arms it from the new temperature.

Two causes:

1. **Stale state across heat-off.** The whole check sat under `mode != MODE_TEMP_0`, with no reset when the mode was 0. Heat turned off while tracking (likely at full power) kept the start time and the hot start temperature. Heat turned on again more than 30 min later compared a cold heater with the old hot one and faulted on the first pass.
2. **Unreachable setpoint.** The inner PID's gain (Kp 3800) holds PWM at 100 % whenever the heater is even slightly below its setpoint, and the setpoint can reach `MAX_TEMP` (110 °C). A healthy heater that levels off below it at full power (airflow, large chamber, supply voltage, a self-limiting element) faulted 30 min later.

## Design

The check moves to `Lib/HeaterWatch/` (HAL-free, native tests in `test/test_heater_watch/`), used by every build:

```c
bool heater_watch_tick(HeaterWatch *w, bool heating, float pwm_pct,
                       float heater_c, float air_c, uint32_t now_ms);
```

Tracking is dropped (and nothing faults) when any of these holds:

- `heating` is false: `main.c` passes false in `MODE_0` and the calibration steps, where the heater is forced off and `pwm` keeps its last value;
- `pwm_pct <= HEATER_MIN_PWM`;
- `heater_c >= air_c + HEATER_HOT_DELTA_C` (15 °C).

Otherwise the old rule is unchanged: start at the current heater temperature; a rise above start + 0.1 °C re-arms; no rise for more than 30 min returns true, and `main.c` latches 0x02 and resets as before.

## Safety

- **Dead element, open fuse or failed MOSFET:** the heater cools towards the air at full power; once within 15 °C of the air it is tracked and faults 30 min later.
- **Heater thermistor off the heater:** it reads near the air and is tracked as before.
- **What the check no longer covers:** a heater that holds more than 15 °C above the air at full power. That heater is receiving power and reading it, which is what the check is for. Overheat (0x06, `MAX_TEMP + 10`) and the air checks are unchanged. A thermistor that has come loose but still sits in the heater's hot outflow was already mostly missed by the old check, which passed on any 0.1 °C creep.
- Fault 0x02 stays local-clear only (`FAULT_TABLE` unchanged). No new path turns the heater on.

## Bench check

Flash the UART build, heat to a target, set the target to 0 while the PWM is high, wait more than 30 min, set the target again: no fault. With the element unplugged (or the PWM held at 100 % with the heater cooling), fault 0x02 still trips within 30 min once the heater is within 15 °C of the air.
