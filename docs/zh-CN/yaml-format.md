# YAML 描述规范

[English guide](../yaml-format.md) · **简体中文**

**适用范围：** MCU 内部外设 + 板级外部设备的统一描述，用于驱动 Python 解析器自动生成 Kconfig 配置菜单。

---

# 设计哲学：三元核心原则

每一个可描述的硬件资源，无论是外设还是板上设备，所有字段都必须能回答三个问题：

| 问题 | 对应键 | 说明 |
| --- | --- | --- |
| **有什么（What）** | `presence` | 该字段/外设在硬件上是否存在，以及存在条件 |
| **能配置什么（Configuration）** | `configurable` + `options`/`range` | 是否允许用户在 Kconfig 中修改，以及合法值域 |
| **默认值是什么（Default）** | `default` | 开箱即用的默认配置值 |

三元原则是规范的**最高优先级约束**：Python 解析器会以这三个键为锚点生成 Kconfig 条目，任何模板或实例都不得省略这三个键。

---

# 核心数据类型

## `presence` 枚举值

```
always       # 硬件固定存在，无条件出现在 Kconfig 中
optional     # 硬件可选，需要用户显式使能（生成 bool 型 Kconfig 条目）
conditional  # 依赖其他配置项，条件成立时才出现（需配合 condition 字段）
absent       # 声明此字段在本实例中不存在（用于子类屏蔽父类字段）
```

### `condition` 表达式语法

在presence=conditional时候必须填。

条件表达式使用类 Kconfig 的逻辑语法，引用同一外设/设备内的字段名：

```
"hardware_flow_control.default != disabled"
"fifo_enabled.default == true && dma_mode.default != none"
"@BOARD_FEATURE_GPS == y"   # @ 前缀表示引用全局 Kconfig 符号
```

## `configurable` 语义

```
true   # Python 生成可修改的 Kconfig 条目（config / choice）
false  # Python 生成只读注释或 imply 条目，用户不可修改
```

## `type` 支持的数据类型

```
bool     → Kconfig bool
int      → Kconfig int（需配合 range）
hex      → Kconfig hex
string   → Kconfig string
enum     → Kconfig choice（需配合 options 列表）
uint8 / uint16 / uint32  → 同 int，附加位宽校验
float    → 特殊：Python 转换为 × 1000 的 int 存入 Kconfig
pin      → 引脚描述复合类型（见 2.4）
ref      → 跨实例引用（见 第五章）
```

## `pin` 复合类型

引脚描述是板级设计的核心，用一个子对象统一表达：

```yaml
tx_pin:
  type: pin
  presence: always
  configurable: true
  default:
    port: A
    number: 9
    af: GPIO_AF7_USART1   # 复用功能编号（MCU 特定，可为 null）
    direction: output
    mode: alternate       # gpio / alternate / analog / input
    pull: none            # none / up / down
    speed: high           # low / medium / high / very_high（MCU 特定，可为 null）
```

---

# 继承与扩展语法

## `$extends`：模板继承

用于声明当前节点继承自某个基类模板，支持**跨文件**继承：

```yaml
$extends: "peripheral_types.yaml#/templates/base_uart"
```

对于其语义规则，需要分层讨论：

```
外设实例（uart1）
  └── 顶层属性（presence / configurable / default / kconfig_symbol…）  ← 层次 A
        └── fields 块、resources、bus_binding等
              └── 字段对象（baud_rate / pins / fifo_mode…）             ← 层次 B
                    └── 字段属性（type / presence / default / options…） ← 层次 C
```

### 顶层属性（外设/设备整体属性）

以层次A为例：

顶层属性（`presence`、`configurable`、`default`、`kconfig_symbol` 等）采用**显式键覆盖**：子类写了哪个键就覆盖哪个，没写的继承父类。

### fields、resources、bus_binding

这三个是B层常用的属性：

```yaml
# 父类 base_uart
presence:     optional
configurable: true
default:      disabled
kconfig_symbol: null        # 父类无符号名

# 子类 uart1（$extends base_uart）
presence:     optional      # 显式写了 → 覆盖（值相同也要写，表明是有意为之）
configurable: true          # 显式写了 → 覆盖
default:      disabled      # 显式写了 → 覆盖
kconfig_symbol: "STM32F4_UART1_ENABLE"  # 显式写了 → 覆盖
# meta 没写 → 继承父类 meta（然后子类 meta 内部再做键级合并）
```

这是核心层次，规则如下：

**默认行为：键级合并（Key-level Merge）**

子类字段对象中出现的每一个键，覆盖父类同名字段对象中的对应键；子类未出现的键，从父类继承。**不是整体替换。**

```yaml
# 父类 base_uart 中的 baud_rate
baud_rate:
  type:         uint32       # 键1
  presence:     always       # 键2
  configurable: true         # 键3
  default:      115200       # 键4
  options:      [9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600]
  unit:         "bps"        # 键6
  description:  "UART 波特率"  # 键7

# 子类 uart1 中的 baud_rate（键级合并）
baud_rate:
  default:  9600             # ← 仅覆盖 default
  options:  [9600, 19200, 115200]  # ← 仅覆盖 options（收窄）
  kconfig_symbol: "STM32F4_UART1_BAUD_RATE"  # ← 新增键

# Python 解析后的合并结果：
baud_rate:
  type:         uint32       # 继承自父类
  presence:     always       # 继承自父类
  configurable: true         # 继承自父类
  default:      9600         # 子类覆盖
  options:      [9600, 19200, 115200]  # 子类覆盖
  unit:         "bps"        # 继承自父类
  description:  "UART 波特率"  # 继承自父类
  kconfig_symbol: "STM32F4_UART1_BAUD_RATE"  # 子类新增
```

<aside>
💡

对于fields、resources、bus_binding这三个属性，可能你中有我，我中有你，例如：

```yaml
      dma_tx:
        presence: optional
        configurable: true
        default: disabled
        fields:
          controller:
            <<: *_dma_controller_field
            configurable: false
            default: 1
          channel:
            <<: *_dma_channel_field
            configurable: false
            default: 1
```

