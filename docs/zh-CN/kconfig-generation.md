# YAML 转 Kconfig 规范

[English guide](../kconfig-generation.md) · **简体中文**

# 1. 生成流程总览

输入是 Phase 0~5 已处理完成的 Python 字典树，记为 `resolved_hw`。此时假定：

- `$extends` 已展开。
- `$ref` 已展开。
- `$override` 已应用或已保留为 override 元信息。
- `presence / configurable / default / type / options / range / condition` 已校验。
- 不存在未解析的控制键。
- 每个实例、字段、资源块都可被遍历。

整体生成流程建议分为 5 遍：

```
Resolved YAML Tree
        |
        v
[Pass 1] 符号分配
        为外设、设备、字段、资源、pin 子项分配 Kconfig 符号
        |
        v
[Pass 2] 条件与依赖收集
        解析 condition、depends_on、父级 enable、资源 enable、bus_binding select
        |
        v
[Pass 3] 条目生成
        根据 presence/configurable/type 生成 config/choice/comment/if/menu
        |
        v
[Pass 4] 分组组装
        按 meta.kind 输出 Kconfig.uart / Kconfig.spi / Kconfig.board 等
        |
        v
[Pass 5] 文件写出
        生成顶层 Kconfig，并按内容差异写入各 Kconfig.xxx 文件
```

推荐实现为一个独立模块，例如：

```
kconfig_generator/
  generator.py        # 主流程
  symbol.py           # 符号分配
  condition.py        # condition 转 Kconfig 表达式
  emit.py             # Kconfig 文本输出工具
  model.py            # 内部上下文结构
  writer.py           # 文件写出
```

# 2. 核心数据结构

## 2.1 输入结构

```python
resolved_hw = {
    "$type": "board" | "mcu_peripherals" | "standalone",
    "meta": {...},
    "peripherals": {
        "uart1": {...},
        "spi1": {...},
    },
    "devices": {
        "gps_module": {...},
    }
}
```

生成器不再负责 YAML 合并和校验，只负责 Kconfig 生成。

## 2.2 内部上下文

建议定义 `GenerationContext`：

```python
GenerationContext:
    root: dict
    mcu_family: str
    mcu_model: str

    symbol_table: dict[path, symbol]
    reverse_symbol_table: dict[symbol, path]

    node_index: dict[path, node]
    field_index: dict[path, FieldInfo]

    files: dict[file_name, KconfigBuffer]
    board_selects: dict[device_path, list[symbol]]

    warnings: list[str]
```

## 2.3 字段上下文

每次生成字段时传入 `EmitContext`：

```python
EmitContext:
    scope: "peripheral" | "device" | "resource" | "override"
    owner_name: str
    owner_symbol: str
    parent_enable_symbol: str | None
    current_enable_symbol: str | None
    depends: list[str]
    path: str
```

作用：

- 确定符号名前缀。
- 继承父级 `depends on`。
- 处理 optional 字段产生的 enable 条件。
- 处理 resource 子字段依赖。
- 处理 bus override 独立命名空间。

# 3. Pass 1：符号分配

符号分配必须在正式生成前完成，因为 condition 中的字段引用需要转换为 Kconfig 符号。

## 3.1 外设整体符号

优先使用显式 `kconfig_symbol`：

```python
if node.kconfig_symbol:
    symbol = node.kconfig_symbol
else:
    symbol = f"{MCU_FAMILY}_{PERIPHERAL_NAME_UPPER}_ENABLE"
```

示例：

```
uart1 -> STM32F4_UART1_ENABLE
spi1  -> STM32F4_SPI1_ENABLE
```

## 3.2 外设字段符号

```python
if field.kconfig_symbol:
    symbol = field.kconfig_symbol
else:
    symbol = f"{PERIPHERAL_SYMBOL_WITHOUT_ENABLE}_{FIELD_NAME_UPPER}"
```

示例：

```
uart1.baud_rate -> STM32F4_UART1_BAUD_RATE
uart1.parity    -> STM32F4_UART1_PARITY
```

实现时可将外设 enable 符号中的 `_ENABLE` 去掉作为字段前缀：

```python
field_prefix = strip_suffix(peripheral_symbol, "_ENABLE")
symbol = f"{field_prefix}_{field_name.upper()}"
```

