#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
.config 事后校验与导出工具。

本工具对应 docs/config-validation.md 中的规则：
1. 读取 menuconfig 生成的 .config。
2. 读取 hw_kconfig_map.json，并结合 resolved YAML 字典树恢复每个符号的语义。
3. 校验 .config 是否违反 YAML 硬件描述约束。
4. 校验通过后生成：
   - C 头文件：hw_config.h
   - JSON：hw_config.json
   - CMake 辅助文件：hw_config.cmake

实现说明：
- 如果用户提供 --resolved，则直接读取 Phase 0~5 之后的 hw_resolved.yaml。
- 如果没有 --resolved，可以提供 --yaml-entry boards.yaml，脚本会复用
  yaml_validator.py 动态生成 resolved 树。
- 如果只有 --map，没有 resolved，也能做一部分轻量校验，但类型/options/range
  等深层校验会明显受限；因此推荐始终提供 resolved 或 yaml-entry。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcu_cpu import CpuConfigError, parse_cpu

if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover
    print("缺少依赖 PyYAML，请先执行：python -m pip install PyYAML", file=sys.stderr)
    raise

try:
    from yaml_validator import (
        HardwareYamlLoader,
        HardwareYamlValidator,
        expand_entry_files,
        merge_resolved_roots,
    )
except ModuleNotFoundError:  # pragma: no cover
    HardwareYamlLoader = yaml.SafeLoader  # type: ignore[assignment]
    HardwareYamlValidator = None  # type: ignore[assignment]
    expand_entry_files = None  # type: ignore[assignment]
    merge_resolved_roots = None  # type: ignore[assignment]


CONTROL_KEYS = {"$extends", "$ref", "$override", "$strict", "$replace", "$merge"}
# Kconfig 的 bool/tristate 在 .config 中通常写作 y/n。
# 这里刻意不把 "1"/"0" 当成 bool，因为 int/hex 符号大量使用数字；
# 如果把 CONFIG_FOO=1 解析成 True，会导致隐藏 int config、普通 int 字段
# 的类型校验出现误判。
BOOL_TRUE = {"y", "yes", "true"}
BOOL_FALSE = {"n", "no", "false"}


@dataclass
class ConfigValue:
    """保存 .config 中一个符号的解析结果。"""

    symbol: str
    value: Any
    raw: str
    line: int


@dataclass
class ExpectedSymbol:
    """一个 Kconfig 符号的期望语义。

    这个模型来自 hw_kconfig_map.json + resolved YAML 节点。
    """

    symbol: str
    yaml_path: str
    node: dict[str, Any] | None
    type: str | None
    default: Any
    file: str | None = None
    emission: str = "config"
    options: list[Any] | None = None
    range: tuple[int | float, int | float] | None = None
    configurable: bool | None = None
    presence: str | None = None
    owner_enable_symbol: str | None = None
    select_symbol: str | None = None


@dataclass
class Diagnostic:
    level: str
    rule: str
    message: str
    symbol: str | None = None
    yaml_path: str | None = None
    actual: Any = None
    expected: Any = None
    line: int | None = None


@dataclass
class Report:
    diagnostics: list[Diagnostic] = field(default_factory=list)

    def fatal(self, rule: str, message: str, **kwargs: Any) -> None:
        self.diagnostics.append(Diagnostic("Fatal Error", rule, message, **kwargs))

    def error(self, rule: str, message: str, **kwargs: Any) -> None:
        self.diagnostics.append(Diagnostic("Error", rule, message, **kwargs))

    def warning(self, rule: str, message: str, **kwargs: Any) -> None:
        self.diagnostics.append(Diagnostic("Warning", rule, message, **kwargs))

    @property
    def fatal_errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.level == "Fatal Error"]

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.level == "Error"]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.level == "Warning"]

    def ok(self) -> bool:
        return not self.fatal_errors and not self.errors


@dataclass
class ValidationResult:
    report: Report
    effective_values: dict[str, Any]
    written_files: list[Path] = field(default_factory=list)


def validate_config(
    config_path: Path,
    map_path: Path,
    *,
    resolved_path: Path | None = None,
    yaml_entries: list[Path] | None = None,
    output_dir: Path | None = None,
    warnings_as_errors: bool = False,
) -> ValidationResult:
    """核心 API：校验 .config，成功后导出辅助文件。"""

    report = Report()
    resolved = load_resolved_tree(report, resolved_path=resolved_path, yaml_entries=yaml_entries or [])
    symbol_map = load_symbol_map(report, map_path)
    config_values = parse_dot_config(report, config_path)

    if report.fatal_errors:
        return ValidationResult(report, {})

    expected = build_expected_symbols(report, resolved, symbol_map)
    effective = compute_effective_values(expected, config_values)

    cpu_variables: dict[str, str | bool] = {}
    try:
        cpu = parse_cpu(resolved.get("meta"))
        if cpu is not None:
            cpu_variables = cpu.cmake_variables()
    except CpuConfigError as exc:
        report.error("PostCpuConfigValid", str(exc), yaml_path=exc.yaml_path)

    for symbol in sorted(expected.keys() & cpu_variables.keys()):
        report.error(
            "PostCpuExportNameReserved",
            f"HW_{symbol} is reserved for CPU metadata in hw_config.cmake.",
            symbol=symbol,
            yaml_path=expected[symbol].yaml_path,
        )

    check_unknown_symbols(report, config_values, expected)
    check_symbols_and_values(report, expected, config_values, effective)
    check_enum_choices(report, expected, config_values)
    check_pin_values(report, expected, config_values, effective)
    check_conditions(report, expected, config_values, effective)
    check_parent_enable_and_bus_select(report, expected, config_values, effective)

    if warnings_as_errors and report.warnings:
        for warning in list(report.warnings):
            report.error(
                "WarningPromotedToError",
                warning.message,
                symbol=warning.symbol,
                yaml_path=warning.yaml_path,
                actual=warning.actual,
                expected=warning.expected,
                line=warning.line,
            )

    written: list[Path] = []
    if report.ok() and output_dir is not None:
        written = write_exports(output_dir, effective, expected, cpu_variables=cpu_variables)

    return ValidationResult(report, effective, written)


