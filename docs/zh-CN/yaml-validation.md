# YAML 前置校验规范

[English guide](../yaml-validation.md) · **简体中文**

# 1. 校验阶段定义

| 阶段 | 名称 | 输入 | 目的 |
| --- | --- | --- | --- |
| Raw | 展开前静态校验 | 原始 YAML 加载结果，含 `$extends` / `$ref` / `$override` | 校验文件结构、字段形态、路径语法、局部类型和值域 |
| Link | 展开前引用校验 | 多文件 FileCache 与引用图 | 校验 `$extends` / `$ref` 目标存在性、深度、环路 |
| Resolved | 展开后静态校验 | `$extends`、`$ref`、`$override` 已应用后的中间树 | 校验继承结果、三元核心完整性、presence 升降级、condition 作用域、最终 Kconfig 可生成性 |

> 前置校验器可以独立实现，但 Resolved 阶段必须基于与解析器 Phase 1~3 等价的展开结果执行。
> 

---

# 2. 文件级校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| F001 | Raw | YAML 文件 | 文件必须可由 `yaml.safe_load()` 解析为映射对象 | Error | `YAML root of {file} must be a mapping object.` |
| F002 | Raw | `$type` | 顶层必须存在 `$type` | Error | `Missing required top-level key '$type' in {file}.` |
| F003 | Raw | `$type` | `$type` 只能为 `peripheral_types`、`board_device_types`、`mcu_peripherals`、`cpu_preset`、`board`、`standalone` | Error | `UnknownFileTypeError: invalid $type '{value}' in {file}.` |
| F004 | Raw | `meta` | 若存在，必须为映射对象 | Error | `Top-level meta in {file} must be a mapping.` |
| F005 | Raw | `$type: peripheral_types` | 必须包含 `templates`，且 `templates` 必须为映射对象 | Error | `File {file} with $type=peripheral_types must contain mapping key 'templates'.` |
| F006 | Raw | `$type: board_device_types` | 必须包含 `templates`，且 `templates` 必须为映射对象 | Error | `File {file} with $type=board_device_types must contain mapping key 'templates'.` |
| F007 | Raw | `$type: mcu_peripherals` | 必须包含 `peripherals`，且 `peripherals` 必须为映射对象 | Error | `File {file} with $type=mcu_peripherals must contain mapping key 'peripherals'.` |
| F008 | Raw | `$type: board` | 必须包含 `devices`，且 `devices` 必须为映射对象 | Error | `File {file} with $type=board must contain mapping key 'devices'.` |
| F009 | Raw | `$type: standalone` | 必须包含明确的 `templates`、`peripherals`、`devices` 区段，且均为映射对象 | Error | `Standalone file {file} must contain mapping sections: templates, peripherals, devices.` |
| F010 | Raw | 顶层键 | 顶层允许 `$type`、`meta`、`templates`、`peripherals`、`devices` 以及 `_` 前缀锚点辅助键；其他键报警 | Warning | `Unknown top-level key '{key}' in {file}; only schema sections or '_' anchor helpers are expected.` |
| F011 | Raw | YAML 锚点 | YAML 原生锚点只能在同一文件内使用；跨文件复用必须使用 `$ref` | Error | `YAML anchor '{anchor}' in {file} cannot be resolved across files; use $ref instead.` |
| F012 | Raw | `_` 前缀辅助键 | 用于锚点复用的顶层辅助键应以 `_` 开头 | Warning | `Top-level reusable fragment '{key}' in {file} should use '_' prefix.` |
| F013 | Raw / Resolved | `meta.cpu` | CPU 预设必须定义 `meta.cpu`，芯片配置在展开继承后须符合内核能力。多个 MCU 入口的 CPU 配置必须一致。 | Error | 按 YAML 路径报告无效值或配置冲突。 |

---

