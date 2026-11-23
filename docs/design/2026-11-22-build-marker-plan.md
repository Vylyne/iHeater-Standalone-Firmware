# Build Marker and Image CRC (UART build) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every `iheater_rev1_1_uart` image carries a 32-byte record at offset 0xC0. The record holds the build type, the versions, the commit SHA and a CRC-32 of the whole image, and `tools/link_flash.py` checks it before it sends anything.

**Architecture:**
- A `const` C struct in a `.build_info` section is placed right after `.isr_vector` by the UART linker script.
- A post-build step in `convert_to_bin.py`, using a new stdlib-only `tools/build_marker.py`, fills in the length, SHA, flags and CRC. It patches the `.elf` before any `.bin` is made from it.
- `link_flash.py` uses the same module to check images.

**Tech Stack:** C (gnu11), PlatformIO/SCons extra scripts, GNU objcopy, Python 3 stdlib (`struct`, `zlib`, `subprocess`, `unittest`).

**Spec:** `docs/design/2026-11-22-build-marker-design.md`

## Global Constraints

- Record layout, little-endian, at image offset 0xC0, 32 bytes. The Python struct format is `"<IHHHHHHIIIHH"`:

  | Offset | Field | Value |
  |---|---|---|
  | 0x00 | `magic` | `0x57464869` |
  | 0x04 | `record_version` | 1 |
  | 0x06 | `record_size` | 32 |
  | 0x08 | `build_type` | 1 |
  | 0x0A | `protocol_version` | `PROTO_VERSION` |
  | 0x0C | `fw_version` | `VERSION_MAJOR << 8 \| VERSION_MINOR` |
  | 0x0E | `fw_patch` | `VERSION_PATCH` |
  | 0x10 | `image_length` | the whole `.bin`, in bytes |
  | 0x14 | `image_crc32` | `zlib.crc32` of the image with bytes 0xD4..0xD7 zeroed |
  | 0x18 | `git_sha` | the first 8 hex digits of `HEAD`, as a number |
  | 0x1C | `flags` | bit 0 = dirty, bit 1 = no git |
  | 0x1E | reserved | 0 |

- Version string: `v{maj}.{min}.{patch}-{git_sha >> 4:07x}`, with `-dirty` added when bit 0 is set. With bit 1 set, it's `v{maj}.{min}.{patch}` only.
- The record is looked for only when `len(data) >= 0xE0`.
- Only the UART env changes. The other four `.bin`s stay byte-identical to the baseline taken in Task 2.
- UART image ≤ 30720 B.
- Gates: `pio run` (all 5 envs), `pio test -e native` and, new, `python -m unittest discover -s tools`. On Windows, the native tests need `export PATH="$HOME/scoop/apps/mingw/current/bin:$PATH"`.
- LF line endings. Canadian spelling. The en and ru READMEs stay in step.
- Commits: conventional subjects, on branch `feat/build-marker`, trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Do not push.

## Review Focus

1. **A marked image cut short, or with bytes added** (for example, padded with 0xFF by another tool). Expected: refused with a length mismatch, not treated as unmarked. Tests: `test_check_truncated`, `test_check_padded`.
2. **A build outside a git checkout** (a zip download, or no git on PATH). Expected: the build succeeds with flag bit 1 and SHA 0. Test: `test_git_info_not_a_repo`.
3. **A record with a newer version or size.** Expected: refused with the version or size named, never parsed as version 1. Tests: `test_check_record_version`, `test_check_record_size`.
4. **Patching twice, or patching an image whose CRC field is already set.** Expected: the same bytes as patching once. Test: `test_patch_idempotent`.
5. **The `.elf` and the `.bin` drifting apart** (ST-Link flashes the `.elf`). Expected: a `.bin` made from the patched `.elf` equals `Firmware/…bin`. Covered by Task 3, Step 4.

---

### Task 1: `tools/build_marker.py`

**Files:**
- Create: `tools/build_marker.py`
- Create: `tools/test_build_marker.py`
- Modify: `AGENTS.md` (the Gates block: add `python -m unittest discover -s tools  # tools tests (stdlib)`)