## 3.3 资源块符号

资源块本身：

```
<PERIPHERAL_PREFIX>_<RESOURCE_NAME_UPPER>_ENABLE
```

示例：

```
uart1.dma_tx -> STM32F4_UART1_DMA_TX_ENABLE
```

资源子字段：

```
<PERIPHERAL_PREFIX>_<RESOURCE_NAME_UPPER>_<FIELD_NAME_UPPER>
```

示例：

```
uart1.dma_tx.channel -> STM32F4_UART1_DMA_TX_CHANNEL
```

## 3.4 板上设备整体符号

优先使用显式 `kconfig_symbol`：

```python
if device.kconfig_symbol:
    symbol = device.kconfig_symbol
else:
    symbol = f"BOARD_{DEVICE_NAME_UPPER}_ENABLE"
```

示例：

```
gps_module -> BOARD_GPS_MODULE_ENABLE
```

## 3.5 板上设备字段符号

```
BOARD_<DEVICE_NAME_UPPER>_<FIELD_NAME_UPPER>
```

示例：

```
gps_module.output_rate_hz -> BOARD_GPS_MODULE_OUTPUT_RATE_HZ
```

## 3.6 pin 类型符号

pin 字段本身不直接生成一个单独值，而是展开为三个或更多子符号：

```
<PARENT_SYMBOL>_<PIN_FIELD_NAME_UPPER>_PORT
<PARENT_SYMBOL>_<PIN_FIELD_NAME_UPPER>_PIN
<PARENT_SYMBOL>_<PIN_FIELD_NAME_UPPER>_AF
```

示例：

```
uart1.pins.tx ->
  STM32F4_UART1_PINS_TX_PORT
  STM32F4_UART1_PINS_TX_PIN
  STM32F4_UART1_PINS_TX_AF
```

## 3.7 符号唯一性

每次分配符号后写入 `reverse_symbol_table`。

```python
def register_symbol(path, symbol):
    if symbol in reverse_symbol_table:
        raise DuplicateKconfigSymbol(symbol, path, reverse_symbol_table[symbol])
    reverse_symbol_table[symbol] = path
    symbol_table[path] = symbol
```

必须保证：

- 显式符号不重复。
- 自动符号不重复。
- pin 展开的 `_PORT/_PIN/_AF` 不重复。
- enum choice 子项符号不重复。

# 4. Pass 2：条件与依赖收集

## 4.1 depends_on 基础规则

字段最终依赖由以下部分组成：

```
父级 enable symbol
optional 字段自己的 enable symbol
resource enable symbol
condition 转换结果
字段显式 depends_on
board device enable symbol
```

建议统一用：

```python
def merge_depends(*items) -> list[str]:
    去重
    过滤空值
    保持顺序
```

输出时：

```
depends on A
depends on B && C
```

或者合并为：

```
depends on A && B && C
```

建议内部统一合并成单行，便于阅读：

```python
depends_expr = " && ".join(f"({x})" if contains_space_or_operator(x) else x for x in depends)
```

## 4.2 condition 转 Kconfig 表达式

输入：

```yaml
condition: "hardware_flow_control.default != disabled"
```

转换步骤：

1. 词法解析 condition。
2. 找到字段引用 `hardware_flow_control.default`。
3. 查询该字段的 Kconfig 符号。
4. 将字面值转换为 Kconfig 可比较值。

示例：

```
hardware_flow_control.default != disabled
```

可以转换为：

```
STM32F4_UART1_HW_FLOW_CTRL != 0
```

或者如果 enum 生成 choice，也可转换为具体 choice 符号：

```
!STM32F4_UART1_HW_FLOW_CTRL_DISABLED
```

推荐策略：

- bool 字段：`field.default == true` 转为 `FIELD_SYMBOL = y` 或 `FIELD_SYMBOL`。
- enum 字段：优先转为 choice 子符号，例如 `PARITY_NONE`。
- int/hex/string 字段：保留比较表达式，但要确认目标 Kconfig 类型支持对应比较。

示例伪代码：