# 3. 顶层模板 / 外设 / 设备节点校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| N001 | Raw | `templates.*` | 每个模板节点必须为映射对象 | Error | `Template '{name}' at {path} must be a mapping.` |
| N002 | Raw | `peripherals.*` | 每个 MCU 外设实例节点必须为映射对象 | Error | `Peripheral instance '{name}' at {path} must be a mapping.` |
| N003 | Raw | `devices.*` | 每个板上设备实例节点必须为映射对象 | Error | `Device instance '{name}' at {path} must be a mapping.` |
| N004 | Raw | 模板名 | 模板名应符合 `base_<kind>` | Warning | `Template name '{name}' at {path} should follow 'base_<kind>'.` |
| N005 | Raw | MCU 外设实例名 | 外设实例名应符合 `<kind><index>` 小写形式，如 `uart1` | Warning | `Peripheral instance name '{name}' at {path} should follow '<kind><index>' lowercase style.` |
| N006 | Raw | 板上设备实例名 | 设备实例名应为小写下划线形式，如 `gps_module` | Warning | `Device instance name '{name}' at {path} should use lowercase snake_case.` |
| N007 | Raw | 节点 `meta` | 若存在，必须为映射对象 | Error | `meta at {path} must be a mapping.` |
| N008 | Resolved | 节点 `meta.kind` | 生成 Kconfig 分组所需节点应具备 `meta.kind` | Error | `Resolved node {path} must define meta.kind for Kconfig grouping.` |
| N009 | Raw | 节点三元核心 | 无 `$extends` 的模板 / 实例节点，若 `presence != absent`，必须显式包含 `presence`、`configurable`、`default` | Error | `Node {path} must define presence, configurable and default unless inherited by $extends or marked absent.` |
| N010 | Resolved | 节点三元核心 | 展开后的模板 / 实例节点，若 `presence != absent`，必须包含 `presence`、`configurable`、`default` | Error | `Resolved node {path} is missing required triad key '{key}'.` |
| N011 | Raw | `fields` | 若存在，必须为映射对象 | Error | `fields at {path} must be a mapping.` |
| N012 | Raw | `resources` | 若存在，必须为映射对象 | Error | `resources at {path} must be a mapping.` |
| N013 | Raw | `bus_binding` | 若存在，必须为映射对象 | Error | `bus_binding at {path} must be a mapping.` |

---

# 4. `$extends` 继承校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| E001 | Raw | `$extends` | 值必须为字符串 | Error | `$extends at {path} must be a string.` |
| E002 | Raw | `$extends` | 格式必须为 `<relative_path>#/<yaml_path>` | Error | `$extends at {path} must match '<relative_path>#/<yaml_path>', got '{value}'.` |
| E003 | Raw | `$extends` 路径 | 文件路径必须为相对路径 | Error | `$extends at {path} must use a relative file path.` |
| E004 | Link | `$extends` 目标文件 | 目标文件必须存在且可解析 | Error | `$extends target file '{target_file}' referenced at {path} was not found or cannot be loaded.` |
| E005 | Link | `$extends` YAML 路径 | `#/` 后路径必须能在目标文件中定位到节点 | Error | `$extends target path '{yaml_path}' referenced at {path} was not found in {target_file}.` |
| E006 | Link | `$extends` 深度 | 继承链深度不得超过 16 | Error | `InheritanceDepthError: $extends depth exceeds 16 at {path}.` |
| E007 | Raw | `$replace` | 若存在，值只能为 `true` | Error | `$replace at {path} must be true when present.` |
| E008 | Raw | `$replace: true` 字段 | 必须重新提供 `presence`、`configurable`、`default` | Error | `$replace field {path} must explicitly define presence, configurable and default.` |
| E009 | Raw | `$merge` | 若存在，值只能为 `true` | Error | `$merge at {path} must be true when present.` |
| E010 | Resolved | 展开后节点 | `$extends`、`$replace`、`$merge` 不得残留到 Resolved 树 | Error | `Expansion marker '{key}' remains at {path} after inheritance resolution.` |

---

