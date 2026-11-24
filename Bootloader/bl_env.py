"""Pre-build script of the link bootloader env (iheater_rev1_1_linkboot).

The env has no framework, so nothing adds the CMSIS headers. Take them from
the framework-stm32cubef0 package (listed in the env's platform_packages so it
is installed even when this env builds alone). Only the CMSIS core and device
headers: no HAL.

The bootloader has its own vector table and Reset_Handler and no C runtime
start-up, so the link uses no start files. libc and libgcc stay on the link
line, but nothing is taken from them: memcpy is local (bl_main.c) and nothing
divides. The map file is for checking that, and what went into the 2 KB.

Size (the image must fit 2048 B): link-time optimisation and no jump tables
(libgcc's switch helper and its tables cost more than compares here). LTO
needs the code generation flags again at link time.
"""
import os

Import("env")  # noqa: F821  (SCons)

cube = env.PioPlatform().get_package_dir("framework-stm32cubef0")  # noqa: F821
if not cube:
    raise SystemExit("link bootloader: package framework-stm32cubef0 is not installed")

size_flags = ["-flto", "-fno-jump-tables"]

env.Append(  # noqa: F821
    CCFLAGS=size_flags,
    CPPPATH=[
        os.path.join(cube, "Drivers", "CMSIS", "Include"),
        os.path.join(cube, "Drivers", "CMSIS", "Device", "ST", "STM32F0xx", "Include"),
    ],
    LINKFLAGS=size_flags + [
        "-ffunction-sections",
        "-fdata-sections",
        "-nostartfiles",
        "-Wl,-Map,${BUILD_DIR}/firmware.map",
    ],
)