```python
def condition_to_kconfig(expr, scope):
    tokens = parse_condition(expr)

    for token in tokens:
        if token.type == FIELD_REF:
            field_path = resolve_field_ref(scope, token.name)
            field = field_index[field_path]
            token.replace_with(symbol_table[field_path])

        elif token.type == GLOBAL_REF:
            token.replace_with(token.name_without_at)

        elif token.type in LOGIC_OP:
            token.replace_with(kconfig_logic_op(token))

    return join_tokens(tokens)
```

## 4.3 静态求值优化

如果 condition 中所有引用字段的 default 都能在生成时确定，且不含 `@GLOBAL_SYMBOL`，可以静态求值：

```python
result = eval_condition_using_defaults(expr)
if result is True:
    field.presence = "always"
elif result is False:
    field.presence = "absent"
```

注意：

- 静态求值必须在 Pass 2 或更早完成。
- 若包含 `@GLOBAL_SYMBOL`，必须保留为 Kconfig `depends on`。
- 若字段是 configurable，用户可能改变值，则静态求值要谨慎。推荐只对 `configurable: false` 的引用字段做静态折叠。否则保留 condition 更安全。

建议策略：

```python
if all_referenced_fields_are_fixed:
    static_eval()
else:
    convert_to_depends_on()
```

# 5. Pass 3：条目生成

## 5.1 presence 总体规则

```python
def emit_field(field, ctx):
    if field.presence == "absent":
        return ""

    depends = ctx.depends + field.depends_on

    if field.presence == "conditional":
        depends.append(condition_to_kconfig(field.condition, ctx))

    if field.presence == "optional":
        enable_symbol = emit_optional_enable(field, ctx)
        child_ctx.depends.append(enable_symbol)
        emit_field_value_or_children(field, child_ctx)

    elif field.presence == "always":
        emit_field_value_or_children(field, ctx)
```

## 5.2 `presence: always`

### configurable: true

生成正常 Kconfig 条目：

```
config STM32F4_UART1_BAUD_RATE
    int "USART1 Baud Rate"
    default 115200
    range 1200 10500000
    depends on STM32F4_UART1_ENABLE
```

### configurable: false

根据 type 决定：

普通固定值生成注释：

```
# STM32F4_UART1_DMA_TX_CHANNEL = 4
```

如果是 bool 且 default 为 true，可生成只读 config，用于被其他符号依赖：

```
config STM32F4_UART1_PORT_CLOCK_ENABLE
    bool
    default y
    depends on STM32F4_UART1_ENABLE
```

推荐规则：

```python
if configurable is false:
    if type == "bool" and default is true:
        emit_hidden_bool_config()
    else:
        emit_fixed_comment()
```

## 5.3 `presence: optional`

optional 字段先生成 enable bool：

```
config STM32F4_UART1_RS485_MODE_ENABLE
    bool "USART1 RS-485 Mode"
    default n
    depends on STM32F4_UART1_ENABLE
```

然后其子字段或值字段依赖该 enable：

```
config STM32F4_UART1_RS485_DE_POLARITY
    ...
    depends on STM32F4_UART1_RS485_MODE_ENABLE
```

如果 optional 字段自身是 bool 类型，规范上可有两种实现：

推荐实现：

- optional 的 enable symbol 就代表这个 bool 字段是否开启。
- 不再额外生成一个重复 bool value。

例如：

```yaml
rs485_mode:
  type: bool
  presence: optional
  configurable: true
  default: false
```

生成：

```
config STM32F4_UART1_RS485_MODE
    bool "USART1 RS-485 Mode"
    default n
    depends on STM32F4_UART1_ENABLE
```

即直接使用字段 symbol 作为 enable symbol。

## 5.4 `presence: conditional`

conditional 不单独生成 enable，只追加 depends：

```
config STM32F4_UART1_RS485_DE_POLARITY
    ...
    depends on STM32F4_UART1_ENABLE && STM32F4_UART1_RS485_MODE
```

如果静态求值为 false，则跳过生成。

## 5.5 `presence: absent`

完全跳过，不生成 config、choice、comment。

# 6. type 到 Kconfig 映射

## 6.1 bool

```
config SYMBOL
    bool "Prompt"
    default y
```

转换：

```python
default true  -> y
default false -> n
```

## 6.2 int / uint8 / uint16 / uint32

`int` 必须带 range。

```
config SYMBOL
    int "Prompt"
    default 115200
    range 1200 10500000
```

