# .config 验证规范

[English guide](../config-validation.md) · **简体中文**

# 1. 目标与边界

`.config` 事后校验用于在 `menuconfig` 生成配置后，验证最终配置是否仍符合原始硬件 YAML 描述经解析、继承、引用、覆写后的约束。

校验目标：

- 捕获 Kconfig 生成器缺陷。
- 捕获用户手工修改 `.config` 导致的非法值。
- 捕获 Kconfig 难以完整表达的跨字段、跨外设、板级覆写、资源绑定等约束。
- 验证 `.config` 中的符号集合、值、依赖关系与完全展开后的 YAML 中间表示一致。

本规范沿用以下语义和生成规则。 [YAML 描述规范](yaml-format.md) · [YAML 转 Kconfig 规范](kconfig-generation.md)

- `presence / configurable / default` 三元语义
- `type / options / range`
- `condition / depends_on`
- `$extends / $ref / $override`
- `resources`
- `bus_binding`
- Kconfig 符号自动生成规则
- `pin / enum / float` 到 Kconfig 的映射规则

# 2. 校验数据源

## 2.1 必需输入

| 输入 | 用途 | 要求 |
| --- | --- | --- |
| `hw_resolved.yaml` | 校验主数据源 | 必须是 Phase 0~5 后的完全展开结果，所有 `$extends`、`$ref`、`$override`、`$replace`、`$merge` 已处理完成 |
| `.config` | 被校验对象 | Kconfig 生成的最终配置文件，或等价的键值对文件 |
| Kconfig 符号生成规则 | 从 resolved YAML 推导符号 | 必须与《YAML转Kconfig规范》中的 Pass 1 符号分配规则一致 |
| YAML 描述规范 | 字段语义来源 | 用于解释 `presence`、`configurable`、`default`、`condition`、`options`、`range` 等 |

## 2.2 推荐输入

| 输入 | 用途 | 说明 |
| --- | --- | --- |
| `hw_kconfig_map.json` | 符号到 YAML 路径的反查表 | 推荐由 Kconfig 生成器输出，避免校验器重复实现复杂符号推导 |
| Kconfig 生成元信息 | 区分 `config`、`choice`、`comment`、hidden config、override config | 推荐扩展到 `hw_kconfig_map.json` 中 |
| 原始 YAML 文件集合 | 诊断用 | 事后校验原则上不依赖原始 YAML，但可用于报告源文件位置 |

## 2.3 `hw_resolved.yaml` 中需要提取的信息

校验器应遍历以下节点：

```
/peripherals/*
/peripherals/*/fields/**
/peripherals/*/resources/**
/devices/*
/devices/*/fields/**
/devices/*/bus_binding/**
```

对每个可配置对象提取：

| 字段 | 用途 |
| --- | --- |
| `presence` | 判断符号应出现、应缺失、或受条件控制 |
| `configurable` | 判断用户是否允许修改 |
| `default` | 固定值、默认值、条件静态求值基础 |
| `type` | 值类型校验 |
| `options` / `options_free` | 枚举和可选值校验 |
| `range` | 数值范围校验 |
| `condition` | 条件依赖校验 |
| `depends_on` | 额外 Kconfig 依赖校验 |
| `kconfig_symbol` | 显式符号名 |
| `fields` | 嵌套字段递归校验 |
| `resources` | 资源块和资源子字段校验 |
| `bus_binding` | 板级设备与外设绑定校验 |
| override 元信息 | 校验板级覆写符号和值是否与覆写结果一致；若 `hw_resolved.yaml` 不保留该元信息，则由 `hw_kconfig_map.json` 提供 |

## 2.4 `.config` 解析规则

`.config` 应解析为规范化映射：

```python
config_values: dict[str, ConfigValue]
```

解析规则：

```
CONFIG_FOO=y              -> FOO = true
FOO=y                     -> FOO = true
CONFIG_FOO=n              -> FOO = false
# CONFIG_FOO is not set   -> FOO = false
CONFIG_NUM=123            -> NUM = 123
CONFIG_HEX=0x10           -> HEX = 0x10
CONFIG_STR="abc"          -> STR = "abc"
```

符号比较时统一去掉可选的 `CONFIG_` 前缀。内部校验使用 Kconfig 符号本体，例如：

