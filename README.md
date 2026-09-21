# yaml2Kconfig

`yaml2Kconfig` 是一个面向硬件描述的 YAML -> Kconfig 工具链原型。当前工程已经包含三段主要能力：

1. 对硬件 YAML 做前置校验、继承展开、引用展开和覆写应用。
2. 将展开后的硬件描述生成 Kconfig 文件集合。
3. 对 menuconfig 生成的 `.config` 做事后校验，并导出 C 头文件、JSON 和 CMake 辅助文件。

当前示例工程以 `boards.yaml` 作为板级入口，并通过 `boards.yaml` 的 `meta.mcu_ref` 自动关联 `stm32f407.yaml`。

## TODO:YAML规范建议调整

1. 增加运行期匹配字段

建议在外设实例和板级设备实例上支持：

```yaml
compatible: "ti,tmp102"
device_id: "TMP102"
```

`compatible` 用于驱动匹配，`device_id` 可由 Python 转成枚举或 hash，避免运行期字符串比较。

2. 增加 `runtime` 块

建议新增：

```yaml
runtime:
  device_name: "temp0"
  driver_hint: "tmp102"
  init_order: 60
  auto_probe: true
  probe_defer: false
```

用途：

- `device_name`：生成运行期 `device.name`
- `driver_hint`：可选强绑定或优先匹配
- `init_order`：控制静态注册顺序
- `auto_probe`：是否注册后立即尝试绑定
- `probe_defer`：是否允许延迟 probe

3. 明确 `meta.kind` 的运行期语义

你现在已经按 `meta.kind` 分组生成 Kconfig。建议进一步规定它也用于生成运行期设备类别，例如：

```yaml
meta:
  kind: i2c_controller
```

或：

```yaml
meta:
  kind: i2c_device
```

建议区分：

```text
uart_controller
i2c_controller
spi_controller
gpio_controller
i2c_device
spi_device
uart_device
platform_device
```

4. 扩展 `bus_binding`

你现在的 `bus_binding.peripheral_ref` 很适合表达板级设备挂接关系。建议明确它最终生成：

```text
device.parent
device.bus
```

可以补充：

```yaml
bus_binding:
  bus_type: i2c
  peripheral_ref:
    $ref: "../../mcu/stm32f4/peripherals.yaml#/peripherals/i2c1"
```

这样 Python 可以明确知道板级设备应注册到 `i2c_bus`，父设备是 `i2c1_device`。

5. 规范 resources 到运行期 resource type 的映射

建议把资源类型固定下来，例如：

```text
mmio       -> EDF_RES_MEM
irq        -> EDF_RES_IRQ
dma_tx     -> EDF_RES_DMA
dma_rx     -> EDF_RES_DMA
clock      -> EDF_RES_CLOCK
reset_pin  -> EDF_RES_GPIO
cs_pin     -> EDF_RES_GPIO / EDF_RES_SPI_CS
pins       -> EDF_RES_PINCTRL
address    -> EDF_RES_BUS_ADDR
```

这样 Python 生成 `device_resource[]` 时不会依赖命名猜测。

6. 增加生成 C 代码的章节

你当前规范主要描述 Kconfig 生成。建议新增一章：

```text
C 代码生成
  generated_configs.c
  generated_resources.c
  generated_devices.c
  generated_board_init.c
  generated_ids.h
```

并规定：

```text
presence: absent 不生成 C 字段
optional 受 Kconfig 控制
conditional 优先静态求值
fields 生成 config struct
resources 生成 resource table
bus_binding 生成 parent/bus 关系
```

7. 明确运行期不保留 YAML 语义

建议在规范中写清楚：

```text
$extends / $ref / $override / options / configurable / condition 等复杂语义只存在于 Python 解析期。
运行期 C 框架只接收完全展开后的 device/resource/config 静态表。
```

## 目录说明

| 文件/目录 | 说明                                   |
| --- |--------------------------------------|
| `YAML描述规范.md` | 硬件 YAML 描述规则。                        |
| `YAML前置校验规范.md` | YAML 转换前的校验规则。                       |
| `YAML转Kconfig规范.md` | Kconfig 生成规则。                        |
| `.config验证规范.md` | `.config` 事后校验与导出规则。                 |
| `yaml_validator.py` | YAML 前置校验与展开工具。                      |
| `yaml_to_kconfig.py` | YAML/展开树到 Kconfig 的生成器。              |
| `config_validator.py` | `.config` 校验与导出工具。                   |
| `boards.yaml` | 板级设备描述入口。                            |
| `stm32f407.yaml` | STM32F407 MCU 外设实例描述。                |
| `devices_types.yaml` | 板上设备类型模板。                            |
| `peripheral_types.yaml` | MCU 外设类型模板。                          |
| `kconfig_out/` | 默认生成的 Kconfig 文件、`.config` 和符号映射，可指定其他文件夹 |
| `config_export/` | `.config` 默认生成的校验成功后的导出文件，可指定其他文件夹            |
| `tests/` | 标准库 `unittest` 回归用例，`python3 -m unittest discover -s tests`。 |