uint 自动范围：

```
uint8  -> range 0 255
uint16 -> range 0 65535
uint32 -> range 0 4294967295
```

如果 YAML 同时提供 range，取交集：

```python
effective_min = max(type_min, yaml_min)
effective_max = min(type_max, yaml_max)
```

## 6.3 hex

```
config SYMBOL
    hex "Prompt"
    default 0x76
    range 0x0 0x7f
```

默认值和 range 输出时保持 hex 格式。

## 6.4 string

```
config SYMBOL
    string "Prompt"
    default "drv_nmea_gps"
```

字符串必须正确转义：

```python
quote_kconfig_string(value)
```

## 6.5 enum

### configurable: true

生成 choice：

```
choice
    prompt "Parity Mode"
    default STM32F4_UART1_PARITY_NONE
    depends on STM32F4_UART1_ENABLE

config STM32F4_UART1_PARITY_NONE
    bool "none"

config STM32F4_UART1_PARITY_EVEN
    bool "even"

config STM32F4_UART1_PARITY_ODD
    bool "odd"

endchoice
```

choice 子符号生成：

```python
option_symbol = f"{field_symbol}_{sanitize_option(option)}"
```

`sanitize_option` 示例：

```
"1.5"  -> V_1_5
"7bit" -> V_7BIT
none   -> NONE
```

### configurable: false

生成固定注释，或者隐藏 int config。

推荐按规范生成：

```
config SYMBOL
    int
    default 0
# Fixed: none  options: [none, even, odd]
```

其中 default 为 options 中的 index。

## 6.6 options_free: true

当 `options_free: true` 时，不生成 choice。

退化规则：

```python
if type in ("int", "uint8", "uint16", "uint32", "hex"):
    emit_numeric_config_with_range()
elif type == "string":
    emit_string_config()
elif type == "enum":
    if range exists:
        emit_int_config_with_range()
    else:
        emit_string_config()
```

示例：

```yaml
type: enum
options_free: true
range: [1200, 10500000]
default: 115200
```

生成：

```
config SYMBOL
    int "Baud Rate"
    default 115200
    range 1200 10500000
```

## 6.7 float

Kconfig 没有 float 类型。按规范转为 ×1000 的 int。

```yaml
type: float
default: 1.5
range: [0.5, 10.0]
unit: "V"
```

生成：

```
# float stored as integer x1000
config SYMBOL
    int "Voltage (V x1000)"
    default 1500
    range 500 10000
```

转换规则：

```python
kconfig_default = int(round(default * 1000))
kconfig_range = [int(round(min * 1000)), int(round(max * 1000))]
```

## 6.8 pin

### configurable: true

```yaml
tx:
  type: pin
  default:
    port: A
    number: 9
    af: GPIO_AF7_USART1
```

生成：

```
config STM32F4_UART1_PINS_TX_PORT
    string "TX Port"
    default "A"
    depends on STM32F4_UART1_ENABLE

config STM32F4_UART1_PINS_TX_PIN
    int "TX Pin Number"
    default 9
    range 0 15
    depends on STM32F4_UART1_ENABLE

config STM32F4_UART1_PINS_TX_AF
    string "TX Alternate Function"
    default "GPIO_AF7_USART1"
    depends on STM32F4_UART1_ENABLE
```

可选扩展：

```
_DIRECTION
_MODE
_PULL
_SPEED
```

但规范最低要求 `_PORT/_PIN/_AF` 三项。

### configurable: false

生成注释：

```
# STM32F4_UART1_PINS_TX_PORT = A
# STM32F4_UART1_PINS_TX_PIN  = 9
# STM32F4_UART1_PINS_TX_AF   = GPIO_AF7_USART1
```

# 7. resources 块生成

资源块按字段规则处理，但增加父级资源 enable 依赖。

## 7.1 optional 资源块

例如：

```yaml
resources:
  dma_tx:
    presence: optional
    configurable: true
    default: disabled
```

生成：

```
menu "STM32F4_UART1 Resources"

config STM32F4_UART1_DMA_TX_ENABLE
    bool "Enable DMA TX for uart1"
    default n
    depends on STM32F4_UART1_ENABLE

if STM32F4_UART1_DMA_TX_ENABLE

config STM32F4_UART1_DMA_TX_CHANNEL
    int "DMA TX Channel"
    default 4
    depends on STM32F4_UART1_ENABLE

endif

endmenu
```

