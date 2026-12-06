# .config validation and export

**English** · [简体中文完整规范](zh-CN/config-validation.md)

The validator compares a Kconfig `.config` with the symbol map and the resolved hardware description. Use the map and YAML from the same generation run.

```sh
python config_validator.py kconfig_out/.config --map kconfig_out/hw_kconfig_map.json --yaml-entry boards.yaml -o config_export
```

Use `--resolved hw_resolved.yaml` instead of `--yaml-entry boards.yaml` if generation used the resolved YAML dump.

## Validation checks

The validator detects unknown or duplicate symbols, invalid scalar values, conflicts with fixed defaults, invalid enum selections, and invalid pin components. It also checks parent enable symbols and dependencies between board devices and their selected peripherals. It understands assignments such as `CONFIG_FOO=y` and disabled boolean entries such as `# CONFIG_FOO is not set`.

The validator evaluates simple `condition` comparisons used by the example. Full evaluation of complex boolean conditions and `depends_on` expressions remains open.

Use `--json-report PATH` to write diagnostics as JSON. Warnings allow export and return exit status `2`. Use `--warnings-as-errors` to fail validation on warnings and prevent export.

## Exported files

| File | Purpose |
| --- | --- |
| `hw_config.h` | Configuration header for C and C++. |
| `hw_config.json` | Effective configuration as structured data. |
| `hw_config.cmake` | Configuration variables for CMake. |

The `-o` option selects the export directory, which defaults to `config_export`. [Quick start](../README.md#quick-start)

## Using the C header

Generate and validate `.config` before configuring the firmware build. Keep `hw_config.h` and `hw_config.cmake` from the same export. Add `config_export` to the include path of each C or C++ target that reads the hardware configuration. For a build outside CMake, pass the equivalent include-directory option to your compiler. [Quick start](../README.md#quick-start)

```c
#include "hw_config.h"

unsigned board_gps_baud(void)
{
#if HW_BOARD_GPS_MODULE_ENABLE
    return HW_BOARD_GPS_UART_BAUD_RATE;
#else
    return 0;
#endif
}
```

Boolean symbols are macros with values `0` or `1`. Use `#if` to test them. Scalars become numeric or string macros. Compound values may be represented by individual symbols or comments. The header supplies compile-time configuration. Your firmware sources provide the code linked into the executable.

## CMake usage

With `meta.cpu` set, `hw_config.cmake` exports the CPU architecture, feature flags, and a pair of CMake option lists for each toolchain. [CPU fields](yaml-format.md#cpu-target)

| CMake compiler ID | Compile options | Link options |
| --- | --- | --- |
| `GNU` (Arm GCC) | `HW_CPU_GNU_COMPILE_OPTIONS` | `HW_CPU_GNU_LINK_OPTIONS` for `arm-none-eabi-gcc` |
| `ARMClang` (Arm Compiler 6) | `HW_CPU_ARMCLANG_COMPILE_OPTIONS` | `HW_CPU_ARMCLANG_LINK_OPTIONS` for `armlink` |
| `IAR` (EWARM) | `HW_CPU_IAR_COMPILE_OPTIONS` | `HW_CPU_IAR_LINK_OPTIONS` for `ilinkarm` |

Export into `config_export` inside the CMake build directory, or pass an alternate directory with `-DKYTE_CONFIG_DIR=/path/to/config_export`. The following example expects a project toolchain file that selects and configures the compilers before `project()` runs, and board-specific source files and a linker script. Select `C`, `CXX`, and `ASM` according to the languages in your firmware.

```cmake
cmake_minimum_required(VERSION 3.21)
project(firmware LANGUAGES C CXX ASM)

set(KYTE_CONFIG_DIR "${CMAKE_CURRENT_BINARY_DIR}/config_export" CACHE PATH "Kyte export directory")
set(BOARD_LINKER_SCRIPT "" CACHE STRING "Board linker configuration")
include("${KYTE_CONFIG_DIR}/hw_config.cmake")

add_executable(firmware src/main.c src/startup.S)
kyte_configure_firmware(firmware LINKER_SCRIPT "${BOARD_LINKER_SCRIPT}")
```

```sh
cmake -S . -B build -DCMAKE_TOOLCHAIN_FILE=cmake/arm-gcc.cmake \
  -DBOARD_LINKER_SCRIPT=ld/stm32f407.ld
cmake --build build --verbose
```

`kyte_configure_firmware()` adds the generated header's directory and the CPU options for each enabled language. It passes `LINKER_SCRIPT` as `-T` for GNU, `--scatter` for Arm Compiler 6, or `--config` for IAR. Use a linker file in the format of the selected toolchain (`.ld`, `.sct`, or `.icf`) and the corresponding startup source. A relative script path is resolved from the calling source directory. The script is also a link dependency for Makefile and Ninja generators.

Add per-target options through `C_OPTIONS`, `CXX_OPTIONS`, `ASM_OPTIONS`, and `LINK_OPTIONS`. The helper selects CPU options for GNU and Arm Clang assemblers. Supply `ASM_OPTIONS` or set the toolchain's `CMAKE_ASM_FLAGS` when using a separate assembler such as IAR `iasmarm`. A library target can use the same header directory via `target_include_directories()` and the exported per-toolchain lists via `target_compile_options()`.

During configuration the helper prints compiler paths, IDs and versions, global flags, the per-language options it applies, the link driver and target link options, and the linker script path. It warns about missing CPU metadata, a missing linker script, and assemblers needing project options. The verbose build shows the final commands, including configuration-specific and transitive flags.

Apply a compatible floating-point calling convention to every linked object and library. With IAR, `soft` and `softfp` both use `--aapcs=std`, and `hard` uses `--aapcs=vfp`. For Cortex-M55 with integer-only MVE and a non-`soft` ABI, Kyte leaves the IAR option lists empty and exports `HW_CPU_IAR_UNSUPPORTED_REASON`. [Arm Compiler 6 reference](https://support.arm.com/documentation/101754/0624) · [IAR EWARM development guide](https://updates.iar.com/FileStore/STANDARD/001/003/793/arm/doc/EWARM_DevelopmentGuide.ENU.pdf)

Use the MCU's startup files and the toolchain's linker configuration for its memory layout. Use `HW_CPU_MPU`, `HW_CPU_ICACHE`, and `HW_CPU_DCACHE` to select initialization code.
