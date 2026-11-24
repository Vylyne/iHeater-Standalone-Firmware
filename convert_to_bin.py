Import("env")
import re
import os

# Путь к version.h
version_file = "Core/Inc/version.h"

# Значения по умолчанию
major = minor = patch = 0

# Ищем нужные define'ы в version.h
try:
    with open(version_file, "r") as f:
        for line in f:
            if "#define VERSION_MAJOR" in line:
                major = int(re.search(r"\d+", line).group())
            elif "#define VERSION_MINOR" in line:
                minor = int(re.search(r"\d+", line).group())
            elif "#define VERSION_PATCH" in line:
                patch = int(re.search(r"\d+", line).group())
except FileNotFoundError:
    print(f"WARNING: {version_file} not found, using version 0.0.0")

# Формируем имя файла
version_str = f"{major}.{minor}.{patch}"
firmware_dir = "Firmware"
profile_name = env.get("PIOENV", "unknown")


def _has_define(name):
    for d in env.ParseFlags(env["BUILD_FLAGS"]).get("CPPDEFINES", []):
        if (d[0] if isinstance(d, (list, tuple)) else str(d)) == name:
            return True
    return False


# The link bootloader (pages 0-1) has its own version, major.minor, in
# Lib/LinkBoot/linkboot.h: Firmware/<env>_v<major>.<minor>.bin.
linkboot_build = _has_define("LINKBOOT_BUILD")
if linkboot_build:
    lb_header = "Lib/LinkBoot/linkboot.h"
    with open(lb_header, "r") as f:
        lb_text = f.read()
    lb_ver = []
    for name in ("LB_VERSION_MAJOR", "LB_VERSION_MINOR"):
        m = re.search(r"^#define\s+%s\s+(\d+)\b" % name, lb_text, re.M)
        if m is None:
            raise SystemExit(f"ERROR: {name} not found in {lb_header}")
        lb_ver.append(m.group(1))
    version_str = ".".join(lb_ver)

output_bin = os.path.join(firmware_dir, f"{profile_name}_v{version_str}.bin")



# Убедимся, что папка Firmware существует
os.makedirs(firmware_dir, exist_ok=True)

# --- Build marker (UART link build and link bootloader only) -----------
# The UART app (behind the link bootloader) and the link bootloader each
# carry a 32-byte build record at 0xC0 (build types 2 and 3). After linking
# we fill in its length, git SHA, flags and CRC-32 by patching the .elf
# itself, so PlatformIO's firmware.bin, the Firmware/ copy and ST-Link
# uploads of the .elf all carry identical bytes.

def _is_uart_build():
    for d in env.ParseFlags(env["BUILD_FLAGS"]).get("CPPDEFINES", []):
        if isinstance(d, (list, tuple)):
            if len(d) == 2 and d[0] == "INPUT_MODE" and str(d[1]) == "INPUT_MODE_UART":
                return True
        elif str(d).replace(" ", "") == "INPUT_MODE=INPUT_MODE_UART":
            return True
    return False