资源子字段统一追加：

```
depends on <RESOURCE_ENABLE_SYMBOL>
```

## 7.2 always 资源块

如果 resource `presence: always`，不生成额外 enable，但子字段依赖外设 enable：

```
menu "STM32F4_UART1 IRQ"

config STM32F4_UART1_IRQ_PRIORITY
    int "IRQ Priority"
    default 5
    range 0 15
    depends on STM32F4_UART1_ENABLE

endmenu
```

## 7.3 configurable: false 资源字段

固定硬件资源生成注释：

```
# STM32F4_UART1_DMA_TX_STREAM = 7  (fixed by hardware)
```

如果该固定值需要被其他 Kconfig 条目依赖，可生成 hidden config。

# 8. bus_binding 生成

`bus_binding` 主要用于板上设备选择 MCU 外设，并为设备生成局部 override 配置。

## 8.1 自动 select 外设

示例：

```yaml
gps_module:
  bus_binding:
    peripheral_ref:
      # resolved 后应能知道目标是 uart1
```

生成设备 enable：

```
config BOARD_GPS_MODULE_ENABLE
    bool "Enable GPS Module (NEO-M8N)"
    select STM32F4_UART1_ENABLE
    default n
```

规则：

```python
if device.bus_binding.peripheral_ref:
    peripheral_symbol = symbol_table[referenced_peripheral_path]
    device_config.selects.append(peripheral_symbol)
```

注意：

- `select` 不会自动满足被选符号的 dependencies。
- 如果外设自身依赖复杂，可能应使用 `depends on` 或同时生成 `select` 与 `depends on`。
- 必须避免 select 环。实现中应记录 select 图，至少在调试模式下检测环。

## 8.2 override 独立条目

当板级设备覆写外设字段时，不应污染全局外设符号。

示例：

```yaml
gps_module:
  bus_binding:
    peripheral_ref:
      $override:
        baud_rate:
          default: 9600
```

生成：

```
config BOARD_GPS_MODULE_UART_BAUD_RATE
    int "GPS Module UART Baud Rate"
    default 9600
    depends on BOARD_GPS_MODULE_ENABLE
# Overrides STM32F4_UART1_BAUD_RATE when GPS Module is enabled
```

生成规则：

```python
override_symbol = f"BOARD_{DEVICE_NAME_UPPER}_{BUS_NAME_UPPER}_{FIELD_NAME_UPPER}"
```

如果 YAML 中 override 字段显式提供 `kconfig_symbol`，优先使用显式符号：

```yaml
kconfig_symbol: "BOARD_GPS_UART_BAUD_RATE"
```

生成注释：

```
# Overrides <ORIGINAL_SYMBOL> when <DEVICE_SYMBOL> is enabled
```

override 字段依赖：

```
depends on BOARD_<DEVICE>_ENABLE
```

如果 override 的原字段是 enum，则也生成 board 命名空间下的 choice。

# 9. 文件分组与结构

## 9.1 输出文件

```
output_dir/
  Kconfig
  Kconfig.uart
  Kconfig.spi
  Kconfig.i2c
  Kconfig.gpio
  Kconfig.adc
  Kconfig.timer
  Kconfig.can
  Kconfig.board
```

顶层 `Kconfig`：

```
mainmenu "Hardware Configuration"

source "Kconfig.uart"
source "Kconfig.spi"
source "Kconfig.i2c"
source "Kconfig.gpio"
source "Kconfig.adc"
source "Kconfig.timer"
source "Kconfig.can"
source "Kconfig.board"
```

只 source 实际生成的文件。

## 9.2 外设文件结构

按 `meta.kind` 分组。外设文件名为 `Kconfig.<kind>`，其中 `kind` 转为小写。`board` 类外设使用 `Kconfig-peripheral.board`，`Kconfig.board` 用于板级设备。外设 `kind` 中的字符须符合 Windows 文件名及 Kconfig `source` 路径的要求。