# ---------------------------------------------------------------------------
# 输入加载
# ---------------------------------------------------------------------------


def load_resolved_tree(report: Report, *, resolved_path: Path | None, yaml_entries: list[Path]) -> dict[str, Any]:
    """加载 resolved YAML。

    推荐传 --resolved；如果没有，就用 yaml_validator 从原始 YAML 动态生成。
    """

    if resolved_path is not None:
        if not resolved_path.exists():
            report.fatal("PostInputResolvedYamlExists", "resolved YAML 文件不存在。", expected=str(resolved_path))
            return {}
        try:
            root = yaml.load(resolved_path.read_text(encoding="utf-8"), Loader=HardwareYamlLoader)
        except Exception as exc:
            report.fatal("PostInputResolvedYamlExists", f"resolved YAML 无法解析：{exc}")
            return {}
        if not isinstance(root, dict):
            report.fatal("PostInputResolvedYamlExists", "resolved YAML 根节点必须是 mapping。")
            return {}
        if contains_control_key(root):
            report.fatal("PostInputNoUnresolvedControlKey", "resolved YAML 中仍残留 $extends/$ref/$override 等控制键。")
        return root

    if yaml_entries:
        if HardwareYamlValidator is None:
            report.fatal("PostInputResolvedYamlExists", "无法导入 yaml_validator.py，不能从原始 YAML 生成 resolved。")
            return {}
        validator = HardwareYamlValidator(expand_entry_files([Path(p) for p in yaml_entries]))
        validation_report = validator.validate()
        if validation_report.errors:
            first = validation_report.errors[0]
            report.fatal("PostInputResolvedYamlExists", f"原始 YAML 前置校验失败，无法生成 resolved：{first.message}")
            return {}
        return merge_resolved_roots(validator.resolved_roots)

    report.fatal("PostInputResolvedYamlExists", "必须提供 --resolved 或 --yaml-entry。")
    return {}


def load_symbol_map(report: Report, map_path: Path) -> dict[str, dict[str, Any]]:
    if not map_path.exists():
        report.fatal("PostInputSymbolMapConsistent", "hw_kconfig_map.json 不存在。", expected=str(map_path))
        return {}
    try:
        obj = json.loads(map_path.read_text(encoding="utf-8"))
    except Exception as exc:
        report.fatal("PostInputSymbolMapConsistent", f"hw_kconfig_map.json 无法解析：{exc}")
        return {}
    if not isinstance(obj, dict):
        report.fatal("PostInputSymbolMapConsistent", "hw_kconfig_map.json 根节点必须是 object。")
        return {}
    return obj


