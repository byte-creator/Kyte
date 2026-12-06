# Kyte

**English** · [简体中文](README.zh-CN.md)

Kyte converts YAML descriptions of board devices and MCU peripherals into Kconfig. It validates the resulting `.config` and exports a C header, JSON data, and a CMake include file.

```text
Hardware YAML → validate and resolve → Kconfig → .config → validate and export
```

The STM32F407 example starts at [`boards.yaml`](boards.yaml), which loads [`stm32f407.yaml`](stm32f407.yaml) through `meta.mcu_ref`. You can pass the board file by itself to the validator and generator.

## Quick start

Run the commands from the repository root. Kyte requires Python 3.10 or later and PyYAML. This example also uses `kconfiglib` to write a `.config` with the default settings.

### Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install PyYAML kconfiglib
```

If PowerShell blocks the activation script, use `.\.venv\Scripts\python.exe` in place of `python` in the commands below.

### macOS and Linux

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install PyYAML kconfiglib
```

### Generate and export

The following commands work on all three platforms. The third command runs Kconfig from `kconfig_out` so it can load the files referenced by relative `source` paths.

```sh
python yaml_validator.py boards.yaml
python yaml_to_kconfig.py boards.yaml -o kconfig_out
python -c "import os; import kconfiglib; os.chdir('kconfig_out'); kconfiglib.Kconfig().write_config()"
python config_validator.py kconfig_out/.config --map kconfig_out/hw_kconfig_map.json --yaml-entry boards.yaml -o config_export
```

With the example defaults, the last command prints `Validation finished: 0 fatal, 0 error(s), 0 warning(s).` and writes the exports below.

| Path | Purpose |
| --- | --- |
| `kconfig_out/Kconfig` | Kconfig entry point. `Kconfig.board` groups board devices, and the MCU files group peripherals by `meta.kind`. |
| `kconfig_out/hw_kconfig_map.json` | Maps Kconfig symbols to YAML paths. Use the map from the same generation run as the Kconfig files. |
| `kconfig_out/.config` | Configuration saved by `kconfiglib` or another Kconfig frontend. |
| `config_export/hw_config.h` | C/C++ configuration header. |
| `config_export/hw_config.json` | Structured configuration for scripts and other tools. |
| `config_export/hw_config.cmake` | Configuration that a CMake project can load with `include()`. |