```
STM32F4_UART1_ENABLE
```

而不是：

```
CONFIG_STM32F4_UART1_ENABLE
```

# 3. 错误级别

| 级别 | 含义 | 构建处理建议 |
| --- | --- | --- |
| Fatal Error | 校验器无法可信执行校验，例如输入缺失、`.config` 无法解析、`hw_resolved.yaml` 与符号映射不一致 | 立即终止构建 |
| Error | `.config` 与 YAML 约束不一致，最终固件配置不可信 | 终止构建 |
| Warning | 存在可疑配置、冗余符号或 Kconfig 表达能力之外的潜在风险，但未直接违反 YAML 约束 | 默认允许继续，可由 CI 配置提升为 Error |

# 4. 校验总流程

```
读取 hw_resolved.yaml
        |
        v
构建 YAML 节点索引与字段索引
        |
        v
分配或读取 Kconfig 符号表
        |
        v
根据 presence/configurable/type 生成期望符号集合
        |
        v
解析 .config 为规范化键值表
        |
        v
执行符号集合校验
        |
        v
执行值类型和值域校验
        |
        v
执行固定值、条件、depends_on、choice、pin、override、resource、bus_binding 校验
        |
        v
输出诊断报告和退出码
```

伪代码：

```python
resolved = load_yaml("hw_resolved.yaml")
symbol_map = load_or_build_symbol_map(resolved, "hw_kconfig_map.json")
actual = parse_dot_config(".config")

expected = build_expected_symbols(resolved, symbol_map)

for rule in validation_rules:
    rule.check(resolved, symbol_map, expected, actual)

emit_report()
```

# 5. 期望符号模型

校验器必须先根据 resolved YAML 建立 `ExpectedSymbol` 列表。

```python
ExpectedSymbol:
    symbol: str
    yaml_path: str
    type: bool | int | hex | string | enum | uint8 | uint16 | uint32 | float | pin
    emission: config | choice_option | hidden_config | fixed_comment | absent | virtual
    presence: always | optional | conditional | absent
    configurable: bool
    default: any
    options: list | None
    range: [min, max] | None
    depends: list[str]
    owner_enable_symbol: str | None
    condition: str | None
```

## 5.1 `presence` 到期望符号

| YAML 语义 | 期望 `.config` 行为 |
| --- | --- |
| `presence: absent` | 不允许出现对应符号及其派生符号 |
| `presence: always, configurable: true` | 应出现对应可配置符号，除非 Kconfig 对默认值省略；省略时按默认值参与后续校验 |
| `presence: always, configurable: false` 且生成 fixed comment | `.config` 中不应出现该符号；实际值视为 YAML `default` |
| `presence: always, configurable: false` 且生成 hidden config | `.config` 中若出现，必须等于 YAML `default`；若未出现，按默认值处理 |
| `presence: optional, configurable: true` | 先校验 enable 符号；启用后再校验其值或子字段 |
| `presence: optional, configurable: false` | 不生成用户可改 enable；实际存在性由 YAML 默认值和父级依赖决定 |
| `presence: conditional` | 条件满足时按 `always` 或 `optional` 的实际生成规则校验；条件不满足时不允许出现可见符号 |

# 6. 校验规则

## 6.1 输入完整性校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostInputResolvedYamlExists` | 每次校验 | `hw_resolved.yaml` 必须存在且可解析为映射对象 | Fatal Error | YAML 转 Kconfig：输出 `hw_resolved.yaml` |
| `PostInputDotConfigExists` | 每次校验 | `.config` 必须存在且可解析为键值表 | Fatal Error | Kconfig 输出约定 |
| `PostInputNoUnresolvedControlKey` | 加载 `hw_resolved.yaml` 后 | resolved 树中不得残留 `$extends`、`$ref`、`$override`、`$strict`、`$replace`、`$merge` | Fatal Error | YAML 描述规范：Phase 0~5 展开规则 |
| `PostInputSymbolMapConsistent` | 存在 `hw_kconfig_map.json` 时 | map 中每个符号必须能反查到 resolved YAML 路径；每个可生成符号的 YAML 节点必须在 map 中存在 | Fatal Error | YAML 转 Kconfig：`hw_kconfig_map.json` |