</aside>

### 完全替换

当子类需要完全抛弃父类字段定义、从零开始时（例如改变type），在字段对象内添加$replace: true。此时父类该字段的**所有键**被丢弃，以子类定义为准，子类必须提供三元核心键（presence、configurable、default）。

```yaml
# 子类完全重新定义 baud_rate（与父类定义无关）
baud_rate:
  $replace:     true            # ← 声明完全替换，不继承父类任何键
  type:         enum            # 改变了 type（原来是 uint32，现在改为 enum）
  presence:     always          # 必须重新提供三元核心
  configurable: true
  default:      "9600"
  options:      ["9600", "115200"]
  description:  "重新定义的波特率字段（enum 类型）"
```

### 嵌套子对象的深度合并

以层次C为例：

当字段对象内有**嵌套子对象**（例如 `pins` 字段下有 `tx`、`rx` 等子字段）时，默认的键级合并只到第一层（即 `pins` 这个键整体被替换）。若需要进入 `pins` 内部只修改 `tx` 而保留 `rx`，需要加 `$merge: true`：

```yaml
# 父类 base_uart 中的 pins（嵌套结构）
pins:
  presence:     always
  configurable: false
  default:      null
  fields:
    tx: { type: pin, presence: always, configurable: true, default: null }
    rx: { type: pin, presence: always, configurable: true, default: null }
    rts: { type: pin, presence: conditional, ... }
    cts: { type: pin, presence: conditional, ... }

# ── 情况1：不加 $merge（默认键级合并）────────────────────────────────────
# 子类 uart1 的 pins（覆盖 configurable 和 default，fields 整体替换）
pins:
  configurable: true         # 覆盖父类 false
  default: *_uart1_default_pins  # 覆盖父类 null
  fields:                    # 整体替换父类 fields（tx/rx/rts/cts 全部重定义）
    tx:  { type: pin, presence: always,       configurable: true, default: { port: A, number: 9, ... } }
    rx:  { type: pin, presence: always,       configurable: true, default: { port: A, number: 10, ... } }
    rts: { type: pin, presence: conditional,  configurable: true, default: { port: A, number: 12, ... } }
    cts: { type: pin, presence: conditional,  configurable: true, default: { port: A, number: 11, ... } }

# ── 情况2：加 $merge（深度合并到 fields 内部）────────────────────────────
# 适用场景：子类只想修改 tx 引脚，rx/rts/cts 完全继承父类
pins:
  $merge:  true              # ← 声明深度合并，进入 fields 内部
  configurable: true
  default: *_uart1_default_pins
  fields:
    tx:                      # 只覆盖 tx
      default: { port: A, number: 9, af: GPIO_AF7_USART1, ... }
    # rx / rts / cts 未出现 → 完全继承父类定义
```

**`$merge: true` 的递归规则：** 合并会递归进入所有嵌套子对象，直到遇到标量值（字符串、数字、布尔）或 `$replace: true` 为止。

### `$extends` 合并优先级总结

```yaml
优先级（高→低）：
  1. 子类显式声明的键（包含 $replace）
  2. $merge 深度合并后的子键
  3. 父类中未被覆盖的键（继承）

冲突解决规则：
  - 同名标量键：子类值覆盖父类值
  - 同名对象键（无 $merge）：子类对象整体替换父类对象
  - 同名对象键（有 $merge）：递归键级合并
  - $replace: true：父类该字段所有键全部丢弃
```

## `options` 的继承与覆盖规则

`options` 作为一个特殊键，单纯的"键级合并"不够用，需要四种显式语义：

| 操作 | 语法 | 语义 | 校验规则 |
| --- | --- | --- | --- |
| **收窄**（默认） | `options: [...]` | 子类提供的必须是父类的子集 | 解析器校验，不是子集则报错 |
| **扩展** | `options_add: [...]` | 在父类选项基础上追加新选项 | 不允许重复 |
| **强制替换** | `options_replace: [...]` | 完全丢弃父类选项，使用新列表 | 无校验，显式声明意图 |
| **解除限制** | `options_free: true` | 移除 options 约束，变为自由输入 | 需同时指定 `range` 或 `type` |

YAML示例：

```yaml
# 父类 base_uart 中的 baud_rate
baud_rate:
  type:    uint32
  options: [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200,
            230400, 460800, 921600, 1000000, 2000000]
  default: 115200

# ── 场景1：收窄选项（子类只支持低速，高速选项去掉）────────────────────
baud_rate:
  options: [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200]
  # 解析器校验：[1200...115200] ⊆ 父类列表 → OK
  # 若写了 [115200, 500000]，500000 不在父类列表 → 报错，必须用 options_replace

# ── 场景2：扩展选项（子类硬件支持更高波特率）────────────────────────────
baud_rate:
  options_add: [4000000, 8000000]
  # 合并结果：父类列表 + [4000000, 8000000]

# ── 场景3：强制替换（子类硬件完全不同，选项与父类无关）────────────────
baud_rate:
  options_replace: [31250, 38400, 115200]  # MIDI 设备等特殊用途
  default: 31250

# ── 场景4：解除限制（子类允许用户输入任意波特率）────────────────────────
baud_rate:
  options_free: true          # 移除 options 约束
  range: [1200, 10500000]     # 改为范围校验（必须同时提供 range 或 type=int）
  default: 115200
  kconfig_help: >
    Enter any baud rate between 1200 and 10500000.
    Accuracy depends on system clock.
```

### `$override` 中的 options 处理规则

`$override` 遵循相同的四种语义，但有一个额外约束：**`$override` 默认只允许收窄，不允许扩展或替换**，除非在 `$override` 块上添加 `$strict: false`。

```yaml
bus_binding:
  peripheral_ref:
    $ref: "peripherals.yaml#/peripherals/uart1"
    $override:
      baud_rate:
        default: 9600
        options: [9600, 115200]      # OK：收窄，通过子集校验
        # options_add: [...]         # 默认禁止：$override 不允许扩展
        # options_replace: [...]     # 默认禁止：$override 不允许替换

    # 若确实需要在 $override 中替换 options：
    # $strict: false                 # 添加此标记后解除限制（需注释说明原因）
    # $override:
    #   baud_rate:
    #     options_replace: [31250]
```