def parse_dot_config(report: Report, config_path: Path) -> dict[str, ConfigValue]:
    """解析 .config。

    支持标准 Kconfig 输出：
      CONFIG_FOO=y
      # CONFIG_FOO is not set
    也支持不带 CONFIG_ 前缀的键值。
    """

    if not config_path.exists():
        report.fatal("PostInputDotConfigExists", ".config 文件不存在。", expected=str(config_path))
        return {}

    values: dict[str, ConfigValue] = {}
    not_set_re = re.compile(r"^#\s+CONFIG_([A-Za-z0-9_]+)\s+is not set\s*$")
    assign_re = re.compile(r"^(?:CONFIG_)?([A-Za-z0-9_]+)=(.*)$")

    for line_no, raw_line in enumerate(config_path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        match = not_set_re.match(line)
        if match:
            symbol = normalize_symbol(match.group(1))
            put_config_value(report, values, symbol, False, raw_line, line_no)
            continue
        if line.startswith("#"):
            continue
        match = assign_re.match(line)
        if not match:
            report.warning("PostInputDotConfigExists", "无法识别的 .config 行，已忽略。", actual=raw_line, line=line_no)
            continue
        symbol = normalize_symbol(match.group(1))
        value = parse_config_scalar(match.group(2).strip())
        put_config_value(report, values, symbol, value, raw_line, line_no)
    return values


def put_config_value(
    report: Report,
    values: dict[str, ConfigValue],
    symbol: str,
    value: Any,
    raw: str,
    line: int,
) -> None:
    old = values.get(symbol)
    if old is None:
        values[symbol] = ConfigValue(symbol, value, raw, line)
        return
    if old.value != value:
        report.error(
            "PostSymbolDuplicateInConfig",
            "同一个符号在 .config 中出现多次且值不一致。",
            symbol=symbol,
            actual=f"{old.value!r} at line {old.line}, {value!r} at line {line}",
            line=line,
        )
    else:
        report.warning(
            "PostSymbolDuplicateInConfig",
            "同一个符号在 .config 中重复出现，但值一致。",
            symbol=symbol,
            actual=value,
            line=line,
        )


# ---------------------------------------------------------------------------
# 期望符号模型
# ---------------------------------------------------------------------------


def build_expected_symbols(
    report: Report,
    resolved: dict[str, Any],
    symbol_map: dict[str, dict[str, Any]],
) -> dict[str, ExpectedSymbol]:
    expected: dict[str, ExpectedSymbol] = {}
    for symbol, meta in symbol_map.items():
        if not isinstance(meta, dict):
            report.fatal("PostInputSymbolMapConsistent", "symbol map 条目必须是 object。", symbol=symbol)
            continue
        yaml_path = str(meta.get("field_path") or "")
        node = get_by_yaml_path(resolved, yaml_path)
        if node is None and str(meta.get("type")) == "pin_part":
            node = get_by_yaml_path(resolved, parent_pin_path(yaml_path))
        if node is None:
            report.fatal(
                "PostInputSymbolMapConsistent",
                "symbol map 中的 YAML 路径无法在 resolved 树中找到。",
                symbol=symbol,
                yaml_path=yaml_path,
            )
            continue
        if not isinstance(node, dict):
            node = None
        ftype = meta.get("type") or (node.get("type") if node else None)
        item = ExpectedSymbol(
            symbol=normalize_symbol(symbol),
            yaml_path=yaml_path,
            node=node,
            type=str(ftype) if ftype else None,
            default=meta.get("default") if "default" in meta else (node.get("default") if node else None),
            file=meta.get("file"),
            options=node.get("options") if node else None,
            range=extract_range(node),
            configurable=node.get("configurable") if node else None,
            presence=node.get("presence") if node else None,
        )
        item.emission = infer_emission(item)
        expected[item.symbol] = item
    add_generated_enable_symbols(expected)
    attach_bus_select_targets(resolved, expected)
    return expected


def infer_emission(item: ExpectedSymbol) -> str:
    if item.type == "pin_part":
        return "pin_part"
    if item.type == "enum" and item.configurable is True and not (item.node or {}).get("options_free"):
        return "enum"
    if item.configurable is False:
        if item.type == "bool" and item.default is True:
            return "hidden_config"
        if item.type == "enum":
            return "hidden_fixed_enum"
        return "fixed_comment"
    return "config"


def add_generated_enable_symbols(expected: dict[str, ExpectedSymbol]) -> None:
    """补齐 Kconfig 生成器派生出来的 *_ENABLE 符号。

    `hw_kconfig_map.json` 主要记录 YAML 节点本体符号。对于
    `presence: optional` 且 `type != bool` 的字段/资源，生成器会额外输出
    `<SYMBOL>_ENABLE` 作为启用开关，但这个派生符号并不一定写入 map。
    事后校验必须认识这些符号，否则真实 menuconfig 生成的 `.config` 会被
    误报为未知符号。
    """

    additions: dict[str, ExpectedSymbol] = {}
    for symbol, item in list(expected.items()):
        if symbol.endswith("_ENABLE"):
            continue
        if item.type == "pin_part":
            continue
        # bus_binding 的 override 字段由 emit_bus_overrides() 直接生成具体条目，
        # 不再额外生成 <FIELD>_ENABLE。否则会凭空推导出
        # BOARD_xxx_UART_HARDWARE_FLOW_CONTROL_ENABLE 这类 Kconfig 中不存在的符号，
        # 并在后续父 enable 检查里造成误报。
        if "/bus_binding/peripheral_ref/fields/" in item.yaml_path:
            continue
        if item.presence != "optional" or item.configurable is not True or item.type == "bool":
            continue
        enable_symbol = f"{symbol}_ENABLE"
        if enable_symbol in expected:
            continue
        additions[enable_symbol] = ExpectedSymbol(
            symbol=enable_symbol,
            yaml_path=item.yaml_path,
            node=item.node,
            type="bool",
            default=item.default,
            file=item.file,
            emission="enable",
            configurable=True,
            presence=item.presence,
            owner_enable_symbol=find_owner_enable_for_path(item.yaml_path, expected),
        )
    expected.update(additions)


def attach_bus_select_targets(resolved: dict[str, Any], expected: dict[str, ExpectedSymbol]) -> None:
    """为板级设备 enable 符号记录 bus_binding 自动 select 的目标外设。

    Kconfig 中 `select STM32F4_UART1_ENABLE` 通常会自动设置目标符号，但用户
    可以手工修改 `.config` 绕过它。因此事后校验需要重新从 resolved YAML
    中找出设备绑定的外设 enable 符号，并验证设备启用时目标外设也启用。
    """

    devices = resolved.get("devices")
    if not isinstance(devices, dict):
        return
    for device_name, device in devices.items():
        if not isinstance(device, dict):
            continue
        device_symbol = symbol_for_path(f"/devices/{device_name}", expected)
        pref = get_peripheral_ref(device)
        if not device_symbol or not isinstance(pref, dict):
            continue
        # 与生成器一致：先按被引用外设的路径查符号，查不到再退回节点上显式写的
        # kconfig_symbol，否则没命名的外设会漏掉 select 联动检查。
        target_symbol: str | None = None
        source = pref.get("__ref_source")
        if isinstance(source, str) and source:
            target_symbol = symbol_for_path(source, expected)
        if not target_symbol and isinstance(pref.get("kconfig_symbol"), str):
            target_symbol = pref.get("kconfig_symbol")
        if target_symbol:
            expected[device_symbol].select_symbol = normalize_symbol(target_symbol)


def compute_effective_values(
    expected: dict[str, ExpectedSymbol],
    config_values: dict[str, ConfigValue],
) -> dict[str, Any]:
    """计算有效值。

    .config 中没有出现的符号，按 YAML/Kconfig 默认值推导。
    """

    effective: dict[str, Any] = {}
    for symbol, item in expected.items():
        if item.emission == "fixed_comment":
            effective[symbol] = item.default
        elif item.emission == "hidden_fixed_enum":
            # .config 内部存储的是 options 下标，但导出给固件/构建系统时
            # 使用 YAML 语义值，避免 C/JSON/CMake 消费端再反查 options。
            effective[symbol] = item.default
        elif item.type == "enum" and item.emission == "enum":
            effective[symbol] = selected_enum_value(item, config_values)
        elif item.type == "pin_part":
            effective[symbol] = config_values[symbol].value if symbol in config_values else pin_part_default(item, expected)
        else:
            effective[symbol] = config_values[symbol].value if symbol in config_values else default_for_config(item)
    return effective


# ---------------------------------------------------------------------------
# 校验规则
# ---------------------------------------------------------------------------


def check_unknown_symbols(
    report: Report,
    config_values: dict[str, ConfigValue],
    expected: dict[str, ExpectedSymbol],
) -> None:
    for symbol, value in config_values.items():
        if symbol not in expected and not is_enum_option_symbol(symbol, expected):
            report.warning(
                "PostSymbolKnown",
                ".config 中出现了 YAML/Kconfig map 未定义的符号。",
                symbol=symbol,
                actual=value.value,
                line=value.line,
            )


def check_symbols_and_values(
    report: Report,
    expected: dict[str, ExpectedSymbol],
    config_values: dict[str, ConfigValue],
    effective: dict[str, Any],
) -> None:
    for symbol, item in expected.items():
        value = config_values.get(symbol)

        if item.presence == "absent" and value is not None:
            report.error(
                "PostAbsentSymbolNotPresent",
                "presence: absent 的字段不应出现在 .config 中。",
                symbol=symbol,
                yaml_path=item.yaml_path,
                actual=value.value,
                line=value.line,
            )
            continue

        if item.emission == "fixed_comment" and value is not None:
            report.error(
                "PostFixedCommentNotUserSet",
                "configurable: false 的固定字段由注释表达，不允许用户在 .config 中注入该符号。",
                symbol=symbol,
                yaml_path=item.yaml_path,
                actual=value.value,
                expected=item.default,
                line=value.line,
            )
            continue

        if item.emission == "hidden_fixed_enum":
            expected_index = fixed_enum_index(item)
            if value is not None and value.value != expected_index:
                report.error(
                    "PostFixedEnumEqualsDefaultIndex",
                    "固定 enum 以隐藏 int config 表达，.config 中的值必须等于 default 在 options 中的索引。",
                    symbol=symbol,
                    yaml_path=item.yaml_path,
                    actual=value.value,
                    expected=expected_index,
                    line=value.line,
                )
            continue

        if item.emission == "hidden_config" and value is not None and value.value != default_for_config(item):
            report.error(
                "PostFixedBoolEqualsDefault",
                "隐藏固定 bool config 必须等于 YAML default。",
                symbol=symbol,
                yaml_path=item.yaml_path,
                actual=value.value,
                expected=default_for_config(item),
                line=value.line,
            )

        if item.emission in {"fixed_comment", "enum"}:
            continue

        check_type_value(report, item, effective.get(symbol), value.line if value else None)


def check_type_value(report: Report, item: ExpectedSymbol, value: Any, line: int | None) -> None:
    ftype = item.type
    if item.symbol.endswith("_ENABLE") and ftype in {None, "bool"}:
        if not isinstance(value, bool):
            report.error("PostOptionalEnableValueValid", "enable 符号必须是 bool 值 y/n。", symbol=item.symbol, yaml_path=item.yaml_path, actual=value, expected="bool", line=line)
        return
    if ftype in {None, "pin_part"}:
        return
    if ftype == "bool":
        if not isinstance(value, bool):
            report.error("PostBoolValue", "bool 符号值必须为 y/n。", symbol=item.symbol, yaml_path=item.yaml_path, actual=value, expected="bool", line=line)
        return
    if ftype in {"int", "uint8", "uint16", "uint32", "float"}:
        if not isinstance(value, int) or isinstance(value, bool):
            report.error("PostIntValue", "整数类型符号值必须是整数。", symbol=item.symbol, yaml_path=item.yaml_path, actual=value, expected="int", line=line)
            return
        rng = effective_range(item)
        if rng and not (rng[0] <= value <= rng[1]):
            report.error("PostRangeValue", "数值超出 YAML/Kconfig 允许范围。", symbol=item.symbol, yaml_path=item.yaml_path, actual=value, expected=rng, line=line)
        check_options_value(report, item, value, line)
        return
    if ftype == "hex":
        if not isinstance(value, int) or isinstance(value, bool):
            report.error("PostHexValue", "hex 符号值必须是十六进制或整数。", symbol=item.symbol, yaml_path=item.yaml_path, actual=value, expected="hex/int", line=line)
            return
        rng = effective_range(item)
        if rng and not (rng[0] <= value <= rng[1]):
            report.error("PostRangeValue", "hex 值超出允许范围。", symbol=item.symbol, yaml_path=item.yaml_path, actual=value, expected=rng, line=line)
        check_options_value(report, item, value, line)
        return
    if ftype == "string":
        if not isinstance(value, str):
            report.error("PostStringValue", "string 符号值必须是字符串。", symbol=item.symbol, yaml_path=item.yaml_path, actual=value, expected="string", line=line)
            return
        check_options_value(report, item, value, line)
        return

    check_options_value(report, item, value, line)


def check_options_value(report: Report, item: ExpectedSymbol, value: Any, line: int | None) -> None:
    """校验非 choice 类型的 options 约束。

    `enum` 默认由 choice 校验；但 int/uint/hex/string 也可以带 `options`，
    这类约束 Kconfig 可能只能用 range 近似表达，所以事后必须精确复核。
    """

    if item.options and item.type not in {"enum"} and value not in item.options:
        report.error(
            "PostOptionsValue",
            "有效值不属于 YAML options。",
            symbol=item.symbol,
            yaml_path=item.yaml_path,
            actual=value,
            expected=item.options,
            line=line,
        )


def check_enum_choices(
    report: Report,
    expected: dict[str, ExpectedSymbol],
    config_values: dict[str, ConfigValue],
) -> None:
    for symbol, item in expected.items():
        if item.type != "enum" or item.emission != "enum":
            continue
        options = item.options or []
        option_symbols = {enum_option_symbol(symbol, option): option for option in options}
        for opt_symbol in option_symbols:
            present = config_values.get(opt_symbol)
            # A choice option that is present but not a clean y/n would be
            # treated as "not selected" below, silently dropping the value.
            if present is not None and not isinstance(present.value, bool):
                report.error(
                    "PostBoolValue",
                    "enum choice 选项符号值必须为 y/n。",
                    symbol=opt_symbol,
                    yaml_path=item.yaml_path,
                    actual=present.value,
                    expected="bool",
                    line=present.line,
                )
        selected = [
            (opt_symbol, option)
            for opt_symbol, option in option_symbols.items()
            if config_values.get(opt_symbol) and config_values[opt_symbol].value is True
        ]

        if selected and len(selected) != 1:
            report.error(
                "PostEnumChoiceExactlyOne",
                "enum choice 同时选择了多个选项。",
                symbol=symbol,
                yaml_path=item.yaml_path,
                actual=[s for s, _ in selected],
                expected="exactly one",
            )
        if not selected and item.default not in options:
            report.error(
                "PostEnumChoiceDefaultAllowed",
                "enum 默认值不在 options 中，无法推导默认 choice。",
                symbol=symbol,
                yaml_path=item.yaml_path,
                actual=item.default,
                expected=options,
            )


def check_pin_values(
    report: Report,
    expected: dict[str, ExpectedSymbol],
    config_values: dict[str, ConfigValue],
    effective: dict[str, Any],
) -> None:
    for symbol, item in expected.items():
        if item.type != "pin":
            continue
        for suffix, rule in (("PORT", "PostPinPortValue"), ("PIN", "PostPinNumberValue"), ("AF", "PostPinAfValue")):
            sub_symbol = f"{symbol}_{suffix}"
            if sub_symbol not in expected:
                report.error(rule, "pin 字段缺少派生符号。", symbol=sub_symbol, yaml_path=item.yaml_path)
                continue
            sub_value = effective.get(sub_symbol)
            line = config_values[sub_symbol].line if sub_symbol in config_values else None
            if suffix == "PIN":
                if not isinstance(sub_value, int) or not (0 <= sub_value <= 15):
                    report.error(rule, "pin number 必须是 0..15 的整数。", symbol=sub_symbol, yaml_path=item.yaml_path, actual=sub_value, expected="0..15", line=line)
            else:
                if not isinstance(sub_value, str):
                    report.error(rule, "pin port/af 必须是字符串。", symbol=sub_symbol, yaml_path=item.yaml_path, actual=sub_value, expected="string", line=line)


def check_conditions(
    report: Report,
    expected: dict[str, ExpectedSymbol],
    config_values: dict[str, ConfigValue],
    effective: dict[str, Any],
) -> None:
    """复核 presence: conditional 的条件。

    当前 YAML 使用的条件形态是：
      field_name.default == true
      field_name.default != disabled

    这里实现这类简单比较，并使用 `.config` 的有效值替代 YAML default。
    这样即使用户手工修改 `.config` 绕过 Kconfig depends on，也能发现
    “条件为 false 但条件字段被强行启用/赋值”的问题。
    """

    for symbol, item in expected.items():
        if item.presence != "conditional" or not isinstance(item.node, dict):
            continue
        condition = item.node.get("condition")
        if not isinstance(condition, str) or not condition.strip():
            report.error("PostConditionEvaluable", "presence: conditional 必须带有可求值的 condition。", symbol=symbol, yaml_path=item.yaml_path)
            continue
        result = eval_simple_condition(condition, item, expected, effective)
        if result is None:
            report.warning(
                "PostConditionEvaluable",
                "暂不支持该复杂 condition 的事后求值，已跳过条件复核。",
                symbol=symbol,
                yaml_path=item.yaml_path,
                actual=condition,
            )
            continue
        if result is False:
            for related in related_symbols_for_item(symbol, item, expected):
                actual = config_values.get(related)
                if actual is not None and is_effectively_enabled_or_set(actual.value):
                    report.error(
                        "PostConditionalFalseNoSymbol",
                        "condition 当前求值为 false，但 .config 中仍显式启用了该条件字段或其派生符号。",
                        symbol=related,
                        yaml_path=item.yaml_path,
                        actual=actual.value,
                        expected=f"{condition} == false, symbol should be inactive",
                        line=actual.line,
                    )


def check_parent_enable_and_bus_select(
    report: Report,
    expected: dict[str, ExpectedSymbol],
    config_values: dict[str, ConfigValue],
    effective: dict[str, Any],
) -> None:
    """实现最小阶段的父 enable 和 bus select 校验。

    这里按符号命名做保守判断：
    - BOARD_xxx_ENABLE=y 时，如果存在 bus override，外设 enable 应为 y。
    - 子字段显式出现在 .config 且父 enable 为 false，报 Warning。
    """

    for symbol, item in expected.items():
        if not symbol.endswith("_ENABLE") or effective.get(symbol) is not True:
            continue
        if item.select_symbol and effective.get(item.select_symbol) is not True:
            line = config_values[symbol].line if symbol in config_values else None
            report.error(
                "PostDeviceEnableSelectsPeripheral",
                "板上设备已启用，但 bus_binding 绑定的 MCU 外设 enable 未启用；这通常说明 .config 被手工改坏，或 Kconfig select 没有生效。",
                symbol=symbol,
                yaml_path=item.yaml_path,
                actual=f"{symbol}=y, {item.select_symbol}={effective.get(item.select_symbol)!r}",
                expected=f"{item.select_symbol}=y",
                line=line,
            )

    for symbol, value in config_values.items():
        # choice 子符号是 Kconfig 自动生成和维护的布尔选项，不是 YAML 字段
        # 本体。它们的可见性已经由 choice 自身 depends on 控制；这里若再用
        # 命名前缀推导父 enable，容易把合法的默认选项误判成“子字段越权”。
        if is_enum_option_symbol(symbol, expected):
            continue
        # `# CONFIG_FOO is not set` 会解析为 False。false 本身不代表用户启用
        # 了隐藏子配置，因此不需要报告“不会生效”的警告。
        if not is_effectively_enabled_or_set(value.value):
            continue
        parent = find_enable_parent(symbol, expected)
        if parent and effective.get(parent) is False:
            report.error(
                "PostParentEnableSatisfied",
                "子符号出现在 .config 中，但父级 enable 为 n；该配置不会生效。",
                symbol=symbol,
                actual=value.value,
                expected=f"{parent}=y",
                line=value.line,
            )


def find_enable_parent(symbol: str, expected: dict[str, ExpectedSymbol]) -> str | None:
    """Return the enable symbol that gates `symbol`, if there is one.

    `find_parent_enable` rebuilds a parent name from a symbol prefix, which for
    an `*_ENABLE` symbol resolves straight back to the symbol itself, so those
    are resolved through the YAML path instead.
    """

    if symbol.endswith("_ENABLE"):
        item = expected.get(symbol)
        if item is None:
            return None
        owner = item.owner_enable_symbol or find_owner_enable_for_path(item.yaml_path, expected)
        return owner if owner and owner != symbol else None
    if "_" not in symbol:
        return None
    return find_parent_enable(symbol, expected)


# ---------------------------------------------------------------------------
# 导出文件
# ---------------------------------------------------------------------------


def write_exports(
    output_dir: Path,
    effective: dict[str, Any],
    expected: dict[str, ExpectedSymbol],
    *,
    cpu_variables: dict[str, str | bool] | None = None,
) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "hw_config.json"
    header_path = output_dir / "hw_config.h"
    cmake_path = output_dir / "hw_config.cmake"

    export_data = {
        symbol: {
            "value": value,
            "yaml_path": expected[symbol].yaml_path,
            "type": expected[symbol].type,
        }
        for symbol, value in sorted(effective.items())
    }

    cmake_values = effective | cpu_variables if cpu_variables else effective
    cmake_config = render_cmake(cmake_values)
    json_path.write_text(json.dumps(export_data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    header_path.write_text(render_c_header(effective, expected), encoding="utf-8", newline="\n")
    cmake_path.write_text(cmake_config, encoding="utf-8", newline="\n")
    return [json_path, header_path, cmake_path]


def render_c_header(effective: dict[str, Any], expected: dict[str, ExpectedSymbol]) -> str:
    lines = [
        "/* Auto-generated by config_validator.py. Do not edit. */",
        "#pragma once",
        "",
    ]
    for symbol, value in sorted(effective.items()):
        item = expected[symbol]
        macro = f"HW_{symbol}"
        if item.emission == "fixed_comment" and symbol not in effective:
            continue
        lines.append(f"/* {item.yaml_path} */")
        if isinstance(value, bool):
            lines.append(f"#define {macro} {1 if value else 0}")
        elif isinstance(value, int):
            lines.append(f"#define {macro} {value}")
        elif isinstance(value, str):
            lines.append(f'#define {macro} "{escape_c_string(value)}"')
        else:
            lines.append(f"/* {macro} = {json.dumps(value, ensure_ascii=False)} */")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_cmake(effective: dict[str, Any]) -> str:
    lines = ["# Auto-generated by config_validator.py. Do not edit.", ""]
    for symbol, value in sorted(effective.items()):
        if isinstance(value, bool):
            cmake_value = "ON" if value else "OFF"
        elif value is None:
            cmake_value = ""
        elif isinstance(value, (dict, list)):
            cmake_value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        else:
            cmake_value = str(value)
        cmake_value = cmake_value.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'set(HW_{symbol} "{cmake_value}")')
    firmware_helper = Path(__file__).resolve().parent / "cmake" / "firmware.cmake"
    lines.extend(("", firmware_helper.read_text(encoding="utf-8").rstrip()))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def parse_config_scalar(text: str) -> Any:
    if text in BOOL_TRUE:
        return True
    if text in BOOL_FALSE:
        return False
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return unescape_config_string(text[1:-1])
    try:
        if text.lower().startswith("0x"):
            return int(text, 16)
        return int(text, 10)
    except ValueError:
        return text


C_SIMPLE_ESCAPES = {
    "a": "\a", "b": "\b", "t": "\t", "n": "\n", "v": "\v",
    "f": "\f", "r": "\r", '"': '"', "'": "'", "\\": "\\",
}


def unescape_config_string(text: str) -> str:
    """Expand C-style escapes in a quoted .config value.

    Must not use the `unicode_escape` codec: it decodes UTF-8 bytes as
    latin-1, so a value such as "é" would silently turn into "Ã©".
    """

    out: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char != "\\" or index + 1 >= length:
            out.append(char)
            index += 1
            continue
        follow = text[index + 1]
        if follow in C_SIMPLE_ESCAPES:
            out.append(C_SIMPLE_ESCAPES[follow])
            index += 2
            continue
        if follow in "xuU":
            width = 2 if follow == "x" else 4
            digits = text[index + 2 : index + 2 + width]
            if len(digits) == width:
                try:
                    code = int(digits, 16)
                except ValueError:
                    code = None
                # Rejecting surrogates keeps a lone `\uD800` from producing a
                # string that cannot be encoded to JSON or UTF-8 later on.
                if code is not None and not (0xD800 <= code <= 0xDFFF):
                    out.append(chr(code))
                    index += 2 + width
                    continue
        # Unknown escape: keep it verbatim rather than guessing.
        out.append(char)
        index += 1
    return "".join(out)


def default_for_config(item: ExpectedSymbol) -> Any:
    if item.type == "bool" or item.symbol.endswith("_ENABLE"):
        return default_bool(item.default)
    if item.type == "float":
        try:
            return int(round(float(item.default) * 1000))
        except Exception:
            return 0
    if item.type in {"int", "uint8", "uint16", "uint32", "hex"}:
        try:
            return int(item.default)
        except Exception:
            return 0
    if item.type == "string":
        return "" if item.default is None else str(item.default)
    return item.default


def fixed_enum_index(item: ExpectedSymbol) -> int:
    """返回固定 enum 在 options 中的索引。

    Kconfig 没有“只读 enum choice”。生成器对 `configurable: false` 的 enum
    使用隐藏 int 保存 options 下标，因此 `.config` 中看到的是 0/1/2，
    不是 YAML 的字符串值。
    """

    options = item.options or []
    try:
        return options.index(item.default)
    except ValueError:
        return 0


def selected_enum_value(item: ExpectedSymbol, config_values: dict[str, ConfigValue]) -> Any:
    for option in item.options or []:
        opt_symbol = enum_option_symbol(item.symbol, option)
        if config_values.get(opt_symbol) and config_values[opt_symbol].value is True:
            return option
    return item.default


def eval_simple_condition(
    condition: str,
    item: ExpectedSymbol,
    expected: dict[str, ExpectedSymbol],
    effective: dict[str, Any],
) -> bool | None:
    """求值简单 condition 表达式。

    支持：
      sibling.default == literal
      sibling.default != literal

    `sibling` 按当前字段所在的最近 `/fields/` 作用域查找。例如
    `/devices/user_led/fields/blink_period_ms` 的条件
    `blink_support.default == true` 会解析到
    `/devices/user_led/fields/blink_support`。
    """

    match = re.fullmatch(r"\s*([A-Za-z_][A-Za-z0-9_]*)\.default\s*(==|!=)\s*([^\s]+)\s*", condition)
    if not match:
        return None
    field_name, operator, literal_text = match.groups()
    other = find_sibling_item(item.yaml_path, field_name, expected)
    if other is None:
        return None
    left = effective.get(other.symbol, default_for_config(other))
    right = parse_condition_literal(literal_text)
    equal = normalize_condition_value(left) == normalize_condition_value(right)
    return equal if operator == "==" else not equal


def find_sibling_item(path: str, field_name: str, expected: dict[str, ExpectedSymbol]) -> ExpectedSymbol | None:
    parts = path.strip("/").split("/")
    for index in range(len(parts), 0, -1):
        base = "/" + "/".join(parts[:index])
        if base.endswith("/fields"):
            candidate = f"{base}/{field_name}"
            found = item_for_path(candidate, expected)
            if found is not None:
                return found
    suffix = f"/{field_name}"
    matches = [item for item in expected.values() if item.yaml_path.endswith(suffix)]
    return matches[0] if len(matches) == 1 else None


def item_for_path(path: str, expected: dict[str, ExpectedSymbol]) -> ExpectedSymbol | None:
    for item in expected.values():
        if item.yaml_path == path and item.type != "pin_part":
            return item
    return None


def parse_condition_literal(text: str) -> Any:
    lowered = text.strip().strip('"').strip("'").lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    try:
        if lowered.startswith("0x"):
            return int(lowered, 16)
        return int(lowered, 10)
    except ValueError:
        return text.strip().strip('"').strip("'")


def normalize_condition_value(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.lower()
        if lowered in {"true", "enabled", "enable", "y", "yes"}:
            return True
        if lowered in {"false", "disabled", "disable", "n", "no"}:
            return False
        return lowered
    return value


def related_symbols_for_item(symbol: str, item: ExpectedSymbol, expected: dict[str, ExpectedSymbol]) -> list[str]:
    related = [symbol]
    enable_symbol = f"{symbol}_ENABLE"
    if enable_symbol in expected:
        related.append(enable_symbol)
    if item.type == "enum":
        related.extend(enum_option_symbol(symbol, option) for option in item.options or [])
    if item.type == "pin":
        related.extend(f"{symbol}_{suffix}" for suffix in ("PORT", "PIN", "AF"))
    return related


def is_effectively_enabled_or_set(value: Any) -> bool:
    if value is False or value is None:
        return False
    if isinstance(value, str) and value == "":
        return False
    return True


def pin_part_default(item: ExpectedSymbol, expected: dict[str, ExpectedSymbol]) -> Any:
    parent_symbol = item.symbol.rsplit("_", 1)[0]
    suffix = item.symbol.rsplit("_", 1)[-1]
    parent = expected.get(parent_symbol)
    default = parent.default if parent else None
    if isinstance(default, dict):
        if suffix == "PORT":
            return "" if default.get("port") is None else str(default.get("port"))
        if suffix == "PIN":
            return int(default.get("number") or 0)
        if suffix == "AF":
            return "" if default.get("af") is None else str(default.get("af"))
    return 0 if suffix == "PIN" else ""


def effective_range(item: ExpectedSymbol) -> tuple[int | float, int | float] | None:
    rng = item.range
    type_rng = {
        "uint8": (0, 255),
        "uint16": (0, 65535),
        "uint32": (0, 4294967295),
    }.get(str(item.type))
    if item.type == "float" and rng:
        rng = (int(round(float(rng[0]) * 1000)), int(round(float(rng[1]) * 1000)))
    if rng and type_rng:
        return (max(type_rng[0], rng[0]), min(type_rng[1], rng[1]))
    return rng or type_rng


def extract_range(node: dict[str, Any] | None) -> tuple[int | float, int | float] | None:
    if not node:
        return None
    rng = node.get("range")
    if isinstance(rng, list) and len(rng) == 2:
        return (rng[0], rng[1])
    options = node.get("options")
    if isinstance(options, list) and options and all(isinstance(v, int) and not isinstance(v, bool) for v in options):
        return (min(options), max(options))
    return None


def default_bool(value: Any) -> bool:
    return value is True or str(value).lower() in {"enabled", "enable", "y", "yes", "true", "1"}


def enum_option_symbol(symbol: str, option: Any) -> str:
    return normalize_symbol(f"{symbol}_{option_to_symbol(option)}")


def option_to_symbol(value: Any) -> str:
    text = str(value).upper()
    text = re.sub(r"[^A-Z0-9_]", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    if not text:
        text = "EMPTY"
    if text[0].isdigit():
        text = f"V_{text}"
    return text


def is_enum_option_symbol(symbol: str, expected: dict[str, ExpectedSymbol]) -> bool:
    for base, item in expected.items():
        if item.type == "enum":
            for option in item.options or []:
                if enum_option_symbol(base, option) == symbol:
                    return True
    return False


def find_parent_enable(symbol: str, expected: dict[str, ExpectedSymbol]) -> str | None:
    parts = symbol.split("_")
    for i in range(len(parts) - 1, 1, -1):
        candidate = "_".join(parts[:i]) + "_ENABLE"
        if candidate in expected:
            return candidate
    return None


def find_owner_enable_for_path(path: str, expected: dict[str, ExpectedSymbol]) -> str | None:
    """根据 YAML 路径找到最近的外设/设备 enable 符号。"""

    parts = path.strip("/").split("/")
    if len(parts) >= 2 and parts[0] in {"devices", "peripherals"}:
        return symbol_for_path(f"/{parts[0]}/{parts[1]}", expected)
    return None


def symbol_for_path(path: str, expected: dict[str, ExpectedSymbol]) -> str | None:
    for symbol, item in expected.items():
        if item.yaml_path == path:
            return symbol
    return None


def get_peripheral_ref(device: dict[str, Any]) -> dict[str, Any] | None:
    bus_binding = device.get("bus_binding")
    if isinstance(bus_binding, dict) and isinstance(bus_binding.get("peripheral_ref"), dict):
        return bus_binding["peripheral_ref"]
    return None


def normalize_symbol(symbol: str) -> str:
    if symbol.startswith("CONFIG_"):
        symbol = symbol[len("CONFIG_") :]
    return symbol.upper()


def get_by_yaml_path(root: Any, path: str) -> Any:
    if not path:
        return None
    cur = root
    for raw in path.strip("/").split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def contains_control_key(value: Any) -> bool:
    if isinstance(value, dict):
        if any(k in value for k in CONTROL_KEYS):
            return True
        return any(contains_control_key(v) for v in value.values())
    if isinstance(value, list):
        return any(contains_control_key(v) for v in value)
    return False


def parent_pin_path(path: str) -> str:
    """把虚拟 pin part 路径还原到真实 pin 字段路径。

    例如：
      /devices/user_button/resources/gpio_pin/port
    对应真实 YAML 节点：
      /devices/user_button/resources/gpio_pin
    """

    parts = path.rstrip("/").split("/")
    if parts and parts[-1] in {"port", "pin", "af"}:
        return "/".join(parts[:-1])
    return path


def escape_c_string(value: str) -> str:
    out: list[str] = []
    for char in str(value):
        code = ord(char)
        if char == "\\":
            out.append("\\\\")
        elif char == '"':
            out.append('\\"')
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif code < 0x20 or code == 0x7F:
            # An unescaped control byte inside a "..." would terminate the
            # #define and make hw_config.h invalid C.
            out.append(f"\\x{code:02x}")
        else:
            out.append(char)
    return "".join(out)


def supports_color() -> bool:
    return bool(sys.stdout.isatty() or os.environ.get("WT_SESSION") or os.environ.get("ANSICON"))


def color(text: str, code: str, enabled: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if enabled else text


def print_report(report: Report, *, no_color: bool = False) -> None:
    use_color = supports_color() and not no_color
    style = {
        "Fatal Error": "1;35",
        "Error": "1;31",
        "Warning": "1;33",
    }
    for diag in report.diagnostics:
        label = color(diag.level.upper(), style.get(diag.level, "0"), use_color)
        print(f"{label} {color(diag.rule, '36', use_color)}")
        if diag.symbol:
            print(f"  symbol   : {diag.symbol}")
        if diag.yaml_path:
            print(f"  yaml path: {diag.yaml_path}")
        if diag.line:
            print(f"  .config  : line {diag.line}")
        if diag.actual is not None:
            print(f"  actual   : {diag.actual}")
        if diag.expected is not None:
            print(f"  expected : {diag.expected}")
        print(f"  reason   : {diag.message}")
        print()
    summary = f"Validation finished: {len(report.fatal_errors)} fatal, {len(report.errors)} error(s), {len(report.warnings)} warning(s)."
    color_code = "1;31" if report.fatal_errors or report.errors else ("1;33" if report.warnings else "1;32")
    print(color(summary, color_code, use_color))


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate .config against resolved YAML hardware description.")
    parser.add_argument("config", help="Path to .config")
    parser.add_argument("--map", required=True, dest="map_path", help="Path to hw_kconfig_map.json")
    parser.add_argument("--resolved", help="Path to hw_resolved.yaml")
    parser.add_argument("--yaml-entry", action="append", default=[], help="Original YAML entry, e.g. boards.yaml. Can be repeated.")
    parser.add_argument("-o", "--output-dir", default="config_export", help="Directory for generated hw_config.h/json/cmake")
    parser.add_argument("--json-report", help="Write diagnostics as JSON")
    parser.add_argument("--warnings-as-errors", action="store_true", help="Promote warnings to errors")
    parser.add_argument("--no-color", action="store_true", help="Disable colored output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    result = validate_config(
        Path(args.config),
        Path(args.map_path),
        resolved_path=Path(args.resolved) if args.resolved else None,
        yaml_entries=[Path(p) for p in args.yaml_entry],
        output_dir=Path(args.output_dir),
        warnings_as_errors=args.warnings_as_errors,
    )
    print_report(result.report, no_color=args.no_color)

    if args.json_report:
        data = [diag.__dict__ for diag in result.report.diagnostics]
        Path(args.json_report).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    if result.report.ok():
        print(f"Generated export files in {Path(args.output_dir).resolve()}")
        for path in result.written_files:
            print(f"  write {path}")
    if result.report.fatal_errors or result.report.errors:
        return 1
    if result.report.warnings:
        return 2
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # pragma: no cover
        print(f"INTERNAL ERROR: {exc}", file=sys.stderr)
        raise SystemExit(3)