**Interfaces:**
- Produces:
  - Constants: `MAGIC = 0x57464869`, `RECORD_OFFSET = 0xC0`, `RECORD_SIZE = 32`, `RECORD_VERSION = 1`, `BUILD_UART = 1`, `FLAG_DIRTY = 1`, `FLAG_NO_GIT = 2`.
  - `class MarkerError(ValueError)`.
  - `@dataclass(frozen=True) class Record`, with fields in layout order: `record_version, record_size, build_type, protocol_version, fw_version, fw_patch, image_length, image_crc32, git_sha, flags` (all `int`).
  - `find_record(data: bytes) -> Record | None`: `None` when shorter than 0xE0 or the magic is absent.
  - `image_crc(data: bytes) -> int`: CRC-32 with the CRC field zeroed.
  - `check(data: bytes) -> Record`: raises `MarkerError` on the first failure, in this order:
    - no record;
    - `record_version`;
    - `record_size`;
    - `build_type`;
    - `image_length` ≠ `len(data)`;
    - CRC.
  - `patch(data: bytes, git_sha: int, flags: int) -> bytes`: needs the magic, version 1 and size 32, otherwise `MarkerError`. It sets the length, SHA and flags, then the CRC.
  - `version_string(rec: Record) -> str`.
  - `git_info(cwd: str) -> tuple[int, int]`: `(sha32, flags)`. It uses `git rev-parse HEAD` and `git diff --quiet HEAD`. Any `OSError` or non-zero `rev-parse` gives `(0, FLAG_NO_GIT)`.

- [ ] **Step 1: Write the failing tests in `tools/test_build_marker.py`**

Use a helper `make_image(size=1024, build_type=1, rv=1, rs=32)`. It returns bytes with SP `0x20001800` at 0, reset `0x08000101` at 4, zero filler to 0xC0, the record with `protocol_version=1, fw_version=0x0005, fw_patch=0` and the post-build fields 0, then the filler byte `0xA5` up to `size`.

```python
def test_find_none_short(self):      assert find_record(make_image()[:0xDF]) is None
def test_find_none_no_magic(self):   d = bytearray(make_image()); d[0xC0] ^= 1; assert find_record(bytes(d)) is None
def test_patch_then_check(self):
    p = patch(make_image(), 0x1A2B3C4D, 0); r = check(p)
    assert (r.image_length, r.git_sha, r.flags) == (1024, 0x1A2B3C4D, 0)
def test_crc_matches_zlib(self):
    p = patch(make_image(), 0x1A2B3C4D, 0); z = bytearray(p); z[0xD4:0xD8] = b"\0" * 4
    assert check(p).image_crc32 == zlib.crc32(bytes(z)) == image_crc(p)
def test_patch_idempotent(self):     p = patch(make_image(), 7, 1); assert patch(p, 7, 1) == p
def test_check_bad_crc(self):        # flip byte 0x200 of a patched image -> MarkerError, "CRC" in str(e)
def test_check_truncated(self):      # patched[:1000] -> MarkerError, "length" in str(e)
def test_check_padded(self):         # patched + b"\xff" * 16 -> MarkerError, "length" in str(e)
def test_check_build_type(self):     # make_image(build_type=2), patched -> MarkerError, "build type" in str(e)
def test_check_record_version(self): # rv=2 -> check raises "version"; patch raises MarkerError too
def test_check_record_size(self):    # rs=64 -> check raises "size"
def test_check_unmarked(self):       # unmarked image -> check raises MarkerError
def test_version_string(self):
    assert version_string(check(patch(make_image(), 0x1A2B3C4D, 0))) == "v0.5.0-1a2b3c4"
    assert version_string(check(patch(make_image(), 0x1A2B3C4D, FLAG_DIRTY))) == "v0.5.0-1a2b3c4-dirty"
    assert version_string(check(patch(make_image(), 0, FLAG_NO_GIT))) == "v0.5.0"
def test_git_info_not_a_repo(self):  # tempfile.TemporaryDirectory() -> (0, FLAG_NO_GIT)
def test_git_info_this_repo(self):   # repo root -> sha != 0 and not flags & FLAG_NO_GIT
```

- [ ] **Step 2: Run the tests and check that they fail**

Run: `python -m unittest discover -s tools -v`
Expected: an `ImportError` for `build_marker`.

- [ ] **Step 3: Implement `tools/build_marker.py`** to the Interfaces above

Stdlib only, with no PlatformIO imports. Use one `struct.Struct("<IHHHHHHIIIHH")` for both the parse and the pack.

- [ ] **Step 4: Run the tests and check that they pass**

Run: `python -m unittest discover -s tools -v`
Expected: all OK.

- [ ] **Step 5: Add the gate line to `AGENTS.md`, then commit**

```bash
git add tools/build_marker.py tools/test_build_marker.py AGENTS.md
git commit -m "feat(tools): build marker record parse, CRC and patch"
```

### Task 2: The record in the UART firmware