# 5. `$ref` 引用校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| R001 | Raw | `$ref` | 值必须为字符串 | Error | `$ref at {path} must be a string.` |
| R002 | Raw | `$ref` | 格式必须为 `<relative_path>#/<yaml_path>` 或文件内引用 `#/<yaml_path>` | Error | `$ref at {path} must match '<relative_path>#/<yaml_path>' or '#/<yaml_path>', got '{value}'.` |
| R003 | Raw | `$ref` 路径 | 跨文件路径必须为相对路径 | Error | `$ref at {path} must use a relative file path.` |
| R004 | Link | `$ref` 目标文件 | 目标文件必须存在且可解析 | Error | `$ref target file '{target_file}' referenced at {path} was not found or cannot be loaded.` |
| R005 | Link | `$ref` YAML 路径 | `#/` 后路径必须能定位到目标节点 | Error | `$ref target path '{yaml_path}' referenced at {path} was not found in {target_file}.` |
| R006 | Link | `$ref` 图 | `$ref` 不允许存在环路 | Error | `CircularReferenceError: circular $ref detected: {cycle}.` |
| R007 | Link | `$ref` 深度 | `$ref` 展开深度不得超过 16 | Error | `RefDepthError: $ref expansion depth exceeds 16 at {path}.` |
| R008 | Resolved | `$ref` 目标 | `$ref` 目标节点进入引用展开前不得残留 `$extends` | Error | `$ref target {target} referenced at {path} must be resolved before ref expansion.` |
| R009 | Resolved | 展开后节点 | `$ref` 不得残留到 Resolved 树 | Error | `$ref remains at {path} after reference expansion.` |

---

# 6. `$override` 覆写校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| O001 | Raw | `$override` | `$override` 必须为映射对象 | Error | `$override at {path} must be a mapping.` |
| O002 | Raw | `$override` 所在节点 | 原始 YAML 中 `$override` 应与 `$ref` 配合使用 | Error | `$override at {path} must be used with $ref.` |
| O003 | Raw | `$strict` | 若存在，只允许 `$strict: false` | Error | `$strict at {path} must be false when present.` |
| O004 | Raw | `$override.*` | 每个覆写字段必须为映射对象 | Error | `$override field '{field}' at {path} must be a mapping.` |
| O005 | Resolved | `$override.*` | 覆写字段必须已存在于展开后的引用目标中，不允许新增字段 | Error | `OverrideFieldNotFoundError: $override field '{field}' at {path} does not exist in referenced node.` |
| O006 | Resolved | 严格模式 `$override` | 默认严格模式下，允许 `options` 收窄，但禁止 `options_add` | Error | `OverrideOptionsAddForbiddenError: options_add is forbidden in strict $override at {path}.` |
| O007 | Resolved | 严格模式 `$override` | 默认严格模式下禁止 `options_replace` | Error | `OverrideOptionsReplaceForbiddenError: options_replace is forbidden in strict $override at {path}.` |
| O008 | Resolved | 严格模式 `$override` | 默认严格模式下禁止 `options_free` | Error | `OverrideOptionsFreeForbiddenError: options_free is forbidden in strict $override at {path}.` |
| O009 | Resolved | 严格模式 `$override.options` | `options` 必须是被覆写字段原 `options` 的子集 | Error | `OptionsNotSubsetError: $override options at {path} contain values not present in referenced field: {values}.` |
| O010 | Resolved | 展开后节点 | `$override`、`$strict` 不得残留到 Resolved 树 | Error | `Override marker '{key}' remains at {path} after override application.` |

---