## 6.2 Kconfig 符号集合校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostSymbolKnown` | `.config` 中每个符号 | 若符号不在 expected symbol set 中，且不是显式允许的外部全局符号，则报告未知符号 | Warning |  |
| YAML 描述规范：Kconfig 符号自动生成规则 |  |  |  |  |
| `PostSymbolDuplicateInConfig` | 解析 `.config` 时 | 同一规范化符号出现多次且值不一致，报错；值一致则警告 | Error / Warning | Kconfig 键值唯一性 |
| `PostSymbolGeneratedNameMatch` | 构建 expected symbol set 时 | 显式 `kconfig_symbol` 优先；否则按外设、设备、资源、pin、enum 规则生成；生成结果必须与 map 一致 | Fatal Error | YAML 转 Kconfig：Pass 1 符号分配 |
| `PostAbsentSymbolNotPresent` | `presence: absent` 字段 | 字段本体符号、optional enable 符号、pin 派生符号、enum choice option 符号均不得出现在 `.config` | Error | YAML 描述规范：`presence: absent` 完全跳过 |
| `PostFixedCommentNotUserSet` | `configurable: false` 且 emission 为 `fixed_comment` | `.config` 中不得出现该固定字段符号；若出现说明用户手工注入或生成器错误 | Error | YAML 描述规范：`configurable: false` 只读注释 |
| `PostRequiredSymbolResolvable` | `presence != absent` 且 emission 为 `config` / `choice_option` / `hidden_config` | 若 `.config` 未出现该符号，校验器必须能从 Kconfig 默认值或 YAML default 推导有效值；否则报错 | Error | presence 到 Kconfig 条目映射 |

## 6.3 presence 与启用状态校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostAlwaysEffectivePresent` | `presence: always` | 父级 enable 满足时，该字段必须具有有效值：来自 `.config` 或 YAML default | Error | YAML 描述规范：`presence: always` |
| `PostOptionalEnableValueValid` | `presence: optional, configurable: true` | enable 符号值必须为 bool；`default: enabled` 对应默认 `y`，`default: disabled` 对应默认 `n` | Error | YAML 转 Kconfig：optional 生成 enable bool |
| `PostOptionalDisabledChildrenAbsentOrIgnored` | optional 字段 enable 为 false | 其子字段若出现在 `.config`，不得影响有效配置；建议报告冗余配置 | Warning | YAML 转 Kconfig：子字段 depends on enable |
| `PostOptionalEnabledChildrenValid` | optional 字段 enable 为 true | 所有实际生成的子字段按其 `type/options/range/configurable` 校验 | Error | YAML 转 Kconfig：optional 子字段依赖 |
| `PostConditionalFalseNoSymbol` | `presence: conditional` 且 condition 求值为 false | 对应字段符号、pin 派生符号、choice option、子字段不应出现在 `.config` | Error | YAML 描述规范：conditional 条件成立时才出现 |
| `PostConditionalTrueValueValid` | `presence: conditional` 且 condition 求值为 true | 按条件成立后的字段语义继续执行类型、值域、固定值校验 | Error | YAML 描述规范：`condition` |

## 6.4 configurable 固定值校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostFixedBoolEqualsDefault` | `configurable: false, type: bool` 且生成 hidden config | `.config` 中若出现符号，必须等于 `default`；未出现则按 `default` 处理 | Error | YAML 转 Kconfig：fixed bool true 可生成 hidden config |
| `PostFixedEnumEqualsDefaultIndex` | `configurable: false, type: enum` 且生成隐藏 int | `.config` 值必须等于 `options.index(default)` | Error | YAML 转 Kconfig：fixed enum 用 index 表示 |
| `PostFixedScalarNotOverridden` | `configurable: false` 且生成 fixed comment | `.config` 中不得出现用户可改值；有效值必须取 YAML `default` | Error | YAML 描述规范：用户不可修改 |
| `PostFixedPinNotOverridden` | `configurable: false, type: pin` | `_PORT/_PIN/_AF` 等派生符号不得出现在 `.config`；有效值取 YAML `default` | Error | YAML 转 Kconfig：fixed pin 生成注释 |

