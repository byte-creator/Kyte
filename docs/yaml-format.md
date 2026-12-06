# Hardware YAML format

**English** · [简体中文完整规范](zh-CN/yaml-format.md)

Kyte uses YAML to describe board devices, MCU peripherals, and reusable templates.

## File structure

Every hardware YAML file declares a `$type`. The type determines which top-level section holds the definitions.

| `$type` | Definitions |
| --- | --- |
| `peripheral_types` | `templates` for MCU peripherals |
| `board_device_types` | `templates` for board devices |
| `mcu_peripherals` | `peripherals` for a particular MCU |
| `cpu_preset` | `meta.cpu` for a reusable CPU configuration |
| `board` | `devices` for a particular board |
| `standalone` | `templates`, `peripherals`, and `devices` in one file |

A board can use `meta.mcu_ref` to load its MCU file automatically. The generator groups peripheral instances by `meta.kind`. See the sample board and MCU definitions. [Board YAML](../boards.yaml) · [MCU YAML](../stm32f407.yaml)

## CPU target

An `mcu_peripherals` or `standalone` file can describe its CPU in `meta.cpu`. A board inherits this configuration through `meta.mcu_ref`. Kyte ships one preset per supported core: Cortex-M0, M0+, M1, M3, M4, M7, M23, M33, M35P, and M55. Use `$extends` to load the preset's `/meta/cpu` mapping and set chip-specific fields in the MCU file. The path is relative to the MCU file. You can also write `core: Cortex-M4` directly. [Preset files](../cpu_presets)

```yaml
meta:
  cpu:
    $extends: "cpu_presets/cortex-m4.yaml#/meta/cpu"
    fpu: single
    mpu: true
    float_abi: softfp
```

Set `fpu` to `none`, `single`, or `double` according to the chip, and set `mpu`, `icache`, and `dcache` to describe the hardware present. Cortex-M33 and Cortex-M35P also support optional `dsp`. Cortex-M55 supports `mve: integer` or `mve: float`. Kyte validates these combinations against the core, derives the architecture, and exports options for Arm GCC, Arm Compiler 6, and IAR EWARM. The floating-point ABI defaults to `softfp` when FPU or MVE is present and to `soft` otherwise. Set `float_abi` explicitly to match any prebuilt libraries. [STM32F407 example](../stm32f407.yaml) · [Full field reference](zh-CN/yaml-format.md#内核与编译目标) · [CMake usage](config-validation.md#cmake-usage)

## Fields and resources

Resolved hardware definitions use `presence`, `configurable`, and `default` to describe when the hardware is available, whether the user can change its configuration, and which value applies by default. `options` lists allowed values and `range` sets numeric bounds where applicable.

| `presence` | Meaning |
| --- | --- |
| `always` | The item is present. |
| `optional` | The item can be enabled or disabled. |
| `conditional` | The item is available when its `condition` holds. |
| `absent` | The hardware lacks this item. |

Fields can use boolean, integer, hexadecimal, string, enum, unsigned integer (`uint8`, `uint16`, `uint32`), float, pin, or reference types. A pin can group port, pin number, and alternate function. Resources attach hardware such as pins, interrupts, and DMA channels to a device or peripheral.

## Inheritance and references

- `$extends` inherits a template. A derived node can supply only the keys it changes.
- `$ref` references a node by YAML path. Use `file.yaml#/section/name` for another file or `#/section/name` for the current file. File paths are relative to the YAML file that declares the reference.
- `$override` changes named fields or resources on the current reference. A board device can override a UART baud rate through `bus_binding.peripheral_ref`, for example. Other references to that UART keep their own defaults. [GPS example](../boards.yaml)
- `$replace` and `$merge` control replacement and deeper merging in derived definitions. Use the full specification for merge precedence, option inheritance, and presence transitions. [简体中文完整规范](zh-CN/yaml-format.md)

Check the effective hardware description with `python yaml_validator.py boards.yaml --dump-resolved hw_resolved.yaml`. The dump contains internal metadata for reference targets and board overrides. Pass those keys through when using the dump with the generator. [YAML validation](yaml-validation.md)
