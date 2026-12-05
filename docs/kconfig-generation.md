# Kconfig generation

**English** · [简体中文完整规范](zh-CN/kconfig-generation.md)

Generate Kconfig from a board entry and its MCU description.

```sh
python yaml_to_kconfig.py boards.yaml -o kconfig_out
```

The generator validates and resolves the input YAML. To use an existing dump from `yaml_validator.py --dump-resolved`, run the following command.

```sh
python yaml_to_kconfig.py hw_resolved.yaml --from-resolved -o kconfig_out
```

## Symbols and dependencies

- The generator assigns symbols before emitting entries, so conditions and bus bindings can refer to other symbols. Where supported, `kconfig_symbol` supplies an explicit name.
- A peripheral's symbols use the MCU family and peripheral instance name by default. Board devices use the `BOARD_` namespace, including symbols for board-local overrides of peripheral fields.
- Optional items can have enable symbols. Parent enables and translated conditions can control the availability of child options. An enabled device can select its bound peripheral.
- The generator can map an enum to a choice, a float to an integer scaled by 1000, and a pin to separate component symbols.

## Generated files

`Kconfig` sources the files in the output directory. Peripherals are grouped by `meta.kind` in files such as `Kconfig.uart`. Board devices use `Kconfig.board`. A peripheral whose kind is `board` uses `Kconfig-peripheral.board`.

`hw_kconfig_map.json` records symbol names, YAML paths, types, defaults, and source files. Keep it with the generated Kconfig and use it when validating `.config`.

Run the Kconfig frontend from the output directory so that the top-level `source` paths resolve. The quick start includes a command that writes defaults using `kconfiglib`. [Quick start](../README.md#quick-start) · [.config validation](config-validation.md)