## 6.5 类型和值域校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostBoolValue` | `type: bool` | 值必须为 `y/n` 或可规范化为 true/false | Error | type 到 Kconfig 映射 |
| `PostIntValue` | `type: int` | 值必须为整数，且落在 `range: [min, max]` 内 | Error | YAML 描述规范：`int` 需 `range` |
| `PostUint8Value` | `type: uint8` | 值必须为整数，且落在 `0..255` 与 YAML `range` 的交集内 | Error | YAML 转 Kconfig：uint8 range |
| `PostUint16Value` | `type: uint16` | 值必须为整数，且落在 `0..65535` 与 YAML `range` 的交集内 | Error | YAML 转 Kconfig：uint16 range |
| `PostUint32Value` | `type: uint32` | 值必须为整数，且落在 `0..4294967295` 与 YAML `range` 的交集内 | Error | YAML 转 Kconfig：uint32 range |
| `PostHexValue` | `type: hex` | 值必须为合法十六进制或可解析整数，且落在 `range` 内 | Error | YAML 转 Kconfig：hex range |
| `PostStringValue` | `type: string` | 值必须为字符串；反转义后参与比较 | Error | YAML 转 Kconfig：string |
| `PostFloatScaledValue` | `type: float` | `.config` 中值必须为整数，且等于实际浮点值乘以 1000 后的存储单位；范围也按 `range * 1000` 校验 | Error | YAML 转 Kconfig：float 转 int x1000 |
| `PostOptionsValue` | 字段存在 `options` 且不是 enum choice option 形式 | 有效值必须属于 `options` | Error | YAML 描述规范：`options` |
| `PostRangeValue` | 字段存在 `range` | 有效值必须在闭区间 `[min, max]` 内 | Error | YAML 描述规范：`range` |

## 6.6 enum / choice 校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostEnumChoiceExactlyOne` | `type: enum, configurable: true, options_free != true` | 该 enum 对应的所有 choice option 符号中，必须且只能有一个为 `y` | Error | YAML 转 Kconfig：enum 生成 choice |
| `PostEnumChoiceDefaultAllowed` | enum choice 未显式出现在 `.config` 时 | 使用 YAML `default` 推导选中项；`default` 必须属于 `options` | Error | YAML 描述规范：enum 需 options |
| `PostEnumChoiceSelectedInOptions` | enum choice 有选中项 | 选中的 option 必须能反向映射到 YAML `options` 中的一个值 | Error | YAML 转 Kconfig：`sanitize_option` |
| `PostEnumNoIllegalOptionSymbol` | `.config` 中出现 `<FIELD_SYMBOL>_*` | 若该符号不是由 YAML `options` 派生出的 option symbol，则报告未知 enum option | Error | YAML 转 Kconfig：choice 子符号生成 |
| `PostOptionsFreeNotChoice` | `options_free: true` | 不应出现 choice option 符号；应按退化后的 int/string/hex 规则校验主符号 | Error | YAML 转 Kconfig：`options_free` 退化规则 |

伪代码：

```python
selected = [
    option for option in enum.options
    if get_config(option.symbol) is True
]

if len(selected) != 1:
    error("enum choice must select exactly one option")
```

## 6.7 pin 复合类型校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostPinRequiredSubSymbols` | `type: pin, configurable: true` 且字段有效存在 | 至少校验 `_PORT`、`_PIN`、`_AF` 三个派生符号 | Error | YAML 转 Kconfig：pin 展开 |
| `PostPinPortValue` | pin `_PORT` | 值必须为字符串；若 YAML `options` 对 port 有约束，则必须属于该约束；无约束时仅做类型校验 | Error | YAML 描述规范：pin default.port |
| `PostPinNumberValue` | pin `_PIN` | 值必须为整数，按 Kconfig 映射校验 `range 0 15` | Error | YAML 转 Kconfig：pin number range |
| `PostPinAfValue` | pin `_AF` | 值必须为字符串；YAML `default.af: null` 时空字符串视为有效 | Error | YAML 描述规范：pin af 可为 null |
| `PostPinOptionalFields` | 生成器扩展 `_DIRECTION/_MODE/_PULL/_SPEED` 时 | 若这些符号存在，应分别按 YAML pin 语义校验：`mode` 为 `gpio/alternate/analog/input`，`pull` 为 `none/up/down`，`speed` 为 `low/medium/high/very_high` 或空 | Error | YAML 描述规范：pin 复合类型 |
| `PostPinAbsentNoSubSymbols` | pin 字段无效存在 | `_PORT/_PIN/_AF` 及可选扩展符号均不得出现在 `.config` | Error | presence 到 Kconfig 映射 |