def _patch_marker(target, source, env):
    import sys
    tools_dir = os.path.join(env.subst("$PROJECT_DIR"), "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import subprocess
    import build_marker as bm

    elf = str(target[0])
    build_dir = env.subst("$BUILD_DIR")
    tmp_bin = os.path.join(build_dir, "marker.tmp.bin")
    tmp_rec = os.path.join(build_dir, "marker.rec.bin")
    objcopy = env.subst("$OBJCOPY")
    try:
        subprocess.run([objcopy, "-O", "binary", elf, tmp_bin], check=True)
        with open(tmp_bin, "rb") as f:
            data = f.read()
        patched = bm.patch(data, _git_sha, _git_flags)
        with open(tmp_rec, "wb") as f:
            f.write(patched[bm.RECORD_OFFSET:bm.RECORD_OFFSET + bm.RECORD_SIZE])
        subprocess.run([objcopy, "--update-section", ".build_info=" + tmp_rec, elf],
                       check=True)
        rec = bm.check(patched, _build_types)
        print("iHeater build marker: %s, CRC 0x%08X"
              % (bm.version_string(rec), rec.image_crc32))
    except (bm.MarkerError, subprocess.CalledProcessError, OSError) as e:
        print("ERROR: build marker patch failed: %s" % e)
        return 1
    return 0


def _check_marker(target, source, env):
    import sys
    tools_dir = os.path.join(env.subst("$PROJECT_DIR"), "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import build_marker as bm
    try:
        with open(output_bin, "rb") as f:
            bm.check(f.read(), _build_types)
    except (bm.MarkerError, OSError) as e:
        print("ERROR: build marker check of %s failed: %s" % (output_bin, e))
        return 1
    return 0


uart_build = _is_uart_build()
marker_build = uart_build or linkboot_build
if marker_build:
    import sys
    sys.path.insert(0, os.path.join(env.subst("$PROJECT_DIR"), "tools"))
    import build_marker as _bm
    _build_types = (_bm.BUILD_LINKBOOT,) if linkboot_build else (_bm.BUILD_UART_LINKBOOT,)
    # Git state is an input of the .elf, so a new SHA or dirty state forces a
    # relink, a re-patch and fresh .bin files; a no-change rebuild does nothing.
    _git_sha, _git_flags = _bm.git_info(env.subst("$PROJECT_DIR"))
    env.Depends("$BUILD_DIR/${PROGNAME}.elf",
                env.Value("%08x:%d" % (_git_sha, _git_flags)))
    env.AddPostAction("$BUILD_DIR/${PROGNAME}.elf",
                      env.VerboseAction(_patch_marker, "Patching build marker"))

env.AddPostAction(
    "$BUILD_DIR/${PROGNAME}.elf",
    env.VerboseAction(" ".join([
        "$OBJCOPY", "-O", "binary",
        "$BUILD_DIR/${PROGNAME}.elf", output_bin
    ]), f"Creating {output_bin}")
)

if marker_build:
    env.AddPostAction("$BUILD_DIR/${PROGNAME}.elf",
                      env.VerboseAction(_check_marker, "Checking build marker"))


# --- Combined image (UART build only) ------------------------------------
# For the first install over SWD or the ROM bootloader: the link bootloader
# padded to 2 KB, then the app, as one image for 0x08000000. Flashers send
# the app-only .bin over the link. Uses whatever the bootloader env last
# built, so build iheater_rev1_1_linkboot first (it comes first in
# platformio.ini, so a plain `pio run` does).
output_full_bin = os.path.join(firmware_dir, f"{profile_name}_full_v{version_str}.bin")


def _combine_image(target, source, env):
    import sys
    tools_dir = os.path.join(env.subst("$PROJECT_DIR"), "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import build_marker as bm
    bl_bin = os.path.join(env.subst("$PROJECT_BUILD_DIR"), "iheater_rev1_1_linkboot",
                          "firmware.bin")
    # Never leave a combined image of an older app behind.
    if os.path.isfile(output_full_bin):
        os.remove(output_full_bin)
    if not os.path.isfile(bl_bin):
        print("WARNING: %s not found, no combined image; run "
              "`pio run -e iheater_rev1_1_linkboot` first" % bl_bin)
        return 0
    try:
        with open(bl_bin, "rb") as f:
            bl = f.read()
        with open(output_bin, "rb") as f:
            app = f.read()
        full = bm.combine(bl, app)
        with open(output_full_bin, "wb") as f:
            f.write(full)
        with open(output_full_bin, "rb") as f:
            bl_rec, app_rec = bm.check_combined(f.read())
        print("iHeater combined image: %s (bootloader v%d.%d, git %s; app %s, git %s)"
              % (output_full_bin, bl_rec.fw_version >> 8, bl_rec.fw_version & 0xFF,
                 "%08x" % bl_rec.git_sha, bm.version_string(app_rec), "%08x" % app_rec.git_sha))
        if bl_rec.git_sha != app_rec.git_sha:
            print("WARNING: the bootloader (git %s) and the app (git %s) were built from "
                  "different commits; rebuild iheater_rev1_1_linkboot if that is not intended"
                  % ("%08x" % bl_rec.git_sha, "%08x" % app_rec.git_sha))
    except (bm.MarkerError, OSError) as e:
        print("ERROR: combined image %s failed: %s" % (output_full_bin, e))
        return 1
    return 0


if uart_build:
    env.AddPostAction("$BUILD_DIR/${PROGNAME}.elf",
                      env.VerboseAction(_combine_image, "Creating combined image"))
