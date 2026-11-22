# Air Warm-up Check (UART build) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In the UART build, check that the air warms once per target change, instead of requiring a 1 °C gain every 30 min until the air is within 5 °C of the target, so a plateau below target no longer trips fault 0x01.

**Architecture:** A HAL-free module `Lib/LinkCore/air_watch.{c,h}` holds the warm-up check state and decides when to fault, with Unity native tests. `Core/Src/main.c` calls it under `#if INPUT_MODE == INPUT_MODE_UART`; other builds compile today's code.

**Tech Stack:** C (gnu11), STM32Cube HAL, PlatformIO, Unity (`pio test -e native`).

**Spec:** `docs/design/2026-11-22-air-warmup-check-design.md`

## Global Constraints

- Only the UART build changes behaviour. The other four envs (`iheater_rev1_0`, `iheater_rev1_1`, `idryer_rev1_1`, `iheater_rev1_1_pulse`) must compile exactly today's air check.
- Constants are unchanged and come from `Core/Inc/config.h`: `AIR_MIN_TEMP_DELTA` (1.0f) and `AIR_RESPONSE_TIMEOUT_MS` (1000 * 60 * 30). The band is 5.0 °C, as in today's `air_temp >= air_target - 5.0f`.
- The fault path is unchanged: `SaveErrorCode(ERROR_FAULT_TEMP_TIMEOUT); NVIC_SystemReset();`. No change to `FAULT_TABLE`.
- Gates: `pio run` (all 5 envs) and `pio test -e native` (all pass). On Windows the native tests need `export PATH="$HOME/scoop/apps/mingw/current/bin:$PATH"`.
- UART image ≤ 30720 B.
- LF line endings; Canadian spelling in new English text; en and ru READMEs stay in step.
- Commits: conventional subjects, on branch `feature/air-warmup-check`, trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Do not push.

## Review Focus

1. **The Remote rewrites the same target every poll.** That must not re-arm the check; only a change of value does. Targets arrive in tenths of °C, so exact float equality is sound. Test: `test_same_target_rewrite_does_not_rearm`.
2. **Air drops after warm-up (door opened, fan surge).** Expected: no fault until the target changes. Test: `test_drop_after_satisfied_no_fault`.
3. **`HAL_GetTick` wraps (49.7 days).** Elapsed time must use unsigned subtraction. Test: `test_tick_wrap`.
4. **Once the timeout fires, the result must stay faulted.** It must not quietly re-arm on the next call if main has not reset yet. Expected: it keeps returning true until the target value changes. Test: `test_fault_latches_until_target_change`.
5. **Target 0, or the hold expiry dropping the target to 0, mid-tracking.** Expected: no fault. A later non-zero target re-arms the check from the start. Test: `test_target_zero_never_faults`.

---

### Task 1: `air_watch` module with native tests

**Files:**
- Create: `Lib/LinkCore/air_watch.h`, `Lib/LinkCore/air_watch.c`
- Test: `test/test_air_watch/test_main.c` (same layout as `test/test_link_state/test_main.c`: `#include <unity.h>`, `"config.h"`, the header, empty `setUp`/`tearDown`, `main` with `UNITY_BEGIN`/`RUN_TEST`/`UNITY_END`)

**Interfaces:**
- Produces:
  ```c
  typedef struct {
      float last_target_c;   /* target value last seen; a different value re-arms */
      float start_c;         /* air temperature when tracking started */
      uint32_t start_ms;
      bool tracking, satisfied, faulted;
  } AirWatch;
  void air_watch_init(AirWatch *w);   /* last_target_c = 0, all flags false */
  /* Call once per loop pass. Returns true when fault 0x01 must be raised. */
  bool air_watch_tick(AirWatch *w, float target_c, float air_c, uint32_t now_ms);
  ```
- Rules for `air_watch_tick`, in order:
  1. If `target_c != last_target_c`: store it and clear `tracking`, `satisfied` and `faulted`.
  2. If `faulted`: return true.
  3. If `target_c <= 0`: clear `tracking`; return false.
  4. If `satisfied`: return false.
  5. If `air_c >= target_c - 5.0f`: set `satisfied`, clear `tracking`; return false.
  6. If not `tracking`: start (`start_c = air_c`, `start_ms = now_ms`, `tracking = true`); return false.
  7. If `air_c > start_c + AIR_MIN_TEMP_DELTA`: set `satisfied`, clear `tracking`; return false.
  8. If `(uint32_t)(now_ms - start_ms) > AIR_RESPONSE_TIMEOUT_MS`: set `faulted`, clear `tracking`; return true.
  9. Otherwise return false.

