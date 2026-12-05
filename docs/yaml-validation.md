# YAML validation

**English** · [简体中文完整规范](zh-CN/yaml-validation.md)

Run the YAML validator before generating Kconfig. A board entry can load the MCU file through `meta.mcu_ref`.

```sh
python yaml_validator.py boards.yaml
python yaml_validator.py boards.yaml --dump-resolved hw_resolved.yaml
```

## Validation phases

| Phase | What it checks |
| --- | --- |
| Raw | The YAML root and `$type`, node and field structure, reference syntax, and locally defined types and values. Partial definitions are allowed where inheritance supplies the remaining keys. |
| Link | Reference targets, inheritance and reference cycles, and depth limits. |
| Resolved | Completeness after inheritance and overrides, presence rules, value constraints, the scope of condition references, bus bindings, and Kconfig symbol validity. |

## Diagnostics

The text report includes diagnostic codes, file names, and YAML paths when available. For machine-readable output, use `--json`. Use `--strict` to treat selected advisory diagnostics as errors, `--max-errors N` to limit errors in the text report, or `--no-color` to suppress ANSI colors.

| Exit code | Meaning |
| --- | --- |
| `0` | No errors or warnings |
| `1` | Validation errors |
| `2` | Warnings only |
| `3` | Could not write resolved YAML |

A resolved YAML dump can be inspected directly or passed to `yaml_to_kconfig.py --from-resolved`. Check the validator's exit status before using the dump in a build. [Kconfig generation](kconfig-generation.md)