# 7. 字段与资源级校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| FLD001 | Raw | `fields.*` | 每个字段必须为映射对象 | Error | `Field '{field}' at {path} must be a mapping.` |
| FLD002 | Raw | `resources.*` | 每个资源块按字段规则处理，必须为映射对象 | Error | `Resource '{resource}' at {path} must be a mapping.` |
| FLD003 | Raw | 字段名 | 字段名应为小写下划线形式 | Warning | `Field name '{field}' at {path} should use lowercase snake_case.` |
| FLD004 | Raw | 字段控制键 | 字段对象允许规范中定义的键：三元核心、`type`、`options`、`range`、`condition`、Kconfig 控制键、元信息键、继承/覆写标记、嵌套 `fields` | Error | `Unknown field key '{key}' at {path}.` |
| FLD005 | Raw | `presence` | 若存在，只能为 `always`、`optional`、`conditional`、`absent` | Error | `InvalidPresenceValueError: invalid presence '{value}' at {path}.` |
| FLD006 | Raw | `configurable` | 若存在，必须为布尔值 | Error | `configurable at {path} must be true or false.` |
| FLD007 | Raw | `type` | 若存在，只能为 `bool`、`int`、`hex`、`string`、`enum`、`uint8`、`uint16`、`uint32`、`float`、`pin`、`ref` | Error | `Invalid type '{value}' at {path}.` |
| FLD008 | Raw | 非继承字段 | 无 `$extends` / 非局部覆写上下文中，`presence != absent` 的字段必须包含 `presence`、`configurable`、`default` | Error | `{error_code}: field {path} is missing required key '{key}'.` |
| FLD009 | Raw | `presence: absent` | `presence=absent` 字段可以省略 `configurable`、`default`、`type` 等其余键 | Warning | `Field {path} is absent; extra keys other than exemption markers will be ignored by generation.` |
| FLD010 | Resolved | 展开后字段 | 每个 `presence != absent` 字段必须包含 `presence`、`configurable`、`default` | Error | `{error_code}: resolved field {path} is missing required key '{key}'.` |
| FLD011 | Raw | `kconfig_symbol` | 若存在，必须为字符串，且应为全大写下划线形式 | Error | `kconfig_symbol at {path} must be an uppercase Kconfig symbol string.` |
| FLD012 | Raw | `kconfig_prompt` | 若存在，必须为字符串 | Error | `kconfig_prompt at {path} must be a string.` |
| FLD013 | Raw | `kconfig_help` | 若存在，必须为字符串 | Error | `kconfig_help at {path} must be a string.` |
| FLD014 | Raw | `depends_on` | 若存在，必须为字符串列表 | Error | `depends_on at {path} must be a list of Kconfig expression strings.` |
| FLD015 | Raw | `description` / `unit` | 若存在，必须为字符串 | Error | `{key} at {path} must be a string.` |
| FLD016 | Resolved | Kconfig 符号集合 | 显式或自动生成的 Kconfig 符号不得重复 | Error | `Duplicate Kconfig symbol '{symbol}' generated by {path} and {other_path}.` |

---