## 环境搭建

建议使用 Python 3.10 或更高版本。当前脚本只依赖 Python 标准库和 `PyYAML`。

在 Windows PowerShell 中：

```powershell
cd C:\Users\Administrator\Downloads\yaml2Kconfig

python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install PyYAML
```

如果 PowerShell 禁止激活虚拟环境，可以临时放开当前用户的脚本策略：

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Kconfig/menuconfig 本身不由本项目安装。若需要交互式配置界面，需要额外准备支持 Kconfig 的工具，例如 Linux 内核 Kconfig 工具、kconfiglib，或你后续集成到的 RTOS/构建系统提供的 menuconfig。

## 推荐使用流程

### 1. 校验 YAML

先对板级入口做前置校验：

```powershell
python .\yaml_validator.py .\boards.yaml
```

三个阶段使用同一套入口扩展：只传 `boards.yaml` 时，校验器会按 `meta.mcu_ref`
自动补入 `stm32f407.yaml` 一起校验和展开，与生成器看到的树保持一致。

如果希望同时输出完全展开后的 YAML：

```powershell
python .\yaml_validator.py .\boards.yaml --dump-resolved .\hw_resolved.yaml
```

严格模式会把部分建议项提升为错误：

```powershell
python .\yaml_validator.py .\boards.yaml --strict
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--json` | 以 JSON 输出诊断。 |
| `--dump-resolved PATH` | 输出合并展开后的完整 YAML 树，包含 `meta.mcu_ref` 指向的外设文件，可直接交给 `--from-resolved`。树里的 `__ref_source` / `__board_override_fields` 是展开阶段写的内部出处键，见 `YAML描述规范.md` 7.2。 |
| `--max-errors N` | 限制文本输出错误数量，`0` 表示不限制。 |
| `--no-color` | 关闭彩色输出。 |
| `--strict` | 启用严格模式。 |

### 2. 生成 Kconfig

从 YAML 入口直接生成 Kconfig：

```powershell
python .\yaml_to_kconfig.py .\boards.yaml -o .\kconfig_out
```

生成结果包括：

| 文件 | 说明 |
| --- | --- |
| `kconfig_out/Kconfig` | 顶层 Kconfig，负责 `source` 其他文件。 |
| `kconfig_out/Kconfig.board` | 板上设备配置。 |
| `kconfig_out/Kconfig.uart` | UART 外设配置。 |
| `kconfig_out/Kconfig.spi` | SPI 外设配置。 |
| `kconfig_out/Kconfig.i2c` | I2C 外设配置。 |
| `kconfig_out/hw_kconfig_map.json` | Kconfig 符号到 YAML 路径的反查表，供 `.config` 校验使用。 |

如果输入已经是展开后的 YAML，可以跳过前置解析：

```powershell
python .\yaml_to_kconfig.py .\hw_resolved.yaml --from-resolved -o .\kconfig_out
```

### 3. 通过 menuconfig 生成 `.config`

将 `kconfig_out/Kconfig` 作为 Kconfig 入口交给你的 menuconfig 工具。生成后的 `.config` 建议放在：

```text
kconfig_out/.config
```

仓库当前不附带预生成好的 `.config` 示例，需要你用自己的 menuconfig 流程产出；
`.config` 的书写形式和逐条校验规则见 `.config验证规范.md`。

### 4. 校验 `.config` 并导出工程文件

使用当前 `.config`、符号映射和 YAML 入口做事后校验：

```powershell
python .\config_validator.py .\kconfig_out\.config `
  --map .\kconfig_out\hw_kconfig_map.json `
  --yaml-entry .\boards.yaml `
  -o .\config_export