See how to include `hw_config.h`, apply the generated options to a firmware target, and check the linker script and build diagnostics. [C and C++ integration](docs/config-validation.md#using-the-c-header) · [CMake integration](docs/config-validation.md#cmake-usage)

To configure the board interactively, launch the menuconfig frontend provided by your RTOS or build system from `kconfig_out`. Open `Kconfig`, save the result as `kconfig_out/.config`, and run the validation command above from the repository root.

## Edit the hardware description

- Define board devices, the MCU, and bus bindings in [`boards.yaml`](boards.yaml).
- Define MCU peripheral instances in [`stm32f407.yaml`](stm32f407.yaml). Board devices and peripherals reuse templates from [`devices_types.yaml`](devices_types.yaml) and [`peripheral_types.yaml`](peripheral_types.yaml), respectively.
- Use `$extends` to inherit a template, `$ref` to reference a node, and `$override` to change fields locally. File paths are relative to the YAML file containing the reference. Use `/` in shared YAML. The portion after `#` identifies the YAML node, as in `stm32f407.yaml#/peripherals/uart1`.
- After editing YAML, validate it and regenerate Kconfig and `.config`. Use the corresponding symbol map and YAML when exporting.

## Use resolved YAML

A resolved YAML file contains the result of inheritance, references, and overrides. You can inspect the effective hardware description and reuse it as input to both tools.

```sh
python yaml_validator.py boards.yaml --dump-resolved hw_resolved.yaml
python yaml_to_kconfig.py hw_resolved.yaml --from-resolved -o kconfig_out
```

Write `.config` using the quick-start command, then validate it against the same resolved YAML.

```sh
python config_validator.py kconfig_out/.config --map kconfig_out/hw_kconfig_map.json --resolved hw_resolved.yaml -o config_export
```

If an older resolved file contains board overrides with explicit `kconfig_symbol` values, run `--dump-resolved` again from the original YAML to preserve the symbol metadata.

## Command options and diagnostics

| Command | Option | Effect |
| --- | --- | --- |
| `yaml_validator.py` | `--strict` | Treats selected advisory diagnostics as errors. The generator also accepts this option when reading raw YAML. |
| `yaml_validator.py` | `--json` | Prints diagnostics as JSON to standard output. |
| `yaml_validator.py` | `--max-errors N` | Limits the number of errors in the text report. `0` removes the limit. |
| `yaml_to_kconfig.py` | `-o DIR` | Selects the directory for Kconfig files and the symbol map. |
| `config_validator.py` | `--yaml-entry PATH` / `--resolved PATH` | Selects raw or resolved YAML. Repeat `--yaml-entry` to supply multiple inputs. |
| `config_validator.py` | `--json-report PATH` | Writes JSON diagnostics to a file. |
| `config_validator.py` | `--warnings-as-errors` | Treats warnings as errors and prevents export. |
| Both validators | `--no-color` | Disables ANSI colors in diagnostics. |

Both validators return `0` on a clean run, `1` on validation errors, and `2` when there are warnings only. Exit code `3` indicates a failure writing resolved YAML or an internal error in the `.config` validator. Warnings alone allow `.config` export. Diagnostics identify the rule and, where applicable, the symbol, YAML path, and `.config` line. Run each script with `--help` for its complete option list.

## Tests

```sh
python -m unittest discover -s tests -v
```

The CI matrix covers Python 3.10 and 3.14 on Windows, macOS, and Linux. Tests cover references, overrides, symbol maps, Unicode paths, and agreement between the two generation routes. With `kconfiglib` installed, the tests also generate `.config` from the example Kconfig and check validation and export. [CI workflow](.github/workflows/tests.yml)

## Documentation and current limits

| Guide | Contents |
| --- | --- |
| [Hardware YAML format](docs/yaml-format.md) | File structure, inheritance, references, overrides, fields, and resources. |
| [YAML validation](docs/yaml-validation.md) | Validation phases, diagnostics, and severity. |
| [Kconfig generation](docs/kconfig-generation.md) | Type mapping, symbol names, grouping, dependencies, and generated files. |
| [.config validation](docs/config-validation.md) | Configuration values, parent enables, bus dependencies, and export. |

Each guide links to the corresponding detailed Chinese specification. The `.config` validator supports the simple `condition` comparisons used in the example. Evaluation of complex boolean conditions and `depends_on` expressions is partial. Full `select` cycle detection remains open. C exports represent compound values such as pins primarily through individual symbols or comments.

## Development plans

### Toolchain

- Extend the symbol map with emission type, choice options, owning enable symbol, `select` targets, and override provenance.
- Expand `condition` and `depends_on` evaluation and detect `select` cycles.
- Improve structured C exports and Kconfig menus. Extend verification to interactive menuconfig, more boards, and more compilers.
- Integrate a Kconfig frontend for generating, configuring, validating, and exporting in one workflow.

### Runtime description proposal

| Proposal | Purpose |
| --- | --- |
| `compatible` and `device_id` | Match a driver with a string such as `ti,tmp102`. Convert `device_id` to an enum or hash for runtime lookup. |
| `runtime` | Define the device name with `device_name`, driver preference or binding with `driver_hint`, initialization order with `init_order`, and probe behavior with `auto_probe` and `probe_defer`. |
| `meta.kind` | Distinguish controllers, bus devices, and platform devices, such as `i2c_controller`, `i2c_device`, and `platform_device`. |
| `bus_binding` | Derive `device.parent` and `device.bus` from `bus_type` and `peripheral_ref`. |
| `resources` | Map MMIO, interrupts, DMA, clocks, GPIO, SPI chip selects, pins, and bus addresses to `EDF_RES_*` types for `device_resource[]`. |
| Static C tables | Generate `generated_configs.c`, `generated_resources.c`, `generated_devices.c`, `generated_board_init.c`, and `generated_ids.h`. Omit absent fields, let Kconfig control optional fields, and resolve conditional fields at generation time where possible. |

Under this proposal, Python resolves inheritance, references, overrides, options, and conditions. The C runtime consumes the resulting static device, resource, and configuration tables.