## 6.8 condition 校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostConditionEvaluable` | `presence: conditional` | condition 必须能基于 `.config` 当前值、YAML default 和 `@GLOBAL_SYMBOL` 当前值求值 | Error | YAML 描述规范：condition 表达式 |
| `PostConditionFieldReferenceCurrentValue` | condition 引用 `<field>.default` | 事后校验时应使用该字段在 `.config` 中的有效值；若该字段 `configurable: false`，使用 YAML default | Error | condition 到 Kconfig 表达式 |
| `PostConditionGlobalReference` | condition 引用 `@SYMBOL` | `@SYMBOL` 必须能在 `.config` 或外部允许符号表中解析；否则无法确认条件 | Fatal Error / Warning |  |
| YAML 描述规范：全局 Kconfig 符号 |  |  |  |  |
| `PostConditionDependencySatisfied` | condition 求值为 true | 被条件控制字段必须按有效存在规则校验 | Error | presence conditional |
| `PostConditionDependencyNotSatisfied` | condition 求值为 false | 被条件控制字段不得在 `.config` 中被启用或显式赋有效值 | Error | presence conditional |

条件求值伪代码：

```python
def eval_condition(expr, scope):
    tokens = parse_condition(expr)

    for ref in field_refs(tokens):
        value = effective_value(resolve_field(scope, ref.field_name))
        replace(ref, value)

    for ref in global_refs(tokens):
        value = config_values.get(ref.symbol)
        if value is None:
            fail_or_warn(ref)

    return eval_boolean_expression(tokens)
```

## 6.9 depends_on 校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostExplicitDependsOnSatisfied` | 字段含 `depends_on` 且字段有效启用 | 每个 `depends_on` 表达式必须在 `.config` 当前值下为 true | Error | YAML 描述规范：字段完整定义 |
| `PostParentEnableSatisfied` | 字段属于外设、设备、资源或 optional 字段 | 子字段有效启用时，父级 enable 符号必须为 true | Error | YAML 转 Kconfig：depends 收集 |
| `PostResourceEnableSatisfied` | 资源子字段有效启用 | 对 optional resource，其 `<RESOURCE>_ENABLE` 必须为 true | Error | YAML 转 Kconfig：resources 子字段依赖 |
| `PostSelectTargetAvailable` | 板级设备通过 `bus_binding` select 外设 | 设备 enable 为 true 时，被 select 的外设 enable 必须为 true | Error | YAML 转 Kconfig：bus_binding select |
| `PostSelectTargetDependencies` | 被 select 外设自身存在 depends_on | 设备 enable 为 true 时，外设自身依赖也必须满足；因 Kconfig `select` 不自动满足依赖，需事后校验 | Error | YAML 转 Kconfig：select 风险说明 |

## 6.10 `$override` 与板级覆写校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostOverrideSymbolNamespace` | 存在板级 override config | 覆写字段必须使用 board 设备命名空间符号，不能直接修改被引用外设的全局符号 | Error | YAML 转 Kconfig：override 独立条目 |
| `PostOverrideOnlyWhenDeviceEnabled` | override 字段存在 | override 符号只有在对应 `BOARD_<DEVICE>_ENABLE=y` 时才有效；设备未启用但 override 被显式设置为非默认值时报告警告 | Warning | YAML 转 Kconfig：override depends on device enable |
| `PostOverrideValueMatchesResolvedField` | 设备启用且 override 字段有效 | override 值必须符合 `$override` 应用后的 resolved 字段 `type/options/range/default` | Error | YAML 描述规范：`$override` 应用 |
| `PostOverrideDoesNotPollutePeripheral` | 同一外设被多个设备引用且各自 override | 板级 override 不得改变外设全局符号的有效值；外设全局符号仍按 MCU 外设 resolved YAML 校验 | Error | YAML 转 Kconfig：不污染外设全局符号 |
| `PostOverrideOptionsConstraint` | override 字段含 options | 有效值必须落在 override 应用后的 `options` 内；若 resolved 结果未保留 override 元信息，只校验最终 `options` | Error | YAML 描述规范：override options 规则 |
| `PostOverrideFixedField` | override 后字段 `configurable: false` | 对应 board override 符号不得被用户改写；若生成 hidden config，必须等于 override 后 default | Error | configurable false 语义 |