- [ ] **Step 1: Write the failing tests** in `test/test_air_watch/test_main.c`. Let `T = AIR_RESPONSE_TIMEOUT_MS`. Each test calls `air_watch_init` first.
  - `test_target_zero_never_faults`: `tick(0, 20, 0)` and `tick(0, 20, 10*T)` are both false. Then `tick(60, 20, 1000)` is false (tracking starts), `tick(0, 20, 1000+T+1)` is false, `tick(60, 20, 1000+T+2)` is false (re-armed, tracking starts at `1000+T+2`), and `tick(60, 20, 1000+2*T+2)` is false. `tick(60, 20, 1000+2*T+3)` is true.
  - `test_no_rise_faults_after_timeout`: `tick(60, 20, 0)` false; `tick(60, 20.5, T)` false; `tick(60, 20.5, T+1)` true.
  - `test_rise_then_plateau_never_faults`: `tick(60, 20, 0)` false; `tick(60, 21.1, 1000)` false; then `tick(60, 21.1, 1000 + k*T)` false for k = 1..10. `satisfied` is true.
  - `test_same_target_rewrite_does_not_rearm`: satisfy at target 60 as above, then 100 calls of `tick(60, 21.1, 2000 + k*T)` are all false.
  - `test_new_target_rearms`: satisfy at 60; `tick(70, 21.1, 5000)` false (tracking starts, `satisfied` false); `tick(70, 21.1, 5000+T+1)` true.
  - `test_within_band_satisfies`: `tick(60, 55.0, 0)` false and `satisfied` is true; `tick(60, 30, 10*T)` false.
  - `test_drop_after_satisfied_no_fault`: `tick(60, 56, 0)` (satisfied); `tick(60, 40, 1)` false; `tick(60, 40, 5*T)` false.
  - `test_fault_latches_until_target_change`: drive to the fault as in `test_no_rise_faults_after_timeout`; `tick(60, 30, T+2)` is still true; `tick(0, 30, T+3)` false; `tick(60, 30, T+4)` false (re-armed).
  - `test_tick_wrap`: `tick(60, 20, 0xFFFFF000u)` false; `tick(60, 20, 0xFFFFF000u + T)` false (wrapped); `tick(60, 20, 0xFFFFF000u + T + 1)` true.

- [ ] **Step 2: Run them to verify they fail.** Run `pio test -e native -f test_air_watch`. Expected: a compile failure, `air_watch.h` not found.

- [ ] **Step 3: Implement `air_watch.c` and `air_watch.h`** per the rules above. Include `config.h` for the two constants, in the same style as the other `Lib/LinkCore` files.

- [ ] **Step 4: Run the full native suite.** Run `pio test -e native`. Expected: all suites pass, including `test_air_watch` (9 tests).

- [ ] **Step 5: Commit**

```bash
git add Lib/LinkCore/air_watch.c Lib/LinkCore/air_watch.h test/test_air_watch/test_main.c
git commit -m "feat(link): warm-up-only air check module"
```

### Task 2: Wire into `main.c` (UART build), plus docs

**Files:**
- Modify: `Core/Src/main.c`. Add the include near the other link includes (lines 32-33). The air-response block is at about lines 570-603, from `if (!air_fault && mode != MODE_TEMP_0)` up to but not including `if (air_fault)`.
- Modify: `CHANGELOG.md` (Unreleased); `docs/en/README.md` and `docs/ru/README.md` ("Faults and remote clearing" / "Ошибки и удалённый сброс").
- Modify: `docs/design/2026-11-22-air-warmup-check-design.md`: change the status to `approved`.

**Interfaces:**
- Consumes: `air_watch_init`, `air_watch_tick` (Task 1); `LinkApp_AirTarget()` (existing, returns 0 when there is no target).

- [ ] **Step 1: In `main.c`, under `#if INPUT_MODE == INPUT_MODE_UART`:**
  - Include `"air_watch.h"`.
  - Declare a file-scope `static AirWatch air_watch;`.
  - Call `air_watch_init(&air_watch);` once, before the main `while (1)` (next to the `link_uart_flush()` call).
  - Replace the air-response block with `if (air_watch_tick(&air_watch, LinkApp_AirTarget(), air_temp, HAL_GetTick())) { air_fault = true; }`.
  - Keep today's block verbatim in the `#else` branch. The `if (air_fault)` fault path that follows stays shared and unchanged.

- [ ] **Step 2: Build every env.** Run `pio run`. Expected: 5/5 succeed. Note the UART image size (it was 26260 B); it must be ≤ 30720 B.

- [ ] **Step 3: Docs.**
  - CHANGELOG Unreleased: add one bullet in the existing style: "UART build: the air-response check (fault 0x01) runs once per target change: after a new target the air must rise 1 °C within 30 min; a chamber that levels off below target no longer faults".
  - Add the same rule in one sentence each to the en and ru READMEs, in the faults section of the UART chapter.

- [ ] **Step 4: Run the gates.** Run `pio run` and `pio test -e native`. Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add Core/Src/main.c CHANGELOG.md docs/en/README.md docs/ru/README.md docs/design/2026-11-22-air-warmup-check-design.md
git commit -m "feat(link): UART build checks air warm-up once per target"
```

## Bench check (owner)

- Set a target the chamber can't reach. It should hold below the target past 30 min with no 0x01.
- Unplug the heater mains with a fresh target. 0x01 should fire 30 min later (0x02 may fire first).