# 8. type、default、range、options 校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| T001 | Raw / Resolved | `type: bool` | `default` 应为布尔值 | Error | `Default at {path} must be boolean for type bool.` |
| T002 | Raw / Resolved | `type: int` | 必须提供 `range: [min, max]` | Error | `Field {path} with type int must define range [min, max].` |
| T003 | Raw / Resolved | `type: hex` | 必须提供 `range: [min, max]` | Error | `Field {path} with type hex must define range [min, max].` |
| T004 | Raw / Resolved | `type: uint8` | `default` 必须在 `0..255` 内 | Error | `Default {value} at {path} is out of uint8 range 0..255.` |
| T005 | Raw / Resolved | `type: uint16` | `default` 必须在 `0..65535` 内 | Error | `Default {value} at {path} is out of uint16 range 0..65535.` |
| T006 | Raw / Resolved | `type: uint32` | `default` 必须在 `0..4294967295` 内 | Error | `Default {value} at {path} is out of uint32 range 0..4294967295.` |
| T007 | Raw / Resolved | `type: float` | `default` 必须为数值 | Error | `Default at {path} must be numeric for type float.` |
| T008 | Raw / Resolved | `type: string` | `default` 必须为字符串 | Error | `Default at {path} must be string for type string.` |
| T009 | Raw / Resolved | `type: enum` | 必须存在有效 `options`，除非当前字段显式 `options_free: true` 并退化为非 enum 输入 | Error | `MissingOptionsForEnumError: field {path} has type enum but no options.` |
| T010 | Raw / Resolved | `range` | 必须为二元列表 `[min, max]`，且 `min <= max` | Error | `range at {path} must be [min, max] with min <= max.` |
| T011 | Raw / Resolved | `default` + `range` | 数值型 `default` 必须落在 `range` 内 | Error | `Default {value} at {path} is outside range {range}.` |
| T012 | Raw / Resolved | `options` | 若存在，必须为列表 | Error | `options at {path} must be a list.` |
| T013 | Raw / Resolved | `options` | `options` 内元素类型应与字段 `type` / `default` 类型兼容 | Error | `Option value '{value}' at {path} is incompatible with field type/default.` |
| T014 | Raw / Resolved | `default` + `options` | 若存在 `options`，`default` 必须属于 `options` | Error | `Default {value} at {path} must be one of options {options}.` |
| T015 | Raw | `options` / `options_add` / `options_replace` / `options_free` | 四种 options 语义不得在同一字段中混用 | Error | `Field {path} must use only one options operation among options, options_add, options_replace, options_free.` |
| T016 | Raw | `options_add` | 必须为列表，且列表内部不得重复 | Error | `OptionsDuplicateError: options_add at {path} contains duplicate values: {values}.` |
| T017 | Raw | `options_replace` | 必须为列表 | Error | `options_replace at {path} must be a list.` |
| T018 | Raw / Resolved | `options_free: true` | 必须同时提供 `range`，或将 `type` 改为非 `enum` 类型 | Error | `OptionsFreeWithoutRangeError: options_free at {path} requires range or non-enum type.` |
| T019 | Resolved | 继承收窄 `options` | 子类 `options` 必须是父类 `options` 子集 | Error | `OptionsNotSubsetError: options at {path} contain values outside parent options: {values}.` |
| T020 | Resolved | `options_add` 合并结果 | 追加后不得与父类或已有选项重复 | Error | `OptionsDuplicateError: options_add at {path} introduces duplicate values: {values}.` |
| T021 | Resolved | 收窄后 `options` | 收窄后列表为空时报警 | Warning | `WarnOptionsNarrowEmpty: narrowed options at {path} are empty.` |

---

# 9. pin 复合类型校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| P001 | Raw / Resolved | `type: pin` | `default` 可为 `null` 或映射对象 | Error | `Default at {path} must be null or a pin mapping for type pin.` |
| P002 | Raw / Resolved | pin `default` | 非空 pin 默认值必须包含 `port`、`number`、`af`、`direction`、`mode`、`pull`、`speed` | Error | `Pin default at {path} is missing required key '{key}'.` |
| P003 | Raw / Resolved | pin `number` | 必须为整数 | Error | `Pin number at {path} must be an integer.` |
| P004 | Raw / Resolved | pin `af` | 可为字符串或 `null` | Error | `Pin af at {path} must be string or null.` |
| P005 | Raw / Resolved | pin `mode` | 只能为 `gpio`、`alternate`、`analog`、`input` | Error | `Pin mode at {path} must be one of gpio, alternate, analog, input.` |
| P006 | Raw / Resolved | pin `pull` | 只能为 `none`、`up`、`down` | Error | `Pin pull at {path} must be one of none, up, down.` |
| P007 | Raw / Resolved | pin `speed` | 只能为 `low`、`medium`、`high`、`very_high` 或 `null` | Error | `Pin speed at {path} must be one of low, medium, high, very_high, or null.` |

---