## 父类 `presence: optional` 字段的子类处理规则

父类声明 `presence: optional` 意味着：**该字段硬件上可能存在，需要用户主动使能**。子类有五种处理方式：

```yaml
父类 presence: optional
       │
       ├── 子类不写此字段        → 继承 optional（用户可选）
       ├── 子类 presence: optional    → 同上，显式确认（推荐写出，意图清晰）
       ├── 子类 presence: always      → 升级为必选（硬件固定存在，强制出现）
       ├── 子类 presence: absent      → 屏蔽（硬件不支持，从 Kconfig 消失）
       └── 子类 presence: conditional → 转为条件显示（增加依赖条件）
```

### 继承 optional（不写 = 继承）

```yaml
# 父类：hardware_flow_control presence: optional
# 子类 uart1 不写此字段 → 用户可在 Kconfig 中选择是否使用流控
# 解析器生成：
# config STM32F4_UART1_HW_FLOW_CTRL
#     bool "USART1 Hardware Flow Control"
#     depends on STM32F4_UART1_ENABLE
```

### 升级为 always（硬件确认存在，但在某个子类中它是固定特性）

```yaml
# 例如：某 MCU 的 RS-485 控制器固件强制启用，不允许关闭
rs485_mode:
  presence:     always         # 升级：硬件不可关闭
  configurable: false          # 且不允许用户配置
  default:      true
  # 解析器生成：只读注释，不生成可修改的 config 条目
```

### 屏蔽absent

```yaml
# STM32F4 USART1 没有 FIFO，父类 fifo_mode presence: optional
fifo_mode:
  presence: absent             # 屏蔽：Kconfig 中完全不出现
  # 其余键不必填写，解析器直接跳过此字段
```

### 转为conditional

```yaml
# 父类：irda_mode presence: optional（默认任何 UART 用户都可选）
# 子类：只有在低速模式下才允许启用 IrDA
irda_mode:
  presence:   conditional
  condition:  "baud_rate.default <= 115200"  # 覆写条件
  configurable: true
  default:    false
```

### presence 升降级约束表

解析器会对以下"危险升降级"发出警告或报错：

| 父类 presence | 子类 presence | 解析器行为 |
| --- | --- | --- |
| `always` | `absent` | **报错**：不允许屏蔽父类必有字段，除非加 `$force_absent: true` |
| `always` | `optional` | **警告**：降级可能导致必要配置缺失 |
| `absent` | 任何值 | **报错**：父类已屏蔽的字段不能在子类中复活（需用 `$resurrect: true`） |
| `optional` | `always` | ✅ 允许：升级为必选 |
| `optional` | `conditional` | ✅ 允许：转为条件显示 |
| `optional` | `absent` | ✅ 允许：硬件不支持 |
| `conditional` | `optional` | ✅ 允许：放宽条件 |

## `$ref`：跨文件引用

用于引用另一个 YAML 文件中的具体节点，语法：

```
$ref: "<relative_path>#/<yaml_path>"
```

示例：

```yaml
# 在 board.yaml 中引用 MCU 外设实例
peripheral_ref:
  $ref: "../../mcu/stm32f4/peripherals.yaml#/peripherals/uart1"
```

**解析器行为：**

1. 加载目标文件
2. 按 `#/` 后的路径（用 `/` 分隔层级）提取节点
3. 将提取的节点内联展开至引用位置
4. 若引用节点本身含有 `$extends`，递归解析

## `$override`：引用后局部覆写

板级设备引用 MCU 外设后，允许局部覆写外设配置，而不是复制整个外设定义：

```yaml
peripheral_ref:
  $ref: "peripherals.yaml#/peripherals/uart1"
  $override:
    baud_rate:
      default: 9600       # 仅覆盖默认值，其余字段继承
    hardware_flow_control:
      default: disabled
```

**解析器行为：**

1. 展开 `$ref` 引用
2. 将 `$override` 下的字段逐一覆盖展开节点的对应字段（字段级替换）
3. `$override` 中不出现的字段保持引用原值不变

## YAML 原生锚点（`&` / ）：同文件片段复用

用于同一文件内的**非继承性复用**（如复用一组引脚默认值、复用一段 DMA 配置）：

```yaml
# 定义锚点
_common_uart_pins: &stm32f4_uart1_default_pins
  tx: { port: A, number: 9,  af: GPIO_AF7_USART1 }
  rx: { port: A, number: 10, af: GPIO_AF7_USART1 }

# 引用锚点
pins:
  default: *stm32f4_uart1_default_pins
```

> **注意：** YAML 锚点只能在同一文件内使用，跨文件必须用 `$ref`。
> 

---

# 字段完整定义规范

每一个配置字段（field）的完整结构：

```yaml
<field_name>:
  # ── 三元核心（必填）──
  presence:     <always|optional|conditional|absent>
  configurable: <true|false>
  default:      <value>            # 与 type 匹配的默认值

  # ── 类型与值域 ──
  type:         <bool|int|hex|string|enum|uint8|uint16|uint32|float|pin|ref>
  options:      [val1, val2, ...]  # type=enum 时必填
  range:        [min, max]         # type=int/uint* 时可填

  # ── 条件依赖 ──
  condition:    "<expr>"           # presence=conditional 时必填

  # ── Kconfig 生成控制 ──
  kconfig_symbol: "UART1_BAUD"    # 可选，指定 Kconfig 符号名（默认由解析器自动生成）
  kconfig_prompt: "Baud rate"     # 可选，Kconfig 菜单显示文本
  kconfig_help:   "..."           # 可选，Kconfig help 文本
  depends_on:   ["SYMBOL_A", "SYMBOL_B && !SYMBOL_C"]  # 额外 Kconfig depends on

  # ── 元信息 ──
  description:  "字段说明"
  unit:         "bps"             # 可选，单位（用于 Kconfig prompt 显示）
```