```
menu "UART Configuration"

comment "--- STM32F407VGT6 UART Peripherals ---"

config STM32F4_UART1_ENABLE
    bool "Enable USART1"
    default n

if STM32F4_UART1_ENABLE

config STM32F4_UART1_BAUD_RATE
    int "USART1 Baud Rate"
    default 115200

choice
    prompt "Parity Mode"
    default STM32F4_UART1_PARITY_NONE
...
endchoice

menu "STM32F4_UART1 Resources"
...
endmenu

endif

endmenu
```

## 9.3 board 文件结构

```
menu "Board Devices"

config BOARD_GPS_MODULE_ENABLE
    bool "Enable GPS Module (NEO-M8N)"
    select STM32F4_UART1_ENABLE
    default n

if BOARD_GPS_MODULE_ENABLE

config BOARD_GPS_RX_BUFFER_SIZE
    int "GPS RX Buffer Size"
    default 512
    range 256 4096

config BOARD_GPS_UART_BAUD_RATE
    int "GPS Module UART Baud Rate"
    default 9600
# Overrides STM32F4_UART1_BAUD_RATE when GPS Module is enabled

endif

endmenu
```

# 10. 条目生成伪代码

## 10.1 主入口

```python
def generate_kconfig(resolved_hw, output_dir):
    ctx = GenerationContext(resolved_hw)

    assign_symbols(ctx)
    collect_dependencies(ctx)

    grouped = group_nodes_by_kind(ctx)

    for kind, peripherals in grouped.peripherals.items():
        content = emit_peripheral_file(ctx, kind, peripherals)
        ctx.files[f"Kconfig.{kind}"] = content

    if grouped.devices:
        ctx.files["Kconfig.board"] = emit_board_file(ctx, grouped.devices)

    ctx.files["Kconfig"] = emit_top_kconfig(ctx.files)

    write_files_if_changed(output_dir, ctx.files)
```

## 10.2 外设生成

```python
def emit_peripheral(ctx, name, node):
    sym = symbol(node.path)

    emit_config_enable(sym, node)

    emit(f"if {sym}")

    for field_name, field in node.fields.items():
        emit_field(ctx, field, parent_enable=sym)

    if node.resources:
        emit_resources(ctx, node, parent_enable=sym)

    emit("endif")
```

## 10.3 字段生成

```python
def emit_field(ctx, field, parent_enable):
    if field.presence == "absent":
        return

    depends = [parent_enable] + field.depends_on

    if field.presence == "conditional":
        cond = condition_to_kconfig(field.condition, ctx)
        depends.append(cond)

    if field.presence == "optional":
        enable_sym = emit_optional_enable(field, depends)
        depends.append(enable_sym)

    if field.fields:
        for child in field.fields:
            emit_field(ctx, child, parent_enable=merge_depends(depends))
        return

    emit_typed_field(field, depends)
```

## 10.4 类型生成

```python
def emit_typed_field(field, depends):
    if field.configurable is False:
        emit_fixed_field(field, depends)
        return

    match field.type:
        case "bool":
            emit_bool(field, depends)
        case "int" | "uint8" | "uint16" | "uint32":
            emit_int(field, depends)
        case "hex":
            emit_hex(field, depends)
        case "string":
            emit_string(field, depends)
        case "enum":
            if field.options_free:
                emit_options_free(field, depends)
            else:
                emit_choice(field, depends)
        case "float":
            emit_float_as_int(field, depends)
        case "pin":
            emit_pin(field, depends)
```

# 11. Kconfig 文本输出工具

建议封装 `KconfigBuffer`：

```python
class KconfigBuffer:
    indent_level: int
    lines: list[str]

    def line(text=""):
        lines.append("    " * indent_level + text)

    def block(header):
        line(header)
        indent_level += 1

    def endblock(footer):
        indent_level -= 1
        line(footer)
```

常用函数：

```python
emit_depends(depends)
emit_default(value, type)
emit_help(text)
emit_prompt(field)
emit_range(field)
emit_comment(text)
```

## 11.1 prompt 规则

优先级：

```python
prompt = field.kconfig_prompt or field.description or humanize(field_name)
```

## 11.2 help 规则

```python
if field.kconfig_help:
    emit_help(field.kconfig_help)
elif field.description:
    emit_help(field.description)
```

Kconfig help：

```
help
  第一行说明
  第二行说明
```

# 12. 边缘情况处理