**Files:**
- Create: `Core/Inc/build_info.h`
- Create: `Core/Src/build_info.c`
- Modify: `Lib/LinkCore/link_regs.c:13` (remove `PROTO_VERSION`)
- Modify: `Lib/LinkCore/link_regs.h` (add `#define PROTO_VERSION 1u`)
- Modify: `ld/STM32F042F6_iheater_link.ld` (a new output section, and asserts)

**Interfaces:**
- Produces:
  - `typedef struct { uint32_t magic; uint16_t record_version, record_size, build_type, protocol_version, fw_version, fw_patch; uint32_t image_length, image_crc32, git_sha; uint16_t flags, reserved; } BuildInfo;`
  - `#define BUILD_INFO_MAGIC 0x57464869u`, `BUILD_INFO_VERSION 1u`, `BUILD_TYPE_UART 1u`.
  - `extern const BuildInfo g_build_info;`, declared under `#if INPUT_MODE == INPUT_MODE_UART`. Task 3 relies on the section name `.build_info`.

- [ ] **Step 1: Take a baseline before any change**

Run `pio run`, then copy `Firmware/*.bin` to the scratchpad as the baseline.
Expected: all five envs SUCCESS.

- [ ] **Step 2: Move `PROTO_VERSION` to `link_regs.h`, and add `build_info.h` and `build_info.c`**

In `build_info.h`, add `_Static_assert(sizeof(BuildInfo) == 32, …)`, plus one `offsetof` assert per field, at 0x00, 0x04, 0x06, 0x08, 0x0A, 0x0C, 0x0E, 0x10, 0x14, 0x18, 0x1C and 0x1E.

In `build_info.c`, the whole file is under the UART guard. It holds `const BuildInfo g_build_info __attribute__((used, section(".build_info"))) = { … };`, with the values from Global Constraints and the post-build fields 0.

- [ ] **Step 3: Add the linker section** to `ld/STM32F042F6_iheater_link.ld`, right after `.isr_vector`:

```ld
  .build_info :
  {
    KEEP(*(.build_info))
  } >FLASH
```

Then, before `/DISCARD/`, add:

```ld
  ASSERT(ADDR(.build_info) == ORIGIN(FLASH) + 0xC0, "build_info must start at image offset 0xC0")
  ASSERT(SIZEOF(.build_info) == 32, "build_info must be 32 bytes")
```

- [ ] **Step 4: Build and check the placement**

Run `pio run`. Then check the UART `.bin`: bytes 0xC0..0xC3 are `69 48 46 57`, and bytes 0xC4..0xCF are `01 00 20 00 01 00 01 00 05 00 00 00`. Also check that the other four `.bin`s are byte-identical to the baseline (`cmp`).
Expected: all SUCCESS, the bytes match, and `cmp` is silent.

- [ ] **Step 5: Run the native tests**