## 6.11 resources 校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostResourcePresence` | 遍历 `resources.*` | resource 按普通字段的 `presence` 规则校验 | Error | YAML 转 Kconfig：resources 按字段规则处理 |
| `PostResourceOptionalEnable` | `resources.*.presence: optional` | 必须存在或可推导 resource enable 符号；启用时校验子字段，禁用时子字段不得有效启用 | Error | YAML 转 Kconfig：optional resource |
| `PostResourceAlwaysChildren` | `resources.*.presence: always` | 不要求额外 resource enable，但子字段必须依赖外设 enable 并按类型校验 | Error | YAML 转 Kconfig：always resource |
| `PostResourceFixedValue` | resource 子字段 `configurable: false` | `.config` 不得覆盖 fixed comment；hidden config 必须等于 default | Error | YAML 转 Kconfig：固定硬件资源 |
| `PostResourceParentPeripheralEnabled` | resource 或子字段启用 | 所属外设 enable 必须为 true | Error | YAML 转 Kconfig：resource depends on peripheral enable |

## 6.12 bus_binding 校验

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostBusBindingPeripheralExists` | 设备存在 `bus_binding.peripheral_ref` | resolved 后必须能定位到被引用 MCU 外设实例及其 enable 符号 | Fatal Error | YAML 描述规范：`$ref` 与 bus_binding |
| `PostDeviceEnableSelectsPeripheral` | 板级设备 enable 为 true | 对应外设 enable 必须为 true | Error | YAML 转 Kconfig：bus_binding select |
| `PostBusPeripheralNotAbsent` | 设备 enable 为 true | 被绑定外设的 `presence` 不得为 `absent`，且其父级依赖必须满足 | Error | presence / bus_binding |
| `PostBusOverrideActiveValue` | 设备 enable 为 true 且存在 override | 构建设备实际使用的外设配置时，应使用 override 符号值覆盖引用外设字段值 | Error | YAML 描述规范：`$override` |
| `PostBusBindingDisabledDeviceIgnored` | 设备 enable 为 false | 设备字段和 override 字段若存在但不影响有效配置，报告冗余配置 | Warning | presence optional / board device enable |

## 6.13 继承与覆写一致性校验

事后校验不重新执行 `$extends`、`$ref`、`$override` 的前置合法性检查，但必须确认最终结果没有与展开语义矛盾。

| 校验名称 | 触发条件 | 校验逻辑 | 级别 | 参考规范 |
| --- | --- | --- | --- | --- |
| `PostResolvedTriadComplete` | 遍历 resolved 字段 | `presence != absent` 的字段必须仍包含 `presence/configurable/default` | Fatal Error | YAML 描述规范：三元核心 |
| `PostResolvedOptionsFinal` | 字段存在 `options` | `.config` 只针对最终 resolved `options` 校验，不再使用父类 options | Error | YAML 描述规范：options 继承与覆盖 |
| `PostResolvedOverrideApplied` | map 中标记字段来自 override | resolved 字段值必须与 override 后结果一致；`.config` 不得回退到被引用外设原始默认值 | Error | YAML 描述规范：`$override` |
| `PostNoExpansionMarkerInEffectivePath` | 遍历所有被校验路径 | 被校验节点路径中不得残留继承、引用、覆写控制键 | Fatal Error | 前置校验与生成前最终校验 |

# 7. 有效值计算

校验器不应只读取 `.config` 中显式出现的值，还必须按 Kconfig/YAML 语义计算有效值。

```python
def effective_value(field):
    if field.presence == "absent":
        return ABSENT

    if not dependencies_satisfied(field):
        return INACTIVE

    if field.configurable is False:
        return field.default

    if field.type == "enum" and field.emission == "choice":
        return selected_enum_option_or_default(field)

    if field.type == "pin":
        return {
            "port": config_or_default(field.port_symbol, field.default.port),
            "number": config_or_default(field.pin_symbol, field.default.number),
            "af": config_or_default(field.af_symbol, field.default.af or ""),
        }

    return config_or_default(field.symbol, field.default)
