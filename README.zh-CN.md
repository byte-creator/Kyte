# Kyte

[English](README.md) · **简体中文**

Kyte 将板级设备和 MCU 外设的 YAML 描述转换为 Kconfig，并校验配置结果、导出 C 头文件、JSON 和 CMake 文件。

```text
硬件 YAML → 校验并展开 → Kconfig → .config → 校验并导出
```

仓库提供 STM32F407 示例。板级入口 [`boards.yaml`](boards.yaml) 通过 `meta.mcu_ref` 自动加载 [`stm32f407.yaml`](stm32f407.yaml)，校验和生成通常只需传入板级入口。

## 快速开始

在仓库根目录运行以下命令。需要 Python 3.10 或更高版本和 PyYAML。快速开始使用 `kconfiglib` 生成默认 `.config`。

### Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install PyYAML kconfiglib
```

如果 PowerShell 的执行策略限制激活脚本，可以在仓库根目录将下文命令中的 `python` 替换为 `.\.venv\Scripts\python.exe`。

### macOS 和 Linux

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install PyYAML kconfiglib
```

### 生成与导出

这四条命令可在上述三个平台运行。第三条命令只在 Python 子进程内切换到 `kconfig_out`，让顶层 Kconfig 能用相对路径加载同目录的子文件。

```sh
python yaml_validator.py boards.yaml
python yaml_to_kconfig.py boards.yaml -o kconfig_out
python -c "import os; import kconfiglib; os.chdir('kconfig_out'); kconfiglib.Kconfig().write_config()"
python config_validator.py kconfig_out/.config --map kconfig_out/hw_kconfig_map.json --yaml-entry boards.yaml -o config_export
```

示例默认配置校验成功时会输出 `Validation finished: 0 fatal, 0 error(s), 0 warning(s).`，并生成以下文件。

| 路径 | 用途 |
| --- | --- |
| `kconfig_out/Kconfig` | Kconfig 前端的入口。板级设备写入 `Kconfig.board`，MCU 外设按 `meta.kind` 分文件。 |
| `kconfig_out/hw_kconfig_map.json` | Kconfig 符号到 YAML 路径的映射。校验 `.config` 时使用同一次生成的映射。 |
| `kconfig_out/.config` | Kconfig 前端或 `kconfiglib` 写出的配置。 |
| `config_export/hw_config.h` | C/C++ 工程可包含的配置头文件。 |
| `config_export/hw_config.json` | 供脚本和其他工具读取的结构化配置。 |
| `config_export/hw_config.cmake` | CMake 工程可通过 `include()` 加载的配置。 |