---

# 文件组织规范

多文件标准目录结构参考，也可以自定义，但需要注意YAML中的文件路径：

```
<project_root>/
├── common/
│   ├── peripheral_types.yaml     # 所有 MCU 外设的基类模板
│   └── board_device_types.yaml   # 所有板上设备的基类模板
├── mcu/
│   └── stm32f4/
│       ├── peripherals.yaml      # STM32F4 外设实例（$extends 基类）
│       └── mcu_meta.yaml         # MCU 元信息（主频、封装、内存等）
└── boards/
    └── myboard/
        ├── board.yaml            # 板级设备实例（$ref MCU 外设）
        └── board_meta.yaml       # 板级元信息（板名、版本等）
```

## 文件顶层结构规范

每个 YAML 文件必须包含以下顶层键：

```yaml
# ── 文件头（必填）──
$type: <peripheral_types|board_device_types|mcu_peripherals|cpu_preset|board|standalone>

# ── 可选元信息 ──
meta:
  description: "文件说明"
  author: "..."
  version: "1.0.0"

# ── 主体内容（按 $type 不同而变化）──
templates:      # peripheral_types / board_device_types 文件使用
  <template_name>: { ... }

peripherals:    # mcu_peripherals 文件使用
  <instance_name>: { ... }

devices:        # board 文件使用
  <device_name>: { ... }
```

## 内核与编译目标

在 `mcu_peripherals` 或 `standalone` 文件的 `meta.cpu` 中描述具体芯片的内核。每种内核各有一个 `$type: cpu_preset` 的 YAML 文件，预设的内容在 `meta.cpu`。芯片文件可以直接填写 `core`，也可以通过 `$extends` 继承预设，并在同一映射中填写芯片特有的字段。路径相对于芯片 YAML。板级 YAML 通过 `meta.mcu_ref` 引用 MCU 文件时，会沿用展开后的配置。省略 `meta.cpu` 的旧文件仍可使用。 [内核预设](../../cpu_presets)

```yaml
meta:
  cpu:
    $extends: "cpu_presets/cortex-m4.yaml#/meta/cpu"
    fpu: single
    float_abi: softfp
    mpu: true
```

预设提供内核型号。FPU、MPU、Cache 等可选硬件按芯片手册填写。校验器在展开继承后验证最终配置，并将展开后的 `meta.cpu` 写入 `--dump-resolved` 的输出。

| 字段 | 取值和含义 |
| --- | --- |
| `core` | 必填。支持 `Cortex-M0`、`Cortex-M0+`、`Cortex-M1`、`Cortex-M3`、`Cortex-M4`、`Cortex-M7`、`Cortex-M23`、`Cortex-M33`、`Cortex-M35P` 和 `Cortex-M55`。|
| `fpu` | 默认 `none`。M4、M7、M33、M35P 支持 `single`，M7 和 M55 支持 `double`。`double` 同时支持单精度。|
| `mpu`, `icache`, `dcache` | 布尔值，按芯片手册填写，默认 `false`。`icache` 和 `dcache` 表示内核 Cache，例如 STM32F407 的 Flash ART 加速器独立于这两个字段。|
| `dsp` | 布尔值。M4、M7、M55 固定为 `true`。M33 和 M35P 需要按芯片填写，默认 `false`。其余内核固定为 `false`。|
| `mve` | Cortex-M55 的 Helium 扩展，支持 `none`、`integer` 和 `float`，默认 `none`。`float` 包含整数和浮点向量指令，并要求标量 FPU。|
| `float_abi` | `soft` 使用软件浮点。`softfp` 使用软浮点调用约定并允许硬件指令，`hard` 使用硬浮点调用约定。有 FPU 或 MVE 时默认 `softfp`，其余默认 `soft`。GNU Arm 在 `soft` 下也会禁用 MVE 代码生成。|

