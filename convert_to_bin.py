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
output_bin = os.path.join(firmware_dir, f"{profile_name}_v{version_str}.bin")



# Убедимся, что папка Firmware существует
os.makedirs(firmware_dir, exist_ok=True)

# --- Build marker (UART link build only) -------------------------------
# The UART image carries a 32-byte build record at 0xC0. After linking we
# fill in its length, git SHA, flags and CRC-32 by patching the .elf itself,
# so PlatformIO's firmware.bin, the Firmware/ copy and ST-Link uploads of the
# .elf all carry identical bytes.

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
        rec = bm.check(patched)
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
            bm.check(f.read())
    except (bm.MarkerError, OSError) as e:
        print("ERROR: build marker check of %s failed: %s" % (output_bin, e))
        return 1
    return 0


uart_build = _is_uart_build()
if uart_build:
    import sys
    sys.path.insert(0, os.path.join(env.subst("$PROJECT_DIR"), "tools"))
    import build_marker as _bm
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

if uart_build:
    env.AddPostAction("$BUILD_DIR/${PROGNAME}.elf",
                      env.VerboseAction(_check_marker, "Checking build marker"))