# 10. presence 与三元核心校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| PR001 | Raw / Resolved | `presence` | 值必须合法：`always`、`optional`、`conditional`、`absent` | Error | `InvalidPresenceValueError: invalid presence '{value}' at {path}.` |
| PR002 | Resolved | `presence != absent` | 必须包含 `presence` | Error | `MissingPresenceError: field {path} is missing presence.` |
| PR003 | Resolved | `presence != absent` | 必须包含 `configurable` | Error | `MissingConfigurableError: field {path} is missing configurable.` |
| PR004 | Resolved | `presence != absent` | 必须包含 `default` | Error | `MissingDefaultError: field {path} is missing default.` |
| PR005 | Resolved | 父 `always` → 子 `absent` | 禁止，除非子字段含 `$force_absent: true` | Error | `PresenceForceAbsentRequired: field {path} changes presence always to absent without $force_absent: true.` |
| PR006 | Resolved | 父 `always` → 子 `optional` | 允许但报警 | Warning | `WarnPresenceDowngrade: field {path} downgrades presence always to optional.` |
| PR007 | Resolved | 父 `always` → 子 `conditional` | 允许但报警 | Warning | `WarnPresenceDowngrade: field {path} downgrades presence always to conditional.` |
| PR008 | Resolved | 父 `absent` → 子非 `absent` | 禁止，除非子字段含 `$resurrect: true` | Error | `PresenceResurrectRequired: field {path} resurrects absent parent without $resurrect: true.` |
| PR009 | Raw / Resolved | `$force_absent` | 若存在，值只能为 `true` | Error | `$force_absent at {path} must be true when present.` |
| PR010 | Raw / Resolved | `$resurrect` | 若存在，值只能为 `true` | Error | `$resurrect at {path} must be true when present.` |
| PR011 | Resolved | 豁免标记 | `$force_absent`、`$resurrect` 使用后不得残留到 Kconfig 生成输入 | Error | `Presence exemption marker '{key}' remains at {path} after validation.` |
| PR012 | Raw / Resolved | 无效豁免标记 | 豁免标记不对应实际危险升降级时报警 | Warning | `Presence exemption marker '{key}' at {path} is not required by the actual presence transition.` |

---

# 11. condition 表达式校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| C001 | Raw / Resolved | `presence: conditional` | 必须包含 `condition` | Error | `MissingConditionError: conditional field {path} must define condition.` |
| C002 | Raw / Resolved | `condition` | 必须为字符串 | Error | `condition at {path} must be a string.` |
| C003 | Raw | `condition` 词法 | 只允许字段引用 `<field_name>.default`、全局引用 `@<KCONFIG_SYMBOL>`、比较运算符、逻辑运算符、括号、数字/字符串/布尔字面量 | Error | `Invalid condition token '{token}' at {path}.` |
| C004 | Raw | `condition` 括号 | 括号必须平衡 | Error | `Unbalanced parentheses in condition at {path}.` |
| C005 | Raw | `condition` 运算符 | 比较运算符只能为 `==`、`!=`、`>`、`>=`、`<`、`<=`；逻辑运算符只能为 `&&`、`||`、`!` | Error | `Invalid operator '{operator}' in condition at {path}.` |
| C006 | Raw | 全局引用 | `@<KCONFIG_SYMBOL>` 中符号应符合 Kconfig 全大写下划线形式 | Error | `Invalid global Kconfig symbol reference '{symbol}' in condition at {path}.` |
| C007 | Resolved | 字段引用 | `<field_name>.default` 必须能按作用域顺序解析到字段：同一 `fields` 块、同一 `resources.xxx`、同一实例顶层 `fields` | Error | `ConditionFieldNotFoundError: condition at {path} references unknown field '{field}'.` |
| C008 | Resolved | 字段引用目标 | 被引用字段必须具备可确定的 `default`，除非条件包含运行时 `@` 全局符号并保留为 Kconfig 表达式 | Error | `Condition reference '{field}.default' at {path} has no resolvable default.` |
| C009 | Raw / Resolved | 非 conditional 字段上的 `condition` | `presence` 非 `conditional` 时出现 `condition` 报警 | Warning | `condition at {path} is defined but presence is not conditional.` |

---