校验器会拒绝内核无法实现的功能组合，例如 M0 上启用 FPU、M33 上启用内核 Cache。两个 MCU 入口声明的内核配置有冲突时，校验会失败。架构名称和 Arm GCC、Arm Compiler 6、IAR EWARM 的编译及链接参数由 Kyte 根据这些字段派生。 [CMake 接入](config-validation.md#cmake-接入) · [Arm 内核对比](https://documentation-service.arm.com/static/6267de1c7e121f01fd22d677)

## 单文件组织规范（小型项目）

当项目规模极小（< 3 个外设，< 5 个板上设备），允许将所有内容合并到单一文件。
必须用明确的顶层区段划分，并用 YAML 锚点代替 `$extends`：

```yaml
$type: standalone

templates:     # 区段1：基类模板（用锚点定义）
peripherals:   # 区段2：MCU 外设实例（用 YAML merge key <<: *anchor）
devices:       # 区段3：板上设备（$ref 指向本文件内路径 "#/peripherals/uart1"）
```

> **禁止**在单文件中大段复制粘贴相同字段；必须用锚点 + merge key `<<: *base` 进行复用。
> 

## 跨文件引用路径规则

- `$ref` 和 `$extends` 的文件部分使用**相对于当前文件**的相对路径。支持 `/` 和 `\` 作为文件路径分隔符；建议使用 `/` 编写共享配置。
- `#/` 后的 YAML 路径用 `/` 分隔层级，等同于 jq 的 `.key1.key2`
- 解析器从项目根目录（包含 `hw_project.yaml` 的目录）启动，支持路径标准化

---

# 外设模板规范（peripheral_types）

外设模板文件描述**外设种类的抽象定义**，不绑定具体 MCU。

## 外设模板顶层结构

```yaml
templates:
  <base_name>:        # 如 base_uart、base_spi、base_i2c
    meta:
      kind: uart      # 外设种类标识（影响 Kconfig 分组）
      description: "..."

    # 外设级三元原则
    presence:     optional   # 外设整体是否存在
    configurable: true       # 外设整体是否可开关
    default:      disabled   # 外设默认使能状态（enabled/disabled）

    # 外设级资源声明
    resources:
      irq:            { ... }   # 中断资源
      dma:         { ... }   # DMA 资源（可选）     
    # 外设配置字段
    fields:
      <field_name>: { ... }     # 见第四章字段定义
```

---

# 板上设备规范（board_device_types + board）

## 板上设备基类模板

板上设备基类描述**设备种类的共性**，不绑定具体外设实例。

```yaml
templates:
  <base_device_name>:   # 如 base_i2c_device、base_uart_device
    meta:
      kind: uart_device
      bus_type: uart    # (可选)所依赖的总线类型

    presence:     optional
    configurable: true
    default:      disabled

    # 通用板级资源（所有设备共有，因为都继承了base_board_device）
    resources:
      irq_pin:    { ... }   # 中断引脚（可选）
      rst_pin:    { ... }   # 复位引脚（可选）
      pwr_pin:    { ... }   # 电源控制引脚（可选）

    # 总线绑定（抽象描述，具体实例填充）
    bus_binding:
      peripheral_ref: null  # 指向 MCU 外设实例的 $ref，由具体设备填充
      override: {}          # 允许覆写的外设配置

    # 设备自有配置字段
    fields:
      <field_name>: { ... }
```

---

# Python 解析器约定

python解析器遵循以下步骤：

1. 文件加载 + 锚点展开（YAML loader 自动）
2. $extends 继承展开     ← 含三层合并算法 + options 校验
3. $ref 展开             ← 含循环检测 + 拓扑排序
4. $override 应用        ← 含严格模式 options 校验
5. presence 合法性校验   ← 含升降级规则 + 三元核心完整性
6. condition 表达式处理  ← 含静态求值 + 作用域解析
7. Kconfig 生成          ← 最细化，6个子节点
8. 输出与后处理

## 文件加载与锚点展开

**执行者：**

Python YAML 加载器（yaml.safe_load）

**时机：**

所有自定义处理之前，读取文件时自动完成

```yaml
0.1  读取文件内容，调用 yaml.safe_load()
     └── YAML 加载器自动展开文件内所有原生锚点（& / *）和 merge key（<<）
     └── 结果：Python 原生 dict/list 树，不含任何锚点符号

0.2  读取顶层键 $type，确认文件角色
     └── 合法值：peripheral_types | board_device_types |
                  mcu_peripherals | board | standalone
     └── 不合法 → 抛出 UnknownFileTypeError，终止
     
0.3 读取顶层的meat键

0.3  将加载结果存入文件缓存 FileCache[absolute_path] = parsed_dict
     └── 后续所有 $ref 解析优先查缓存，避免重复 IO
```

## $extends 继承展开

将所有 `$extends` 引用替换为完全合并后的节点，产出不含任何 `$extends` 键的中间表示。

```yaml
1.1  深度优先遍历当前文件的所有节点，寻找含 $extends 键的节点

1.2  对每个含 $extends 的节点，执行以下步骤：

  1.2.1  解析 $extends 路径
         格式：  "<relative_path>#/<yaml_path>"
         步骤：  a. 将相对路径转为绝对路径（基于当前文件目录）
                 b. 从 FileCache 加载目标文件（未缓存则触发 Phase 0）
                 c. 按 yaml_path（以 / 分隔）提取目标节点
                 d. 若目标节点自身含有 $extends → 递归执行 1.2（最大深度 16）
                    超过深度 → 抛出 InheritanceDepthError

  1.2.2  执行三层合并算法（父类节点 ← 子类节点）

         【层次 A：顶层属性合并】
         目标键集合：presence, configurable, default, kconfig_symbol,
                      kconfig_prompt, kconfig_help, depends_on, meta,
                      description, unit, condition
         规则：子类显式出现的键 → 覆盖父类同名键
               子类未出现的键   → 保留父类值

         【层次 B：fields 块合并】
         对父类 fields 和子类 fields 做字段名级别的合并：

           对每个字段名 F：
             若 F 只在父类存在              → 保留父类定义
             若 F 只在子类存在              → 追加（新增字段）
             若 F 同时存在于父类和子类：
               子类[F] 含 $replace: true    → 丢弃父类[F]，使用子类[F]
                                              （移除 $replace 键本身）
               子类[F] 含 $merge: true      → 进入层次 C 深度合并
                                              （移除 $merge 键本身）
               否则                         → 键级合并（Key-level Merge）：
                                              对字段对象内每个属性键逐一处理：
                                                子类有该属性键 → 子类值覆盖父类值
                                                子类无该属性键 → 保留父类值

         【层次 C：$merge 深度合并】
         仅在子类字段含 $merge: true 时触发
         对字段对象内的每个值递归执行：
           若值为 dict → 递归做键级合并
           若值为标量 → 子类值覆盖父类值
           若遇到 $replace: true → 停止递归，子类整体替换

  1.2.3  将合并结果写回当前节点，移除 $extends 键

  1.2.4  合并后立即执行 options 继承校验（见 1.3）

1.3  options 继承校验（在每次 $extends 合并后执行）

  对合并结果中每个字段，检查 options 相关键：

  情况A：子类使用 options（普通列表赋值）
         → 校验子类列表是否为父类列表的子集
         → 不是子集 → 抛出 OptionsNotSubsetError（列出非法值）

  情况B：子类使用 options_add
         → 将 options_add 列表追加到父类 options 末尾
         → 检查是否有重复值 → 有则抛出 OptionsDuplicateError
         → 将结果写入 options 键，移除 options_add 键

  情况C：子类使用 options_replace
         → 直接用 options_replace 列表替换 options，不做子集校验
         → 将结果写入 options 键，移除 options_replace 键

  情况D：子类使用 options_free: true
         → 检查该字段是否同时提供 range 或将 type 改为非 enum 类型
         → 未提供 → 抛出 OptionsFreeWithoutRangeError
         → 删除 options 键，保留 options_free 标记供 Phase 5 使用

  情况E：子类和父类都没有 options，字段 type 为 enum
         → 抛出 MissingOptionsForEnumError
```

## `$ref` 跨文件引用展开

将所有 `$ref` 替换为引用目标的实际内容。

```yaml
2.1  构建引用图（Reference Graph），节点为文件+路径，边为 $ref 关系
     检测环路：若存在环路 → 抛出 CircularReferenceError（打印环路路径）

2.2  按拓扑顺序展开每个 $ref

  2.2.1  解析 $ref 路径，从 FileCache 提取目标节点
         目标节点必须已经过 Phase 1 处理（无 $extends 残留）
         若目标文件尚未经过 Phase 1 → 先对其执行 Phase 0 + Phase 1

  2.2.2  将目标节点深拷贝后内联展开至 $ref 所在位置

  2.2.3  若当前节点同时含有 $override → 暂不处理，留给 Phase 3
         若只有 $ref 没有 $override   → 直接完成展开，移除 $ref 键

  2.2.4  文件内路径引用（$ref: "#/peripherals/uart1"）：
         → 引用当前文件自身，从当前文件的 Phase 1 结果中提取节点
         → 同样做深拷贝，避免共享引用导致后续修改互相污染

2.3  展开深度超过 16 层 → 抛出 RefDepthError
```

## `$override` 覆写应用

将 `$ref` + `$override` 组合中的覆写指令应用到已展开的节点。

```yaml
3.1  遍历所有含 $override 键的节点（此时 $ref 已展开为实际内容）

3.2  对 $override 下的每个字段名 F：

  3.2.1  若展开节点中不存在字段 F → 抛出 OverrideFieldNotFoundError
         （$override 只能覆写已有字段，不能新增字段）

  3.2.2  执行键级合并（与 Phase 1 层次B 相同算法）
         子类[F] 的每个属性键逐一覆盖展开节点[F] 的对应属性键

  3.2.3  options 校验（默认严格模式）：
         检查 $override 所在节点是否声明 $strict: false
           若否（严格模式）：
             options        → 子集校验，不通过则报错
             options_add    → 抛出 OverrideOptionsAddForbiddenError
             options_replace → 抛出 OverrideOptionsReplaceForbiddenError
             options_free   → 抛出 OverrideOptionsFreeeForbiddenError
           若是（$strict: false）：
             执行与 Phase 1 步骤 1.3 相同的 options 处理逻辑

3.3  应用完成后，移除 $override 和 $strict 键
```

## presence 合法性校验

检查所有节点的 presence 值是否合法，以及继承关系中的升降级是否需要豁免标记。

```yaml
4.1  遍历所有字段节点，校验 presence 取值合法性
     合法值：always | optional | conditional | absent
     不合法 → 抛出 InvalidPresenceValueError

4.2  对经过 $extends 合并的字段，校验 presence 升降级合法性
     记 parent_presence = 父类该字段的 presence
     记 child_presence  = 子类/合并结果的 presence

     规则表：
     ┌─────────────────┬──────────────┬────────────────────────────────┐
     │ parent_presence │child_presence│ 解析器行为                      │
     ├─────────────────┼──────────────┼────────────────────────────────┤
     │ always          │ absent       │ 报错：需加 $force_absent: true  │
     │ always          │ optional     │ 警告：WarnPresenceDowngrade     │
     │ always          │ conditional  │ 警告：WarnPresenceDowngrade     │
     │ absent          │ 任何非absent │ 报错：需加 $resurrect: true     │
     │ optional        │ always       │ OK                             │
     │ optional        │ absent       │ OK                             │
     │ optional        │ conditional  │ OK                             │
     │ conditional     │ optional     │ OK                             │
     │ conditional     │ absent       │ OK                             │
     │ conditional     │ always       │ OK                             │
     └─────────────────┴──────────────┴────────────────────────────────┘

4.3  豁免标记处理：
     $force_absent: true  → 允许 always → absent，移除该标记键
     $resurrect: true     → 允许 absent → 任何值，移除该标记键
     豁免标记使用后必须移除，不得进入 Kconfig 生成阶段

4.4  校验三元核心完整性：
     对每个 presence != absent 的字段：
       缺少 presence     → 抛出 MissingPresenceError
       缺少 configurable → 抛出 MissingConfigurableError
       缺少 default      → 抛出 MissingDefaultError
     注：presence=absent 的字段无需其余键
```

## condition 表达式校验与求值准备

校验所有 `presence: conditional` 字段的 condition 表达式语法，并为 Kconfig 生成准备条件映射。

```yaml
5.1  遍历所有 presence=conditional 的字段，读取 condition 键
     缺少 condition 键 → 抛出 MissingConditionError

5.2  对每个 condition 表达式执行词法分析：
     合法 token：
       字段引用  → <field_name>.default（引用同作用域兄弟字段的 default 值）
       全局引用  → @<KCONFIG_SYMBOL>（引用全局 Kconfig 符号）
       比较运算  → == | != | > | >= | < | <=
       逻辑运算  → && | || | !
       括号      → ( | )
       字面量    → 数字、字符串、布尔值（true/false）

5.3  作用域解析（字段引用的查找顺序）：
     1. 同一 fields 块内的兄弟字段
     2. 同一资源块（resources.xxx）的顶层字段
     3. 同一外设/设备实例的顶层 fields
     4. 未找到 → 抛出 ConditionFieldNotFoundError

5.4  静态求值（design-time evaluation）：
     若 condition 中所有引用字段的 default 值均可在解析阶段确定：
       → 立即求值，将 presence 降级为 always 或 absent
     若包含 @全局符号引用（运行时才确定）：
       → 保留 conditional，记录 condition 字符串供 Kconfig depends on 使用

5.5  condition 转 Kconfig 表达式：
     字段引用  → 对应字段的 kconfig_symbol（或自动生成的符号名）
     比较运算  → 保持不变
     逻辑运算  → 保持不变（Kconfig 原生支持）
     示例：
       "hardware_flow_control.default != disabled"
       → "STM32F4_UART1_HW_FLOW_CTRL != 0"
```

## Kconfig 生成

将完全展开、校验通过的节点树转换为 Kconfig 文件内容。

### 符号名自动生成规则

```yaml
优先使用字段显式定义的 kconfig_symbol 值。
若未定义，按以下规则自动生成：

外设整体使能符号：
  <MCU_FAMILY>_<PERIPHERAL_KIND><INDEX>_ENABLE
  示例：uart1 → STM32F4_UART1_ENABLE

外设字段符号：
  <MCU_FAMILY>_<PERIPHERAL_KIND><INDEX>_<FIELD_NAME_UPPER>
  示例：uart1.baud_rate → STM32F4_UART1_BAUD_RATE

资源块使能符号：
  <PERIPHERAL_SYMBOL>_<RESOURCE_NAME_UPPER>_ENABLE
  示例：uart1.dma_tx → STM32F4_UART1_DMA_TX_ENABLE

资源块子字段符号：
  <PERIPHERAL_SYMBOL>_<RESOURCE_NAME_UPPER>_<FIELD_NAME_UPPER>
  示例：uart1.dma_tx.channel → STM32F4_UART1_DMA_TX_CHANNEL

板上设备整体使能符号：
  BOARD_<DEVICE_NAME_UPPER>_ENABLE
  示例：gps_module → BOARD_GPS_MODULE_ENABLE

板上设备字段符号：
  BOARD_<DEVICE_NAME_UPPER>_<FIELD_NAME_UPPER>
  示例：gps_module.output_rate_hz → BOARD_GPS_MODULE_OUTPUT_RATE_HZ

引脚字段符号（pin 类型字段）：
  <父级符号>_<FIELD_NAME_UPPER>_PORT
  <父级符号>_<FIELD_NAME_UPPER>_PIN
  <父级符号>_<FIELD_NAME_UPPER>_AF
  示例：uart1.pins.tx → STM32F4_UART1_PINS_TX_PORT / _PIN / _AF
```

### presence 到 Kconfig 条目的映射

```yaml
【presence: always, configurable: true】
  → 生成标准 config 条目（类型由字段 type 决定，见 6.3）
  → 不生成额外的 bool 使能条目

【presence: always, configurable: false】
  → 生成注释行（# <symbol> = <default>）
  → 不生成可交互的 config 条目
  → 若 type=bool 且 default=true → 生成 config <SYMBOL> / bool / default y / ---help---

【presence: optional, configurable: true】
  步骤1：生成使能 bool 条目
    config <SYMBOL>_ENABLE
        bool "<kconfig_prompt>"
        default <y|n>               # default=enabled → y，disabled → n
        depends on <父级使能符号>
        help
          <kconfig_help>
  步骤2：对该字段下属的所有子字段，统一追加：
    depends on <SYMBOL>_ENABLE

【presence: optional, configurable: false】
  → 不生成使能 bool 条目
  → 子字段的 depends on 仍然追加（基于硬件是否实际存在）

【presence: conditional】
  → 将 condition 转换的 Kconfig 表达式追加到 depends on
  → 若 static evaluation 已确定为 absent → 跳过，不生成任何条目

【presence: absent】
  → 完全跳过，不生成任何 Kconfig 条目
```

### type 到 Kconfig 类型的映射

```yaml
type: bool       → config <SYM> / bool
type: int        → config <SYM> / int / range <min> <max>
type: uint8      → config <SYM> / int / range 0 255
type: uint16     → config <SYM> / int / range 0 65535
type: uint32     → config <SYM> / int / range 0 4294967295
type: hex        → config <SYM> / hex / range <min> <max>
type: string     → config <SYM> / string
type: float      → config <SYM> / int      # 值 × 1000 存储，prompt 中注明单位
                   comment "# float stored as integer × 1000"

type: enum（有 options，configurable: true）
  → choice
        prompt "<kconfig_prompt>"
        default <DEFAULT_SYMBOL>
    config <SYM>_<OPTION1_UPPER>
        bool "<option1>"
    config <SYM>_<OPTION2_UPPER>
        bool "<option2>"
    ...
    endchoice

type: enum（有 options，configurable: false）
  → config <SYM> / int / default <options.index(default)>
    comment "# Fixed: <default>  options: <options>"

type: enum（options_free: true）
  → 退化为 type: int 或 type: string，使用 range 约束

type: pin（configurable: true）
  → 展开为三个独立 config 条目：
    config <SYM>_PORT
        string "<kconfig_prompt> Port"
        default "<default.port>"
    config <SYM>_PIN
        int "<kconfig_prompt> Pin Number"
        default <default.number>
        range 0 15
    config <SYM>_AF
        string "<kconfig_prompt> Alternate Function"
        default "<default.af>"     # 若 af=null → default ""

type: pin（configurable: false）
  → 生成三行注释：
    # <SYM>_PORT = <default.port>
    # <SYM>_PIN  = <default.number>
    # <SYM>_AF   = <default.af>
```

### resources 块的 Kconfig 生成

```yaml
resources 块下每个资源（irq / dma_tx / dma_rx / cs_pin 等）
按照与普通字段相同的 presence 规则处理，额外规则：

资源块自身（如 dma_tx）：
  presence: optional → 生成使能 bool：
    config <PERIPHERAL_SYM>_DMA_TX_ENABLE
        bool "Enable DMA TX for <peripheral>"
        depends on <PERIPHERAL_SYM>_ENABLE

资源块内的子字段（如 dma_tx.channel）：
  统一追加 depends on <PERIPHERAL_SYM>_DMA_TX_ENABLE

资源块内 presence: always, configurable: false 的字段：
  → 仅生成注释（硬件固定值，用户无需配置）
  示例：dma_tx.stream（STM32F4 固定 Stream7）→
    # STM32F4_UART1_DMA_TX_STREAM = 7  (fixed by hardware)
```

### bus_binding 的 Kconfig 生成

```yaml
对每个板上设备的 bus_binding.peripheral_ref：

步骤1：提取引用的外设实例的使能符号
  示例：$ref → uart1 → STM32F4_UART1_ENABLE

步骤2：在板上设备的使能 config 条目下追加：
  select STM32F4_UART1_ENABLE
  示例生成结果：
    config BOARD_GPS_MODULE_ENABLE
        bool "Enable GPS Module (NEO-M8N)"
        select STM32F4_UART1_ENABLE      # ← 自动生成
        default n
        help
          ...

步骤3：若存在 $override 字段，为被覆写字段生成独立 config 条目
  （使用 board 设备命名空间的符号名，不污染外设全局符号）
  示例：$override.baud_rate → BOARD_GPS_MODULE_UART_BAUD_RATE
        并生成注释：# Overrides STM32F4_UART1_BAUD_RATE when GPS is enabled
```

### Kconfig 文件结构与分组

```yaml
输出文件结构（按 meta.kind 分组）：

Kconfig（顶层，由构建系统 source）
├── Kconfig.uart          # kind=uart 的所有外设
├── Kconfig.spi           # kind=spi
├── Kconfig.i2c           # kind=i2c
├── Kconfig.gpio          # kind=gpio
├── Kconfig.adc           # kind=adc
├── Kconfig.timer         # kind=timer
├── Kconfig.can           # kind=can
└── Kconfig.board         # 所有板上设备

每个 Kconfig.xxx 文件内部结构：
  menu "<KIND> Configuration"
      comment "--- <MCU_MODEL> <KIND_UPPER> Peripherals ---"

      config <PERIPHERAL1>_ENABLE
          ...

      if <PERIPHERAL1>_ENABLE
          config <PERIPHERAL1>_<FIELD1>
              ...
          menu "<PERIPHERAL1> Resources"
              config <PERIPHERAL1>_DMA_TX_ENABLE
                  ...
          endmenu
      endif

  endmenu
```

### 输出与后处理

```yaml
7.1  将各 Kconfig.xxx 写入构建目录
     若文件内容与上次相同 → 跳过写入（避免触发不必要的重新构建）

7.2  生成 hw_resolved.yaml（可选，调试用）
     将 Phase 0~5 完全展开后的中间表示序列化输出
     所有 $extends / $ref / $override / 锚点均已展开
     所有 options 继承已解析
     所有 presence 校验已通过
     树中带 __ 前缀的是展开阶段写入的内部出处键，不属于用户可书写字段：
       __ref_source             引用目标在树内的路径，供 select 按符号表反查
       __board_override_fields    该 bus_binding 显式 $override 过的字段名集合
       __override_kconfig_symbol  覆写字段显式声明的 Kconfig 符号
       __original_kconfig_symbol  应用覆写前的原字段符号，用于生成来源注释
     请在传给下游的中间表示中保留这些键，确保生成器能恢复引用与覆写的语义
     用途：供开发者审查合并结果，排查继承歧义

7.3  生成 hw_kconfig_map.json（可选，IDE 集成用）
     格式：{ "KCONFIG_SYMBOL": { "file": "...", "field_path": "...",
                                  "type": "...", "default": ... } }
     用途：IDE 插件/脚本可用此文件反查某个 Kconfig 符号对应的 YAML 源头

7.4  退出码约定：
     0  → 全部成功
     1  → 有报错（Error 级别，Kconfig 未生成）
     2  → 只有警告（Warning 级别，Kconfig 已生成但可能存在隐患）
```

## 错误与警告速查表

| 错误码 | 级别 | 触发条件 |
| --- | --- | --- |
| `UnknownFileTypeError` | Error | `$type` 值非法 |
| `InheritanceDepthError` | Error | `$extends` 链深度超过 16 |
| `CircularReferenceError` | Error | `$ref` 存在环路 |
| `RefDepthError` | Error | `$ref` 展开深度超过 16 |
| `OverrideFieldNotFoundError` | Error | `$override` 指定了不存在的字段 |
| `OptionsNotSubsetError` | Error | 子类 `options` 不是父类的子集 |
| `OptionsDuplicateError` | Error | `options_add` 引入了重复值 |
| `OptionsFreeWithoutRangeError` | Error | `options_free: true` 但未提供 `range` |
| `MissingOptionsForEnumError` | Error | `type: enum` 但无 `options` |
| `OverrideOptionsAddForbiddenError` | Error | 严格模式下 `$override` 中使用 `options_add` |
| `MissingPresenceError` | Error | 非 absent 字段缺少 `presence` 键 |
| `MissingConfigurableError` | Error | 非 absent 字段缺少 `configurable` 键 |
| `MissingDefaultError` | Error | 非 absent 字段缺少 `default` 键 |
| `InvalidPresenceValueError` | Error | `presence` 取值非法 |
| `PresenceForceAbsentRequired` | Error | `always → absent` 未加 `$force_absent: true` |
| `PresenceResurrectRequired` | Error | `absent → 非absent` 未加 `$resurrect: true` |
| `MissingConditionError` | Error | `presence: conditional` 字段缺少 `condition` 键 |
| `ConditionFieldNotFoundError` | Error | `condition` 表达式引用了不存在的字段 |
| `MissingPresenceError` | Error | 三元核心不完整 |
| `WarnPresenceDowngrade` | Warning | `always → optional/conditional` |
| `WarnOptionsNarrowEmpty` | Warning | 收窄后 `options` 列表为空 |

---

# 命名约定

| 对象 | 命名风格 | 示例 |
| --- | --- | --- |
| 模板名 | `base_<kind>` | `base_uart`, `base_i2c_device` |
| MCU 外设实例名 | `<kind><index>` 小写 | `uart1`, `spi2`, `i2c1` |
| 板上设备实例名 | `<功能描述>` 小写下划线 | `gps_module`, `oled_display` |
| Kconfig 符号 | 自动生成规则：`<SCOPE>_<FIELD>` 全大写 | `UART1_BAUD_RATE`, `GPS_MODULE_ENABLE` |
| YAML 锚点名 | `_<描述>` 下划线前缀 | `&_uart_common_fields` |

---

*本规范由 Python 解析器严格执行，任何不符合规范的 YAML 文件将在解析阶段报错并终止 Kconfig 生成。*