## 12.1 configurable: false 的 always 字段

处理策略：

```python
if field.presence == "always" and field.configurable is False:
    if field.type == "bool" and field.default is True:
        emit_hidden_bool_config()
    else:
        emit_fixed_comment()
```

原因：

- 普通固定值不需要用户配置。
- bool true 可能需要作为其他选项依赖目标，因此可生成 hidden config。

## 12.2 options_free: true

不生成 choice。

```python
if field.type == "enum" and field.options_free:
    if field.range:
        emit_int()
    else:
        emit_string()
```

保留 range：

```
range MIN MAX
```

## 12.3 float

统一乘以 1000：

```python
default = round(default * 1000)
range = [round(min * 1000), round(max * 1000)]
```

输出注释：

```
# float stored as integer x1000
```

## 12.4 pin default 为 null

如果 `type: pin` 但 `default: null`：

- configurable true：仍生成 PORT/PIN/AF，但 default 使用空值或安全值。
- configurable false：生成注释说明未绑定。

推荐：

```
config SYMBOL_PORT
    string "Port"
    default ""

config SYMBOL_PIN
    int "Pin Number"
    default 0
    range 0 15

config SYMBOL_AF
    string "Alternate Function"
    default ""
```

同时生成注释：

```
# Pin default is null; board or user must provide a value.
```

## 12.5 enum option 转符号

必须保证合法 Kconfig symbol：

```
"0.5"       -> V_0_5
"16_9"      -> V_16_9
"7bit"      -> V_7BIT
"msb_first" -> MSB_FIRST
```

## 12.6 Kconfig 字符串转义

必须转义：

```
" -> \\"
\\ -> \\\\
```

## 12.7 depends on 与 select 的风险

`select` 会强制打开目标符号，但不会自动满足目标符号的 `depends on`。

建议：

- 对简单外设 enable 使用 `select`。
- 如果目标外设有复杂依赖，同时给板级设备追加 `depends on`。
- 内部维护 select 图，避免设备 A select B，B 又 select A。

## 12.8 重复写文件优化

写出前比较内容：

```python
if old_content == new_content:
    skip_write()
else:
    write_file()
```

避免触发不必要的增量构建。

# 13. 推荐接口

## 13.1 Python API

```python
def generate_kconfig(
    resolved_hw: dict,
    output_dir: str | Path,
    *,
    emit_resolved_map: bool = True,
    strict: bool = True,
) -> GenerationResult:
    ...
```

返回：

```python
GenerationResult:
    files_written: list[Path]
    files_unchanged: list[Path]
    symbol_map: dict
    warnings: list[str]
```

## 13.2 可选调试输出

生成：

```
hw_kconfig_map.json
```

结构：

```json
{
  "STM32F4_UART1_BAUD_RATE": {
    "file": "Kconfig.uart",
    "field_path": "/peripherals/uart1/fields/baud_rate",
    "type": "uint32",
    "default": 115200
  }
}
```

用途：

- IDE 反查。
- 调试符号冲突。
- 定位 YAML 来源。

# 14. 最终输出示例结构

```
build/kconfig/
  Kconfig
  Kconfig.uart
  Kconfig.spi
  Kconfig.i2c
  Kconfig.gpio
  Kconfig.board
  hw_kconfig_map.json
```

顶层 `Kconfig` 示例：

```
mainmenu "Hardware Configuration"

source "build/kconfig/Kconfig.uart"
source "build/kconfig/Kconfig.spi"
source "build/kconfig/Kconfig.i2c"
source "build/kconfig/Kconfig.gpio"
source "build/kconfig/Kconfig.board"
```

如果构建系统要求相对路径，则输出：

```
source "Kconfig.uart"
source "Kconfig.spi"
source "Kconfig.i2c"
source "Kconfig.gpio"
source "Kconfig.board"
```

# 15. 实现顺序建议

1. 先实现符号分配和重复检测。
2. 实现 bool/int/hex/string 基础字段生成。
3. 实现 enum choice。
4. 实现 pin 展开。
5. 实现 presence optional/conditional 依赖。
6. 实现 resources。
7. 实现 board devices。
8. 实现 bus_binding select。
9. 实现 override 独立条目。
10. 加入文件分组、顶层 Kconfig 和 map 输出。