# 12. bus_binding 校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| B001 | Raw | `bus_binding` | 必须为映射对象 | Error | `bus_binding at {path} must be a mapping.` |
| B002 | Raw | `bus_binding.peripheral_ref` | 在模板中可为 `null`；在具体板级设备引用中应为含 `$ref` 的映射对象 | Error | `bus_binding.peripheral_ref at {path} must be null in template or a mapping with $ref in device instance.` |
| B003 | Raw | `bus_binding.peripheral_ref.$ref` | 若 `peripheral_ref` 非空，必须包含 `$ref` | Error | `bus_binding.peripheral_ref at {path} must contain $ref.` |
| B004 | Raw / Resolved | `bus_binding.peripheral_ref.$override` | 若存在，按 `$override` 规则校验 | Error | `Invalid $override under bus_binding.peripheral_ref at {path}: {reason}.` |
| B005 | Resolved | `bus_binding.peripheral_ref` | 引用目标必须可解析为 MCU 外设实例，以便提取外设使能符号 | Error | `bus_binding.peripheral_ref at {path} must resolve to a peripheral instance.` |

---

# 13. Kconfig 生成前最终校验

| ID | 阶段 | 校验对象 | 校验规则 | 级别 | 错误消息模板 |
| --- | --- | --- | --- | --- | --- |
| K001 | Resolved | 展开标记 | `$extends`、`$ref`、`$override`、`$strict`、`$replace`、`$merge` 不得进入 Kconfig 生成阶段 | Error | `Unresolved control key '{key}' remains at {path} before Kconfig generation.` |
| K002 | Resolved | `kconfig_symbol` | 显式符号优先；所有符号必须可映射为 Kconfig 合法标识 | Error | `Invalid Kconfig symbol '{symbol}' generated for {path}.` |
| K003 | Resolved | 外设符号生成 | MCU 外设实例名必须能拆分为 `<PERIPHERAL_KIND><INDEX>` | Error | `Peripheral instance name '{name}' at {path} cannot be used to generate Kconfig symbol.` |
| K004 | Resolved | 设备符号生成 | 板上设备实例名必须能转换为 `BOARD_<DEVICE_NAME_UPPER>_...` | Error | `Device instance name '{name}' at {path} cannot be used to generate board Kconfig symbol.` |
| K005 | Resolved | `type: enum` | `configurable: true` 时必须能为每个 option 生成 choice config 项 | Error | `Enum option '{option}' at {path} cannot be converted to a Kconfig choice symbol.` |
| K006 | Resolved | `type: pin` | 必须能生成 `_PORT`、`_PIN`、`_AF` 三个符号，且不与已有符号冲突 | Error | `Pin field {path} generates duplicate or invalid pin Kconfig symbols.` |

---

# 14. 错误级别约定

| 级别 | 含义 | 处理要求 |
| --- | --- | --- |
| Error | 输入违反规范，无法保证解析或 Kconfig 生成正确 | 终止后续正式解析与 Kconfig 生成 |
| Warning | 输入符合基本语义但存在降级、命名偏差或潜在歧义 | 允许继续，但应在校验报告中输出 |

# 15. 展开前 / 展开后校验边界

| 校验类别 | 展开前可执行 | 必须展开后执行 |
| --- | --- | --- |
| YAML 可解析性、根对象、`$type`、顶层区段 | 是 | 否 |
| 命名约定、字段对象形态、控制键类型 | 是 | 可复查 |
| `$extends` / `$ref` 路径字符串格式 | 是 | 否 |
| `$extends` / `$ref` 目标文件和目标路径存在性 | 是，需 FileCache | 否 |
| `$ref` 环路、`$ref` 深度 | 是，需引用图 | 否 |
| `$extends` 深度 | 是，需继承链 | 否 |
| `$replace` 必填三元核心 | 是 | 可复查 |
| options 操作互斥、列表类型 | 是 | 可复查 |
| options 子集、追加重复、替换结果 | 否 | 是 |
| `$override` 字段是否存在于引用目标 | 否 | 是 |
| `$override` 严格模式 options 规则 | 部分可做 | 是 |
| presence 升降级 | 否 | 是 |
| 三元核心最终完整性 | 否 | 是 |
| condition 词法 | 是 | 可复查 |
| condition 字段引用作用域解析 | 否 | 是 |
| Kconfig 符号生成与重复检测 | 否 | 是 |