```

`config_or_default` 规则：

```python
if symbol in .config:
    return .config[symbol]
else:
    return yaml_default_converted_to_kconfig_storage(field)
```

# 8. Kconfig 已承担与事后校验重点

## 8.1 Kconfig 通常已承担的检查

| 类型 | Kconfig 能力 | 事后校验处理 |
| --- | --- | --- |
| bool/int/hex/string 基础类型 | Kconfig 可约束 | 仍复核，防止手工改 `.config` |
| int/hex range | Kconfig 可约束 | 仍复核，尤其针对手工修改 |
| enum choice 单选 | Kconfig choice 可保证 | 仍复核，防止手工同时选多个 |
| depends on 可见性 | Kconfig 可控制菜单可见性 | 仍复核，防止手工设置隐藏符号 |

## 8.2 事后校验重点

| 约束 | 原因 |
| --- | --- |
| `configurable: false` 不可被 `.config` 篡改 | fixed comment 不一定进入 `.config`，手工添加符号需拦截 |
| `presence: absent` 不得出现任何派生符号 | Kconfig 生成器 bug 或手工注入可能绕过 |
| condition 当前值求值 | Kconfig 可能只表达部分条件，且 `.config` 可被手工修改 |
| `depends_on`、父级 enable、resource enable 联动 | 手工修改 `.config` 可能违反依赖 |
| bus_binding 设备启用必须启用外设 | `select` 不自动满足被选符号 dependencies |
| `$override` 独立命名空间 | 防止板级覆写污染全局外设配置 |
| pin 多符号一致性 | Kconfig 只能看到分散符号，需还原为复合 pin 校验 |
| enum choice exactly one | 手工 `.config` 可能破坏 choice |
| unknown symbol | 捕获 YAML 未定义或生成器外的符号 |

# 9. 输出报告格式

校验器应输出结构化报告，建议同时支持人类可读 Markdown 和机器可读 JSON。

## 9.1 Markdown 报告字段

每条诊断包含：

| 字段 | 说明 |
| --- | --- |
| `level` | Fatal Error / Error / Warning |
| `rule` | 校验规则名 |
| `symbol` | 相关 Kconfig 符号 |
| `yaml_path` | 对应 resolved YAML 路径 |
| `actual` | `.config` 中实际值 |
| `expected` | YAML 推导期望值 |
| `message` | 诊断说明 |
| `reference` | 对应 YAML 规范条款 |

示例：

```markdown
## Error: PostFixedScalarNotOverridden

- symbol: `STM32F4_UART1_DMA_TX_STREAM`
- yaml_path: `/peripherals/uart1/resources/dma_tx/fields/stream`
- actual: `3`
- expected: fixed YAML default `7`
- message: field is `configurable: false`, but `.config` overrides it.
- reference: configurable=false; resources fixed hardware field
```

## 9.2 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 无 Fatal Error、Error、Warning |
| `1` | 存在 Fatal Error 或 Error |
| `2` | 仅存在 Warning |
| `3` | 校验器内部异常 |

# 10. 最小实现要求

第一阶段必须实现：

- `.config` 解析与符号规范化
- `hw_resolved.yaml` 遍历
- Kconfig 符号集合构建
- `presence: absent` 符号禁止出现
- `configurable: false` 固定值防篡改
- bool/int/hex/string/uint/float 基础值校验
- enum choice exactly one
- pin `_PORT/_PIN/_AF` 校验
- parent enable、resource enable、device enable 依赖校验
- bus_binding 设备启用时外设必须启用
- unknown symbol 报告

第二阶段应实现：

- condition 表达式完整求值
- explicit `depends_on` 表达式求值
- `$override` 独立命名空间与有效值合成
- 多设备共享同一外设时的 override 冲突诊断
- 完整 JSON 报告输出

# C 和 C++ 接入

先用与 `.config` 同次生成的符号映射和 YAML 运行 `config_validator.py`。下文以 `config_export` 为导出目录。让固件目标的头文件搜索路径包含该目录，再在源文件中引用 `hw_config.h`。CMake 可以通过下面的接入函数设置此路径，其他构建系统可以直接设置编译器的包含目录。 [导出步骤](../../README.zh-CN.md#生成与导出)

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

布尔值导出为 `0` 或 `1`，使用 `#if` 判断是否启用。数值和字符串导出为宏，复合值可能拆成多个符号或写成注释。C 和 C++ 均可包含该头文件。头文件提供编译期配置，固件代码、驱动和启动文件由项目提供。

