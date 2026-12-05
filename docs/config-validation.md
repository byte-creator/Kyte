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