Run: `pio test -e native`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add Core/Inc/build_info.h Core/Src/build_info.c Lib/LinkCore/link_regs.c Lib/LinkCore/link_regs.h ld/STM32F042F6_iheater_link.ld
git commit -m "feat(link): build info record at 0xC0 in the UART image"
```

### Task 3: The post-build patch in `convert_to_bin.py`

**Files:**
- Modify: `convert_to_bin.py`

**Interfaces:**
- Consumes:
  - `build_marker.patch`, `check`, `git_info` and `RECORD_OFFSET`/`RECORD_SIZE` (Task 1);
  - the `.build_info` section (Task 2).

- [ ] **Step 1: Register a patch action before the existing objcopy post-action**

Gate it on the env's build flags defining `INPUT_MODE=INPUT_MODE_UART`. Add `$PROJECT_DIR/tools` to `sys.path` to import `build_marker`. The action function on `$BUILD_DIR/${PROGNAME}.elf`:
1. runs `$OBJCOPY -O binary <elf> <tmp.bin>`;
2. runs `patch(data, *git_info($PROJECT_DIR))`, which raises if the record is missing and so fails the build;
3. writes `patched[0xC0:0xE0]` to `<tmp.rec>`;
4. runs `$OBJCOPY --update-section .build_info=<tmp.rec> <elf>`;
5. prints `iHeater build marker: <version_string>, CRC 0x%08X`.

Any exception returns non-zero, so the build fails. `AddPostAction` runs in the order it's registered, so this has to come before the existing `Firmware/` objcopy.

- [ ] **Step 2: Register a check action after the existing objcopy** (UART env only)

It runs `check()` on `output_bin`, and fails the build on a `MarkerError`.

- [ ] **Step 3: Build**

Run: `pio run`
Expected: all five envs SUCCESS. The UART log shows the marker line.

- [ ] **Step 4: Check that the `.elf` and the `.bin`s match**

The following three must be byte-identical:
- `.pio/build/iheater_rev1_1_uart/firmware.bin`;
- `Firmware/iheater_rev1_1_uart_v0.5.0.bin`;
- a fresh `arm-none-eabi-objcopy -O binary` of the patched `.elf`.

`python -c "import sys; sys.path.insert(0,'tools'); import build_marker as b; print(b.version_string(b.check(open(sys.argv[1],'rb').read())))" Firmware/iheater_rev1_1_uart_v0.5.0.bin` must print the version line.

The other four `.bin`s are still the same as the Task 2 baseline.

- [ ] **Step 5: Run `pio run -e iheater_rev1_1_uart` again with no source change**

Expected: no rebuild, or an identical image. Patching twice must not break the CRC.

- [ ] **Step 6: Commit**

```bash
git add convert_to_bin.py
git commit -m "build: fill the UART build marker's length, SHA and CRC after linking"
```

### Task 4: `link_flash.py` checks the record, and docs

**Files:**
- Modify: `tools/link_flash.py` (`check_image` at lines 71–84, `main` around line 391, the module docstring's exit code 2 text)
- Modify: `tools/test_build_marker.py` (add `class LinkFlashCheckImage`)
- Modify: `CHANGELOG.md` (under Unreleased)
- Modify: `docs/en/README.md` and `docs/ru/README.md` (near the `link_flash.py` usage, around line 256)
- Modify: `AGENTS.md` (hard constraints: the record at 0xC0 in the UART build, and what the post-build step fills in)

**Interfaces:**
- Consumes: `build_marker.find_record`, `check`, `version_string` and `MarkerError` (Task 1).
- Produces:
  - `check_image(data: bytes) -> str`. It still raises `FlashError` for every existing reason, and for a `MarkerError` on a marked image.
  - It returns `"UART build <version_string>, protocol <P>, checksum OK"` for a marked image.
  - It returns `"warning: this image has no checksum or version"` for an unmarked one.
  - `main` prints the returned line before anything is sent.

- [ ] **Step 1: Write the failing tests**

`link_flash` imports `serial` and `pymodbus` lazily, so it can be imported in the tests.

```python
def test_marked_ok(self):    assert check_image(patch(make_image(), 0x1A2B3C4D, 0)) == "UART build v0.5.0-1a2b3c4, protocol 1, checksum OK"
def test_marked_bad_crc(self):   # flipped byte -> FlashError
def test_marked_pulse(self):     # build_type=2 patched -> FlashError
def test_unmarked_warns(self):   # make_image() with the magic cleared -> startswith("warning:")
def test_bad_sp_still_refused(self): # SP 0x10000000 -> FlashError (existing check still runs first)
```

- [ ] **Step 2: Run the tests and check that they fail**

Run: `python -m unittest discover -s tools -v`
Expected: the new tests fail (`check_image` returns `None`).

- [ ] **Step 3: Implement `check_image` and the print in `main`**

Also update the docstring's exit code 2 line to include "a marked image with a bad record, length or checksum".

- [ ] **Step 4: Run all the gates**

Run `python -m unittest discover -s tools -v`, `pio run` and `pio test -e native`.
Expected: all pass.

- [ ] **Step 5: Update the docs**

- CHANGELOG: one Unreleased bullet in the existing style. The UART image carries a build record at 0xC0 (build type, versions, commit SHA, CRC-32 of the image, filled in after linking). `tools/link_flash.py` checks it and refuses a damaged or non-UART image before sending anything.
- en and ru README: one matching sentence each, before the `link_flash.py` usage block.
- AGENTS.md: the hard constraint.

- [ ] **Step 6: Commit**

```bash
git add tools/link_flash.py tools/test_build_marker.py CHANGELOG.md docs/en/README.md docs/ru/README.md AGENTS.md
git commit -m "feat(tools): link_flash checks the build marker and CRC"
```

## Bench (owner, after Task 4)

1. Flash over ST-Link (`pio run -e iheater_rev1_1_uart -t upload`). Read 32 bytes at 0x080000C0, and compare them with bytes 0xC0..0xDF of the `.bin`.
2. Run `link_flash.py --enter` with the new `.bin`. It prints the version line and flashes.
3. Run `link_flash.py` with a copy that has one byte flipped. It exits 2 before opening the port.