```

校验成功后会生成：

| 文件 | 说明 |
| --- | --- |
| `config_export/hw_config.h` | C/C++ 可包含的硬件配置头文件。 |
| `config_export/hw_config.json` | 完整结构化配置结果。 |
| `config_export/hw_config.cmake` | CMake 可 `include()` 的辅助配置。 |

也可以使用展开后的 YAML，避免每次校验 `.config` 时重新解析原始 YAML：

```powershell
python .\config_validator.py .\kconfig_out\.config `
  --map .\kconfig_out\hw_kconfig_map.json `
  --resolved .\hw_resolved.yaml `
  -o .\config_export
```

输出 JSON 诊断报告：

```powershell
python .\config_validator.py .\kconfig_out\.config `
  --map .\kconfig_out\hw_kconfig_map.json `
  --yaml-entry .\boards.yaml `
  -o .\config_export `
  --json-report .\config_report.json
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--map PATH` | 必填，指定 `hw_kconfig_map.json`。 |
| `--yaml-entry PATH` | 指定原始 YAML 入口，可重复使用。 |
| `--resolved PATH` | 指定已经完全展开的 YAML。 |
| `-o, --output-dir PATH` | 指定导出目录。 |
| `--json-report PATH` | 输出机器可读诊断报告。 |
| `--warnings-as-errors` | 将 Warning 提升为 Error。 |
| `--no-color` | 关闭彩色终端输出。 |

退出码：

| 退出码 | 含义 |
| --- | --- |
| `0` | 无 Fatal、Error、Warning。 |
| `1` | 存在 Fatal 或 Error。 |
| `2` | 仅存在 Warning。 |
| `3` | 校验器内部异常。 |

## 一次完整示例

```powershell
cd C:\Users\Administrator\Downloads\yaml2Kconfig
.\.venv\Scripts\Activate.ps1

# 1. YAML 前置校验
python .\yaml_validator.py .\boards.yaml

# 2. 生成 Kconfig
python .\yaml_to_kconfig.py .\boards.yaml -o .\kconfig_out

# 3. 使用 menuconfig 基于 .\kconfig_out\Kconfig 生成 .\kconfig_out\.config
#    该步骤取决于你使用的 Kconfig 前端。

# 4. 校验 .config 并导出 C/JSON/CMake
python .\config_validator.py .\kconfig_out\.config `
  --map .\kconfig_out\hw_kconfig_map.json `
  --yaml-entry .\boards.yaml `
  -o .\config_export
```

成功时会看到类似输出：

```text
Validation finished: 0 fatal, 0 error(s), 0 warning(s).
Generated export files in C:\Users\Administrator\Downloads\yaml2Kconfig\config_export
```

## 诊断输出说明

三个工具都会尽量输出人类可读的诊断信息。`.config` 校验器的典型错误格式如下：

```text
ERROR PostRangeValue
  symbol   : BOARD_BME280_ADDRESS_PINS_CONFIG
  yaml path: /devices/bme280_sensor/fields/address_pins_config
  .config  : line 8
  actual   : 511
  expected : (0, 255)
  reason   : hex 值超出允许范围。