接入固件项目时，可按文档添加 `hw_config.h`、应用生成的编译和链接选项，并查看链接脚本与诊断输出。 [C 和 C++ 接入](docs/zh-CN/config-validation.md#c-和-c-接入) · [CMake 接入](docs/zh-CN/config-validation.md#cmake-接入)

需要交互式配置时，从 `kconfig_out` 启动目标 RTOS 或构建系统提供的 menuconfig，以 `Kconfig` 为入口，将结果保存为 `kconfig_out/.config`，再执行校验命令。

## 修改硬件描述

- 在 [`boards.yaml`](boards.yaml) 定义板级设备、所用的 MCU 和总线绑定。
- 在 [`stm32f407.yaml`](stm32f407.yaml) 定义示例 MCU 的外设实例。板级设备和外设实例分别复用 [`devices_types.yaml`](devices_types.yaml) 和 [`peripheral_types.yaml`](peripheral_types.yaml) 中的模板。
- `$extends` 继承模板，`$ref` 引用已定义的节点，`$override` 修改当前引用的字段。跨文件引用相对于当前 YAML 文件解析，建议使用 `/` 作为路径分隔符。`#/` 后跟 YAML 节点路径，例如 `stm32f407.yaml#/peripherals/uart1`。
- 修改 YAML 后重新校验并生成 Kconfig，再用更新后的 Kconfig 生成 `.config`。导出时一起使用对应的符号映射和 YAML。

## 使用展开后的 YAML

展开后的 YAML 把模板继承、引用和覆写集中到一个文件，便于查看最终字段值，也可以作为后续两步的输入。

```sh
python yaml_validator.py boards.yaml --dump-resolved hw_resolved.yaml
python yaml_to_kconfig.py hw_resolved.yaml --from-resolved -o kconfig_out
```

按快速开始中的方式生成 `.config`，然后用同一份展开文件做校验。

```sh
python config_validator.py kconfig_out/.config --map kconfig_out/hw_kconfig_map.json --resolved hw_resolved.yaml -o config_export
```

如果旧版展开文件包含显式指定 `kconfig_symbol` 的板级覆写字段，请从原始入口重新运行 `--dump-resolved`，使展开文件包含覆写符号的出处。

## 常用参数和诊断

| 命令 | 参数 | 用途 |
| --- | --- | --- |
| `yaml_validator.py` | `--strict` | 将部分建议类诊断提升为错误。生成器直接读取原始 YAML 时也支持此参数。 |
| `yaml_validator.py` | `--json` | 将诊断以 JSON 输出到标准输出。 |
| `yaml_validator.py` | `--max-errors N` | 限制文本报告中的错误数量。`0` 表示不限。 |
| `yaml_to_kconfig.py` | `-o DIR` | 指定 Kconfig 与符号映射的输出目录。 |
| `config_validator.py` | `--yaml-entry PATH` / `--resolved PATH` | 指定原始 YAML 入口或已展开的 YAML。多个入口可重复传入 `--yaml-entry`。 |
| `config_validator.py` | `--json-report PATH` | 将诊断报告写入 JSON 文件。 |
| `config_validator.py` | `--warnings-as-errors` | 将警告提升为错误并阻止导出。 |
| 两个校验器 | `--no-color` | 关闭诊断中的 ANSI 颜色。 |

两个校验器的退出码为 `0`（无错误或警告）、`1`（校验失败）、`2`（仅有警告）或 `3`（写入展开文件失败或 `.config` 校验器内部异常）。`.config` 校验仅有警告时仍可导出。文本报告提供规则名，并在适用时标注符号、YAML 路径和 `.config` 行号。用 `python <脚本名> --help` 查看完整参数。

## 测试

```sh
python -m unittest discover -s tests -v
```

跨平台 CI 矩阵覆盖 Windows、macOS、Linux 上的 Python 3.10 和 3.14。测试包括引用和覆写、符号映射、中文路径以及直接和分步生成的一致性。安装 `kconfiglib` 后，端到端测试还会写出 `.config`，并检查校验与导出。[CI 配置](.github/workflows/tests.yml)

## 规范与当前限制

| 文档 | 内容 |
| --- | --- |
| [YAML 描述规范](docs/zh-CN/yaml-format.md) | 文件结构、模板继承、引用、覆写、字段和资源。 |
| [YAML 前置校验规范](docs/zh-CN/yaml-validation.md) | YAML 校验阶段、诊断规则和严重级别。 |
| [YAML 转 Kconfig 规范](docs/zh-CN/kconfig-generation.md) | 类型映射、符号命名、分组、依赖和文件输出。 |
| [.config 验证规范](docs/zh-CN/config-validation.md) | 配置值、父子使能、总线依赖和导出规则。 |

`.config` 校验支持当前示例使用的简单 `condition` 比较，复杂布尔条件和 `depends_on` 表达式的事后校验仍不完整。生成器尚未对 `select` 依赖图做完整环检测。导出的 C 头文件主要将 pin 等复合值表达为拆分符号或注释。

## 开发计划

### 工具链

- 扩充符号映射，记录输出形式、choice 选项、所属使能符号、`select` 目标和覆写来源。
- 完善 `condition`、`depends_on` 求值与 `select` 环检测。
- 改进复合配置的 C 导出和 Kconfig 菜单组织，增加交互式 menuconfig、多板型与编译器验证。
- 集成固定的 Kconfig 前端，串联生成、配置、校验和导出。

### 运行期描述提案

以下字段与产物属于设计提案。

| 提案 | 用途 |
| --- | --- |
| `compatible` 和 `device_id` | 用 `compatible` 匹配驱动，例如 `ti,tmp102`。将 `device_id` 转为枚举或哈希供运行期识别。 |
| `runtime` | 用 `device_name` 指定设备名，`driver_hint` 指定驱动优先级或强绑定，`init_order` 控制初始化顺序，`auto_probe` 和 `probe_defer` 控制探测时机。 |
| `meta.kind` | 区分控制器、总线设备和平台设备，例如 `i2c_controller`、`i2c_device` 和 `platform_device`。 |
| `bus_binding` | 结合 `bus_type` 与 `peripheral_ref` 生成 `device.parent` 和 `device.bus`。 |
| `resources` | 将 `mmio`、`irq`、`dma_tx` / `dma_rx`、`clock`、GPIO / SPI 片选、`pins` 和 `address` 映射为对应的 `EDF_RES_*` 类型，生成 `device_resource[]`。 |
| C 静态表 | 生成 `generated_configs.c`、`generated_resources.c`、`generated_devices.c`、`generated_board_init.c` 和 `generated_ids.h`。`presence: absent` 的字段省略，`optional` 由 Kconfig 控制，`conditional` 优先在生成期求值。 |

按此提案，Python 负责解析继承、引用、覆写、选项和条件等 YAML 语义。运行期 C 框架接收展开后的设备、资源和配置静态表。