# CMake 接入

MCU YAML 声明 `meta.cpu` 后，`hw_config.cmake` 会导出内核架构、硬件特性和三套工具链各自的编译及链接参数。参数以 CMake 列表导出，可根据 `CMAKE_C_COMPILER_ID` 选择。 [CPU 字段](yaml-format.md#内核与编译目标)

| CMake 编译器 ID | 编译选项 | 链接选项 |
| --- | --- | --- |
| `GNU`（Arm GCC） | `HW_CPU_GNU_COMPILE_OPTIONS` | `HW_CPU_GNU_LINK_OPTIONS`，传给 `arm-none-eabi-gcc` |
| `ARMClang`（Arm Compiler 6） | `HW_CPU_ARMCLANG_COMPILE_OPTIONS` | `HW_CPU_ARMCLANG_LINK_OPTIONS`，传给 `armlink` |
| `IAR`（EWARM） | `HW_CPU_IAR_COMPILE_OPTIONS` | `HW_CPU_IAR_LINK_OPTIONS`，传给 `ilinkarm` |

在 CMake 配置前，将 `hw_config.cmake` 和同批生成的 `hw_config.h` 放到构建目录的 `config_export` 下，也可通过 `-DKYTE_CONFIG_DIR=/path/to/config_export` 指定其他导出目录。以下示例使用项目提供的交叉编译工具链文件、固件源文件、启动文件和链接脚本。`project()` 的语言列表按项目需要选择。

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

`kyte_configure_firmware()` 会添加生成头文件的包含路径及各语言的 CPU 参数。`LINKER_SCRIPT` 对 Arm GCC 使用 `-T`，对 Arm Compiler 6 使用 `--scatter`，对 IAR 使用 `--config`。按选用的工具链提供板级 `.ld`、`.sct` 或 `.icf` 文件及对应启动源文件。相对路径从调用函数的源码目录解析，Makefile 和 Ninja 构建会在脚本变更时重新链接。

项目可通过 `C_OPTIONS`、`CXX_OPTIONS`、`ASM_OPTIONS` 和 `LINK_OPTIONS` 给这个目标追加选项。GNU 和 Arm Clang 汇编器会使用对应的 CPU 参数。对于 IAR `iasmarm` 等独立汇编器，可通过 `ASM_OPTIONS` 或工具链文件中的 `CMAKE_ASM_FLAGS` 提供适用的选项。库目标可用 `target_include_directories()` 添加同一头文件目录，并用 `target_compile_options()` 应用对应的参数列表。

配置时会打印 C、C++、汇编编译器的路径、ID、版本、全局参数以及函数应用到各语言的选项，同时显示链接驱动、目标链接选项和链接脚本路径。缺少 CPU 配置、脚本未提供或路径无效、独立汇编器缺少已知选项时会警告。用 `cmake --build build --verbose` 查看包含构建类型和传递依赖参数的最终命令。

所有参与链接的对象和库须使用兼容的浮点调用约定。IAR 的 `soft` 和 `softfp` 使用 `--aapcs=std`，`hard` 使用 `--aapcs=vfp`。Cortex-M55 配置为仅整数 MVE 且使用 `softfp` 或 `hard` 时，IAR 参数列表为空，`HW_CPU_IAR_UNSUPPORTED_REASON` 会给出原因。 [Arm Compiler 6 参考手册](https://support.arm.com/documentation/101754/0624) · [IAR EWARM 开发指南](https://updates.iar.com/FileStore/STANDARD/001/003/793/arm/doc/EWARM_DevelopmentGuide.ENU.pdf)

使用具体芯片的启动文件，并用各工具链的链接配置文件指定内存布局。固件可以通过 `HW_CPU_MPU`、`HW_CPU_ICACHE`、`HW_CPU_DCACHE` 选择相应的初始化代码。