```

含义：

| 字段 | 说明 |
| --- | --- |
| `ERROR/WARNING/FATAL` | 诊断级别。 |
| `PostRangeValue` | 触发的规则名，便于查规范或源码。 |
| `symbol` | 相关 Kconfig 符号。 |
| `yaml path` | 对应展开后 YAML 路径。 |
| `.config line` | `.config` 中的问题行号。 |
| `actual` | 当前值。 |
| `expected` | 期望值或约束。 |
| `reason` | 人类可读原因。 |

## 当前已实现能力

YAML 前置校验已经覆盖：

- YAML 文件加载与语法检查。
- `$extends`、`$ref`、`$override` 的解析与展开。
- `presence/configurable/default` 三元语义检查。
- `type/options/range` 基础一致性检查。
- pin、resources、bus_binding 的基础合法性检查。
- resolved 阶段残留控制键检查。

Kconfig 生成已经覆盖：

- 按外设 `kind` 分文件输出。
- 顶层 `Kconfig` 自动 source 子文件。
- 板级设备和 MCU 外设分别组织菜单。
- `presence` 到 enable/config/comment 的映射。
- bool/int/hex/string/enum/float/pin 的基础映射。
- enum choice 生成。
- float 按 `x1000` 转为 int。
- pin 拆分为 `_PORT/_PIN/_AF`。
- `resources` 和 `bus_binding` 的基础生成。
- `bus_binding` 自动 `select` 外设 enable。
- board override 使用 `BOARD_*` 独立命名空间。
- 输出 `hw_kconfig_map.json` 供后续校验。

`.config` 事后校验已经覆盖：

- `.config` 解析和符号规范化。
- 与 `hw_kconfig_map.json`、resolved YAML 的一致性检查。
- unknown symbol、重复符号检查。
- `presence: absent` 禁止出现。
- `configurable: false` 固定值防篡改。
- bool/int/uint/hex/string/float 基础类型与 range 校验。
- 非 enum 的 `options` 精确校验。
- enum choice 单选校验。
- pin `_PORT/_PIN/_AF` 校验。
- optional enable 派生符号识别。
- 父 enable 与 bus_binding select 复核。
- 当前 YAML 中使用的简单 condition 表达式复核。
- 成功后导出 `hw_config.h`、`hw_config.json`、`hw_config.cmake`。

## 当前不足与后续工作

当前工程仍是工具链原型，主要不足如下：

1. Kconfig 前端未集成  
   本项目只生成 Kconfig 文件，不负责安装或调用 menuconfig。后续可以集成 `kconfiglib` 或目标 RTOS 的配置前端。

2. condition 支持仍有限  
   `.config` 校验器目前主要支持 `field.default == value` 和 `field.default != value` 这类简单条件。复杂布尔表达式、括号、`&&/||`、全局 `@SYMBOL` 引用仍需要继续完善。

3. depends_on 事后求值还不完整  
   生成器会把部分 `depends_on` 写入 Kconfig，但 `.config` 校验器还没有完整解析所有 Kconfig 表达式。手工篡改复杂依赖时，仍可能需要后续增强。

4. Kconfig 交互体验仍可继续优化  
   当前已经做了基本分组，但 board devices、resources、bus overrides 在复杂设备较多时仍可能显得密集。后续可以继续优化菜单层级、prompt、help 文案和默认折叠策略。

5. `hw_kconfig_map.json` 元信息还可以更丰富  
   当前 map 主要记录符号、YAML 路径、类型、默认值和文件。后续建议加入 emission 类型、是否 choice option、owner enable、select 目标、override 来源等，减少校验器反向推导。

6. 导出的 C 头文件对复合对象支持较弱  
   对 pin 字典、嵌套 pins 等复合值，当前主要以注释或拆分符号表达。后续可以生成结构体初始化宏，或者按设备生成更贴近驱动使用的配置结构。

7. select 环检测尚未实现  
   生成器目前没有完整 select 图环检测。设备和外设关系变复杂后，应加入 select/depends 图分析，避免 Kconfig 依赖环。

8. 测试只覆盖到工具链自洽，还没覆盖真实前端  
   `tests/` 已经用标准库 `unittest` 提供自动化回归（`python3 -m unittest discover -s tests`），
   覆盖继承、引用与环、覆写、condition、choice 与 pin 符号、`bus_binding` 展开、
   三阶段产物一致性和导出文件转义等路径；可选地用 `kconfiglib` 解析生成的 Kconfig
   集合，缺依赖时该用例自动跳过。尚未覆盖的是真实 menuconfig 前端产出的 `.config`、
   多板型批量生成，以及编译期对 `hw_config.h` 的实际消费。

9. 跨平台脚本包装不足  
   当前 README 以 Windows PowerShell 为主。后续可以补充 Linux/macOS 命令、`requirements.txt`、Makefile 或统一 CLI 入口。

10. 规范与实现仍需同步维护  
    YAML 描述规范、Kconfig 生成规范、`.config` 验证规范已经比较完整，但实现还没有覆盖全部条款。后续每新增规范条款，建议同步补充测试和实现状态表。

11. `$override` 里改写 `kconfig_symbol` 时两步流程仍有差异  
    展开后的树会记下被覆写的字段名，但不记覆写节点自带的 `kconfig_symbol`。因此
    `--dump-resolved` + `--from-resolved` 得到的符号名，可能与直接传入口文件时不同
    （示例 `boards.yaml` 中 `gps` 的波特率覆写即属此类）。要彻底消除需要把覆写出处
    一并写入展开结果。

## 建议开发顺序

后续如果继续推进，建议按以下顺序做：

1. 补 `requirements.txt` 和 CI，把现有 `tests/` 接入自动执行。
2. 扩展 `hw_kconfig_map.json`，让生成器直接输出 emission/owner/select/override 元信息。
3. 完善 `.config` 校验器的 condition/depends_on 表达式求值。
4. 优化 C 头文件导出格式，生成驱动更容易消费的结构化宏。
5. 集成一个固定的 menuconfig 前端，形成一条命令完成生成、配置、校验和导出。
