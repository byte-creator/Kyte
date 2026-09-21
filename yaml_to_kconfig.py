#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YAML 硬件描述到 Kconfig 的生成器。

这个文件实现的是 YAML 描述规范中的 Phase 6：Kconfig 生成。

设计目标：
1. 命令行可直接使用：先复用 yaml_validator.py 完成 Phase 0~5，再生成 Kconfig。
2. 也可作为库使用：调用 generate_kconfig(resolved_hw, output_dir) 直接传入已展开字典树。
3. 代码里保留较详细的中文注释，说明每一步为什么这样生成 Kconfig。

注意：
本模块假定输入的 resolved_hw 已经通过前置校验；也就是说，这里不再重复
实现 YAML 继承、引用、覆写、三元核心完整性等校验。
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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
    HardwareYamlValidator = None  # type: ignore[assignment]
    HardwareYamlLoader = yaml.SafeLoader  # type: ignore[assignment]
    expand_entry_files = None  # type: ignore[assignment]
    merge_resolved_roots = None  # type: ignore[assignment]


# Kconfig 符号只能包含大写字母、数字和下划线，并且不能以数字开头。
KCONFIG_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
PERIPHERAL_NAME_RE = re.compile(r"^([a-z][a-z0-9]*?)([0-9]+)$")


@dataclass
class GenerationResult:
    """生成结果，方便 CLI 和其他 Python 代码复用。"""

    files_written: list[Path] = field(default_factory=list)
    files_unchanged: list[Path] = field(default_factory=list)
    symbol_map: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


class KconfigBuffer:
    """带缩进管理的 Kconfig 文本缓冲区。

    Kconfig 使用 4 空格缩进更易读，但语法本身不强制缩进。
    用这个类可以避免手写字符串时漏缩进、漏空行。
    """

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.indent = 0

    def line(self, text: str = "") -> None:
        if text:
            self.lines.append("    " * self.indent + text)
        else:
            self.lines.append("")

    def push(self) -> None:
        self.indent += 1

    def pop(self) -> None:
        self.indent = max(0, self.indent - 1)

    def extend(self, other: "KconfigBuffer") -> None:
        self.lines.extend(other.lines)

    def text(self) -> str:
        # Kconfig 文件以换行结尾，便于 diff 和部分构建工具处理。
        return "\n".join(self.lines).rstrip() + "\n"


@dataclass
class FieldRef:
    """记录一个 YAML 字段与 Kconfig 符号之间的关系。"""

    path: str
    node: dict[str, Any]
    symbol: str
    owner_symbol: str
    file_name: str


class GenerationContext:
    """生成过程中的全局上下文。

    这里集中保存符号表、反查表、输出文件内容和一些工程元信息。
    """

    def __init__(self, root: dict[str, Any], output_dir: Path) -> None:
        self.root = root
        self.output_dir = output_dir
        meta = root.get("meta") if isinstance(root.get("meta"), dict) else {}
        self.mcu_family = str(meta.get("mcu_family", "MCU")).upper()
        self.mcu_model = str(meta.get("mcu_model", "MCU"))

        self.symbol_by_path: dict[str, str] = {}
        self.path_by_symbol: dict[str, str] = {}
        self.field_by_path: dict[str, FieldRef] = {}
        self.node_by_path: dict[str, dict[str, Any]] = {}
        self.files: dict[str, str] = {}
        self.symbol_map: dict[str, dict[str, Any]] = {}
        self.warnings: list[str] = []

    def register_symbol(self, path: str, symbol: str, node: dict[str, Any], file_name: str) -> None:
        """注册符号并检查重复。

        前置校验器理论上已经检查过符号重复；这里再检查一次，是为了避免
        Kconfig 生成阶段因为自动符号策略变化而产生隐藏冲突。
        """

        symbol = sanitize_symbol(symbol)
        if symbol in self.path_by_symbol and self.path_by_symbol[symbol] != path:
            raise ValueError(
                f"Duplicate Kconfig symbol {symbol}: {path} conflicts with {self.path_by_symbol[symbol]}"
            )
        self.symbol_by_path[path] = symbol
        self.path_by_symbol[symbol] = path
        self.node_by_path[path] = node
        self.symbol_map[symbol] = {
            "field_path": path,
            "type": node.get("type"),
            "default": node.get("default"),
            "file": file_name,
        }


@dataclass
class EmitContext:
    """单个字段/资源生成时的局部上下文。"""

    owner_name: str
    owner_symbol: str
    file_name: str
    path: str
    depends: list[str] = field(default_factory=list)
    scope: str = "field"
    device_name: str | None = None


def generate_kconfig(resolved_hw: dict[str, Any], output_dir: str | Path) -> GenerationResult:
    """核心 API：把已展开 YAML 字典树生成 Kconfig 文件集合。"""

    output_path = Path(output_dir)
    ctx = GenerationContext(copy.deepcopy(resolved_hw), output_path)

    assign_all_symbols(ctx)
    emit_all_files(ctx)
    write_output_files(ctx)

    return GenerationResult(
        files_written=getattr(ctx, "files_written", []),
        files_unchanged=getattr(ctx, "files_unchanged", []),
        symbol_map=ctx.symbol_map,
        warnings=ctx.warnings,
    )


# ---------------------------------------------------------------------------
# Pass 1：符号分配
# ---------------------------------------------------------------------------


def assign_all_symbols(ctx: GenerationContext) -> None:
    """为所有外设、设备、字段、资源提前分配 Kconfig 符号。

    condition 表达式会引用其他字段，因此必须先有完整符号表，后续才能把
    `xxx.default` 转成 `CONFIG_SYMBOL` 或 choice 子符号。
    """

    peripherals = ctx.root.get("peripherals")
    if isinstance(peripherals, dict):
        for name, node in peripherals.items():
            if isinstance(node, dict):
                assign_peripheral_symbols(ctx, str(name), node)

    devices = ctx.root.get("devices")
    if isinstance(devices, dict):
        for name, node in devices.items():
            if isinstance(node, dict):
                assign_device_symbols(ctx, str(name), node)


def assign_peripheral_symbols(ctx: GenerationContext, name: str, node: dict[str, Any]) -> None:
    path = f"/peripherals/{name}"
    symbol = node.get("kconfig_symbol") or f"{ctx.mcu_family}_{name.upper()}_ENABLE"
    ctx.register_symbol(path, symbol, node, file_for_kind(node))

    prefix = strip_suffix(ctx.symbol_by_path[path], "_ENABLE")
    assign_field_map_symbols(ctx, node.get("fields"), f"{path}/fields", prefix, file_for_kind(node))
    assign_resource_symbols(ctx, node.get("resources"), f"{path}/resources", prefix, file_for_kind(node))


def assign_device_symbols(ctx: GenerationContext, name: str, node: dict[str, Any]) -> None:
    path = f"/devices/{name}"
    symbol = node.get("kconfig_symbol") or f"BOARD_{name.upper()}_ENABLE"
    ctx.register_symbol(path, symbol, node, "Kconfig.board")

    prefix = strip_suffix(ctx.symbol_by_path[path], "_ENABLE")
    assign_field_map_symbols(ctx, node.get("fields"), f"{path}/fields", prefix, "Kconfig.board")
    assign_resource_symbols(ctx, node.get("resources"), f"{path}/resources", prefix, "Kconfig.board")

    # bus_binding.peripheral_ref 已经是展开后的外设节点。为了给 override 生成
    # BOARD_* 独立条目，这里也预先给其 fields 分配 board 命名空间符号。
    pref = get_peripheral_ref(node)
    if isinstance(pref, dict):
        bus_name = infer_bus_name(pref)
        override_prefix = f"{prefix}_{bus_name.upper()}"
        # 只有真正写了 $override 的字段才需要占用 board 命名空间。空集合表示
        # “一个都不要”，不能当成“不过滤”，否则未写 override 的板级设备会把整份
        # 外设字段表复制成 BOARD_* 条目塞进 hw_kconfig_map.json。
        assign_field_map_symbols(
            ctx,
            pref.get("fields"),
            f"{path}/bus_binding/peripheral_ref/fields",
            override_prefix,
            "Kconfig.board",
            prefer_existing=True,
            only_names=device_override_names(node),
        )


def assign_resource_symbols(
    ctx: GenerationContext,
    resources: Any,
    base_path: str,
    owner_prefix: str,
    file_name: str,
) -> None:
    if not isinstance(resources, dict):
        return
    for resource_name, resource in resources.items():
        if not isinstance(resource, dict):
            continue
        path = f"{base_path}/{resource_name}"
        # 资源块有两类形态：
        # 1. dma_tx / irq 这类“资源容器”，下面还有 fields。
        # 2. pwr_pin / cs_pin 这类资源本身就是一个 pin 字段。
        #
        # 资源自身符号不带 _ENABLE；当 presence=optional 时，enable 符号
        # 在生成阶段统一追加 _ENABLE。这样可得到：
        #   BOARD_GPS_PWR_PIN_ENABLE
        #   BOARD_GPS_PWR_PIN_PORT
        symbol = resource.get("kconfig_symbol") or f"{owner_prefix}_{str(resource_name).upper()}"
        ctx.register_symbol(path, symbol, resource, file_name)
        resource_prefix = strip_suffix(symbol, "_ENABLE")
        if resource.get("type") == "pin":
            register_pin_symbols(ctx, path, resource_prefix, resource, file_name)
        assign_field_map_symbols(ctx, resource.get("fields"), f"{path}/fields", resource_prefix, file_name)


def assign_field_map_symbols(
    ctx: GenerationContext,
    fields: Any,
    base_path: str,
    prefix: str,
    file_name: str,
    *,
    prefer_existing: bool = False,
    only_names: set[str] | None = None,
) -> None:
    if not isinstance(fields, dict):
        return
    for field_name, field in fields.items():
        if only_names is not None and str(field_name) not in only_names:
            continue
        if not isinstance(field, dict):
            continue
        if field.get("presence") == "absent":
            continue
        path = f"{base_path}/{field_name}"

        # prefer_existing 用于 bus override：如果展开后的外设字段保留了原始
        # kconfig_symbol，我们不能继续使用 STM32F4_UART1_BAUD_RATE，否则会污染
        # 全局外设符号；这里强制使用 BOARD_* 命名空间。
        if prefer_existing:
            # 只有 board override 命名空间会走这里。
            # 注意：$override 展开后，字段可能继承了外设原始 kconfig_symbol，
            # 例如 STM32F4_UART1_DATA_BITS。这个符号不能用于板级 override，
            # 否则会和全局外设字段冲突。只有原始 $override 块里显式写过
            # kconfig_symbol 时，attach_override_field_metadata 才会放入
            # __override_kconfig_symbol。
            symbol = field.get("__override_kconfig_symbol") or f"{prefix}_{str(field_name).upper()}"
        else:
            symbol = field.get("kconfig_symbol") or f"{prefix}_{str(field_name).upper()}"

        ctx.register_symbol(path, symbol, field, file_name)
        ctx.field_by_path[path] = FieldRef(path, field, symbol, prefix, file_name)

        if field.get("type") == "pin":
            register_pin_symbols(ctx, path, symbol, field, file_name)

        child_prefix = symbol
        assign_field_map_symbols(ctx, field.get("fields"), f"{path}/fields", child_prefix, file_name)


def register_pin_symbols(ctx: GenerationContext, path: str, symbol: str, field: dict[str, Any], file_name: str) -> None:
    for suffix in ("PORT", "PIN", "AF"):
        pseudo_node = {"type": "pin_part", "default": None}
        ctx.register_symbol(f"{path}/{suffix.lower()}", f"{symbol}_{suffix}", pseudo_node, file_name)


# ---------------------------------------------------------------------------
# Pass 3/4：生成 Kconfig 内容并按文件分组
# ---------------------------------------------------------------------------


def emit_all_files(ctx: GenerationContext) -> None:
    grouped: dict[str, list[tuple[str, dict[str, Any]]]] = {}

    peripherals = ctx.root.get("peripherals")
    if isinstance(peripherals, dict):
        for name, node in peripherals.items():
            if not isinstance(node, dict) or node.get("presence") == "absent":
                continue
            grouped.setdefault(kind_of(node), []).append((str(name), node))

    for kind, items in grouped.items():
        file_name = f"Kconfig.{kind}"
        ctx.files[file_name] = emit_peripheral_file(ctx, kind, items).text()

    devices = ctx.root.get("devices")
    if isinstance(devices, dict) and devices:
        device_items = [(str(name), node) for name, node in devices.items() if isinstance(node, dict)]
        ctx.files["Kconfig.board"] = emit_board_file(ctx, device_items).text()

    ctx.files["Kconfig"] = emit_top_kconfig(ctx).text()


def emit_peripheral_file(ctx: GenerationContext, kind: str, items: list[tuple[str, dict[str, Any]]]) -> KconfigBuffer:
    buf = KconfigBuffer()
    buf.line(f'menu "{kind.upper()} Configuration"')
    buf.line("")
    buf.push()
    buf.line(f'comment "--- {ctx.mcu_model} {kind.upper()} Peripherals ---"')
    buf.line("")

    for name, node in items:
        emit_peripheral(ctx, buf, name, node)
        buf.line("")

    buf.pop()
    buf.line("endmenu")
    return buf


def emit_peripheral(ctx: GenerationContext, buf: KconfigBuffer, name: str, node: dict[str, Any]) -> None:
    path = f"/peripherals/{name}"
    symbol = ctx.symbol_by_path[path]

    emit_enable_config(buf, symbol, node, default_enabled=default_is_enabled(node.get("default")))
    buf.line("")
    buf.line(f"if {symbol}")
    buf.line("")
    buf.push()

    ectx = EmitContext(
        owner_name=name,
        owner_symbol=symbol,
        file_name=file_for_kind(node),
        path=path,
        depends=[symbol],
        scope="peripheral",
    )
    emit_field_map(ctx, buf, node.get("fields"), f"{path}/fields", ectx)
    emit_resources(ctx, buf, node.get("resources"), f"{path}/resources", ectx)

    buf.pop()
    buf.line("endif")


def emit_board_file(ctx: GenerationContext, items: list[tuple[str, dict[str, Any]]]) -> KconfigBuffer:
    buf = KconfigBuffer()
    buf.line('menu "Board Devices"')
    buf.line("")
    buf.push()
    for name, node in items:
        if node.get("presence") == "absent":
            continue
        emit_device(ctx, buf, name, node)
        buf.line("")
    buf.pop()
    buf.line("endmenu")
    return buf


def emit_device(ctx: GenerationContext, buf: KconfigBuffer, name: str, node: dict[str, Any]) -> None:
    path = f"/devices/{name}"
    symbol = ctx.symbol_by_path[path]
    selects = collect_device_selects(ctx, node)

    emit_enable_config(buf, symbol, node, default_enabled=default_is_enabled(node.get("default")), selects=selects)
    buf.line("")
    buf.line(f"if {symbol}")
    buf.line("")
    buf.push()

    ectx = EmitContext(
        owner_name=name,
        owner_symbol=symbol,
        file_name="Kconfig.board",
        path=path,
        depends=[symbol],
        scope="device",
        device_name=name,
    )
    buf.line('menu "Device Options"')
    buf.line("")
    buf.push()
    emit_field_map(ctx, buf, node.get("fields"), f"{path}/fields", ectx)
    buf.pop()
    buf.line("endmenu")
    buf.line("")

    emit_resources(ctx, buf, node.get("resources"), f"{path}/resources", ectx)
    emit_bus_overrides(ctx, buf, name, node, ectx)

    buf.pop()
    buf.line("endif")


def emit_top_kconfig(ctx: GenerationContext) -> KconfigBuffer:
    buf = KconfigBuffer()
    buf.line('mainmenu "Hardware Configuration"')
    buf.line("")
    board_file = "Kconfig.board"
    mcu_files = sorted(name for name in ctx.files if name not in {"Kconfig", board_file})
    if mcu_files:
        buf.line('menu "MCU Peripherals"')
        buf.push()
        for file_name in mcu_files:
            buf.line(f'source "{file_name}"')
        buf.pop()
        buf.line("endmenu")
        buf.line("")
    if board_file in ctx.files:
        buf.line(f'source "{board_file}"')
    return buf


# ---------------------------------------------------------------------------
# 字段、资源、类型生成
# ---------------------------------------------------------------------------


def emit_resources(ctx: GenerationContext, buf: KconfigBuffer, resources: Any, base_path: str, ectx: EmitContext) -> None:
    if not isinstance(resources, dict):
        return
    visible_resources = [
        (name, res)
        for name, res in resources.items()
        if isinstance(res, dict) and res.get("presence") != "absent" and should_emit_resource(res)
    ]
    if not visible_resources:
        return
    title = "Resources" if ectx.scope == "device" else f'{strip_suffix(ectx.owner_symbol, "_ENABLE")} Resources'
    buf.line(f'menu "{title}"')
    buf.line("")
    buf.push()
    for resource_name, resource in visible_resources:
        path = f"{base_path}/{resource_name}"
        symbol = ctx.symbol_by_path[path]
        prompt = resource.get("kconfig_prompt") or short_resource_prompt(str(resource_name), ectx.owner_name)
        depends = list(ectx.depends)

        if resource.get("presence") == "optional" and resource.get("configurable") is True:
            enable_symbol = f"{symbol}_ENABLE"
            emit_enable_config(buf, enable_symbol, {"kconfig_prompt": prompt, "default": resource.get("default")}, default_enabled=default_is_enabled(resource.get("default")), depends=depends)
            child_depends = depends + [enable_symbol]
            buf.line("")
        else:
            child_depends = depends

        child_ctx = EmitContext(
            owner_name=ectx.owner_name,
            owner_symbol=ectx.owner_symbol,
            file_name=ectx.file_name,
            path=path,
            depends=child_depends,
            scope="resource",
            device_name=ectx.device_name,
        )
        if resource.get("type"):
            emit_typed_field(ctx, buf, str(resource_name), resource, path, symbol, child_depends)
        emit_field_map(ctx, buf, resource.get("fields"), f"{path}/fields", child_ctx)
        buf.line("")
    buf.pop()
    buf.line("endmenu")


def emit_field_map(ctx: GenerationContext, buf: KconfigBuffer, fields: Any, base_path: str, ectx: EmitContext) -> None:
    if not isinstance(fields, dict):
        return
    for field_name, field in fields.items():
        if not isinstance(field, dict):
            continue
        emit_field(ctx, buf, field_name, field, f"{base_path}/{field_name}", ectx)


def emit_field(ctx: GenerationContext, buf: KconfigBuffer, field_name: str, field: dict[str, Any], path: str, ectx: EmitContext) -> None:
    presence = field.get("presence")
    if presence == "absent":
        return

    depends = list(ectx.depends)
    depends.extend(field.get("depends_on") or [])

    if presence == "conditional" and field.get("condition"):
        cond = condition_to_kconfig(ctx, str(field["condition"]), path)
        if cond:
            depends.append(cond)

    # optional + bool 是常见“开关型字段”，直接用字段自身 config 表示 enable。
    # optional + 非 bool 则先生成 <SYMBOL>_ENABLE，再让具体值依赖这个 enable。
    symbol = ctx.symbol_by_path.get(path)
    if not symbol:
        return

    if presence == "optional" and field.get("type") != "bool" and field.get("configurable") is True:
        enable_symbol = f"{symbol}_ENABLE"
        emit_enable_config(
            buf,
            enable_symbol,
            field,
            default_enabled=default_is_enabled(field.get("default")),
            depends=depends,
        )
        depends = depends + [enable_symbol]
        buf.line("")

    if isinstance(field.get("fields"), dict):
        child_ctx = EmitContext(
            owner_name=ectx.owner_name,
            owner_symbol=ectx.owner_symbol,
            file_name=ectx.file_name,
            path=path,
            depends=depends,
            scope=ectx.scope,
            device_name=ectx.device_name,
        )
        emit_field_map(ctx, buf, field.get("fields"), f"{path}/fields", child_ctx)
        return

    emit_typed_field(ctx, buf, field_name, field, path, symbol, depends)
    buf.line("")


def emit_typed_field(
    ctx: GenerationContext,
    buf: KconfigBuffer,
    field_name: str,
    field: dict[str, Any],
    path: str,
    symbol: str,
    depends: list[str],
) -> None:
    ftype = field.get("type")

    if field.get("configurable") is False:
        emit_fixed_field(buf, field, symbol, depends)
        return

    if field.get("options_free") is True:
        emit_options_free(buf, field, symbol, depends)
    elif ftype == "bool":
        emit_bool(buf, field, symbol, depends)
    elif ftype in {"int", "uint8", "uint16", "uint32"}:
        emit_int(buf, field, symbol, depends)
    elif ftype == "hex":
        emit_hex(buf, field, symbol, depends)
    elif ftype == "string":
        emit_string(buf, field, symbol, depends)
    elif ftype == "enum":
        emit_enum_choice(buf, field, symbol, depends)
    elif ftype == "float":
        emit_float(buf, field, symbol, depends)
    elif ftype == "pin":
        emit_pin(ctx, buf, field, path, symbol, depends)
    else:
        # 未知类型理论上已被校验器拦截。这里生成注释，避免输出非法 Kconfig。
        buf.line(f"# Unsupported field type for {symbol}: {ftype}")


def emit_bool(buf: KconfigBuffer, field: dict[str, Any], symbol: str, depends: list[str]) -> None:
    buf.line(f"config {symbol}")
    buf.push()
    buf.line(f'bool "{prompt_of(field, symbol)}"')
    buf.line(f"default {bool_to_kconfig(field.get('default'))}")
    emit_depends(buf, depends)
    emit_help(buf, field)
    buf.pop()


def emit_int(buf: KconfigBuffer, field: dict[str, Any], symbol: str, depends: list[str]) -> None:
    buf.line(f"config {symbol}")
    buf.push()
    buf.line(f'int "{prompt_of(field, symbol)}"')
    buf.line(f"default {int(field.get('default', 0))}")
    rng = effective_int_range(field)
    if rng:
        buf.line(f"range {rng[0]} {rng[1]}")
    emit_depends(buf, depends)
    emit_help(buf, field)
    buf.pop()


def emit_hex(buf: KconfigBuffer, field: dict[str, Any], symbol: str, depends: list[str]) -> None:
    buf.line(f"config {symbol}")
    buf.push()
    buf.line(f'hex "{prompt_of(field, symbol)}"')
    buf.line(f"default {hex_literal(field.get('default', 0))}")
    rng = field.get("range")
    if isinstance(rng, list) and len(rng) == 2:
        buf.line(f"range {hex_literal(rng[0])} {hex_literal(rng[1])}")
    emit_depends(buf, depends)
    emit_help(buf, field)
    buf.pop()


def emit_string(buf: KconfigBuffer, field: dict[str, Any], symbol: str, depends: list[str]) -> None:
    buf.line(f"config {symbol}")
    buf.push()
    buf.line(f'string "{prompt_of(field, symbol)}"')
    buf.line(f'default "{escape_kconfig_string(field.get("default") or "")}"')
    emit_depends(buf, depends)
    emit_help(buf, field)
    buf.pop()


def emit_enum_choice(buf: KconfigBuffer, field: dict[str, Any], symbol: str, depends: list[str]) -> None:
    options = field.get("options") or []
    if not isinstance(options, list):
        buf.line(f"# Invalid enum options for {symbol}")
        return

    default_option = field.get("default")
    default_symbol = enum_option_symbol(symbol, default_option)

    buf.line("choice")
    buf.push()
    buf.line(f'prompt "{prompt_of(field, symbol)}"')
    buf.line(f"default {default_symbol}")
    emit_depends(buf, depends)
    emit_help(buf, field)
    buf.pop()
    buf.line("")

    for option in options:
        opt_symbol = enum_option_symbol(symbol, option)
        buf.line(f"config {opt_symbol}")
        buf.push()
        buf.line(f'bool "{escape_kconfig_string(str(option))}"')
        buf.pop()
        buf.line("")

    buf.line("endchoice")


def emit_float(buf: KconfigBuffer, field: dict[str, Any], symbol: str, depends: list[str]) -> None:
    default = int(round(float(field.get("default", 0.0)) * 1000))
    buf.line("# float stored as integer x1000")
    buf.line(f"config {symbol}")
    buf.push()
    unit = f" ({field.get('unit')} x1000)" if field.get("unit") else " (x1000)"
    buf.line(f'int "{prompt_of(field, symbol)}{unit}"')
    buf.line(f"default {default}")
    rng = field.get("range")
    if isinstance(rng, list) and len(rng) == 2:
        buf.line(f"range {int(round(float(rng[0]) * 1000))} {int(round(float(rng[1]) * 1000))}")
    emit_depends(buf, depends)
    emit_help(buf, field)
    buf.pop()


def emit_pin(ctx: GenerationContext, buf: KconfigBuffer, field: dict[str, Any], path: str, symbol: str, depends: list[str]) -> None:
    default = field.get("default") if isinstance(field.get("default"), dict) else {}
    port_symbol = ctx.symbol_by_path[f"{path}/port"]
    pin_symbol = ctx.symbol_by_path[f"{path}/pin"]
    af_symbol = ctx.symbol_by_path[f"{path}/af"]
    help_text = field.get("description") or field.get("kconfig_help")

    buf.line(f"config {port_symbol}")
    buf.push()
    buf.line('string "Port"')
    buf.line(f'default "{escape_kconfig_string(str(default.get("port", "")))}"')
    emit_depends(buf, depends)
    emit_inline_help(buf, help_text)
    buf.pop()
    buf.line("")

    buf.line(f"config {pin_symbol}")
    buf.push()
    buf.line('int "Number"')
    buf.line(f"default {int(default.get('number', 0) or 0)}")
    buf.line("range 0 15")
    emit_depends(buf, depends)
    emit_inline_help(buf, help_text)
    buf.pop()
    buf.line("")

    buf.line(f"config {af_symbol}")
    buf.push()
    buf.line('string "Alternate function"')
    buf.line(f'default "{escape_kconfig_string(str(default.get("af") or ""))}"')
    emit_depends(buf, depends)
    emit_inline_help(buf, help_text)
    buf.pop()


def emit_options_free(buf: KconfigBuffer, field: dict[str, Any], symbol: str, depends: list[str]) -> None:
    # options_free 表示不生成 choice。若有 range，则退化为 int；否则退化为 string。
    if field.get("range"):
        emit_int(buf, {**field, "type": "int"}, symbol, depends)
    else:
        emit_string(buf, {**field, "type": "string"}, symbol, depends)


def emit_fixed_field(buf: KconfigBuffer, field: dict[str, Any], symbol: str, depends: list[str]) -> None:
    ftype = field.get("type")
    default = field.get("default")

    if ftype == "bool" and default is True:
        # 隐藏 bool config 可以作为其他 Kconfig 条目的依赖目标。
        buf.line(f"config {symbol}")
        buf.push()
        buf.line("bool")
        buf.line("default y")
        emit_depends(buf, depends)
        buf.pop()
    elif ftype == "enum" and isinstance(field.get("options"), list):
        index = field["options"].index(default) if default in field["options"] else 0
        buf.line(f"config {symbol}")
        buf.push()
        buf.line("int")
        buf.line(f"default {index}")
        emit_depends(buf, depends)
        buf.pop()
        buf.line(f"# Fixed: {default}  options: {field.get('options')}")
    elif ftype == "pin":
        if isinstance(default, dict):
            buf.line(f"# {symbol}_PORT = {default.get('port', '')}")
            buf.line(f"# {symbol}_PIN  = {default.get('number', '')}")
            buf.line(f"# {symbol}_AF   = {default.get('af') or ''}")
        else:
            buf.line(f"# {symbol} pin is not bound")
    else:
        buf.line(f"# {symbol} = {default}")


def emit_enable_config(
    buf: KconfigBuffer,
    symbol: str,
    node: dict[str, Any],
    *,
    default_enabled: bool,
    depends: list[str] | None = None,
    selects: list[str] | None = None,
) -> None:
    buf.line(f"config {symbol}")
    buf.push()
    buf.line(f'bool "{prompt_of(node, symbol)}"')
    for sel in selects or []:
        buf.line(f"select {sel}")
    buf.line(f"default {'y' if default_enabled else 'n'}")
    emit_depends(buf, depends or [])
    emit_help(buf, node)
    buf.pop()


def emit_bus_overrides(ctx: GenerationContext, buf: KconfigBuffer, device_name: str, device: dict[str, Any], ectx: EmitContext) -> None:
    pref = get_peripheral_ref(device)
    if not isinstance(pref, dict) or not isinstance(pref.get("fields"), dict):
        return

    base_path = f"/devices/{device_name}/bus_binding/peripheral_ref/fields"
    original_prefix = strip_suffix(str(pref.get("kconfig_symbol") or ""), "_ENABLE")
    original_field_symbols = find_original_peripheral_field_symbols(ctx, pref)
    override_names = device_override_names(device)
    if not override_names:
        return
    override_ctx = EmitContext(
        owner_name=device_name,
        owner_symbol=ectx.owner_symbol,
        file_name="Kconfig.board",
        path=f"/devices/{device_name}/bus_binding/peripheral_ref",
        depends=[ectx.owner_symbol],
        scope="override",
        device_name=device_name,
    )

    buf.line('menu "Bus Overrides"')
    buf.line("")
    buf.push()
    for field_name, field in pref["fields"].items():
        if str(field_name) not in override_names:
            continue
        if not isinstance(field, dict) or field.get("presence") == "absent":
            continue
        # 只生成真正带 board override 命名空间的条目。若没有在 symbol 表里，
        # 说明该字段不需要作为板级 override 暴露。
        path = f"{base_path}/{field_name}"
        symbol = ctx.symbol_by_path.get(path)
        if not symbol:
            continue
        original_symbol = original_field_symbols.get(str(field_name)) or field.get("__original_kconfig_symbol") or f"{original_prefix}_{str(field_name).upper()}"
        emit_typed_field(ctx, buf, str(field_name), field, path, symbol, [ectx.owner_symbol])
        buf.line(f"# Overrides {original_symbol} when {ectx.owner_symbol} is enabled")
        buf.line("")
    buf.pop()
    buf.line("endmenu")


# ---------------------------------------------------------------------------
# condition / bus_binding / 工具函数
# ---------------------------------------------------------------------------


def condition_to_kconfig(ctx: GenerationContext, expr: str, current_path: str) -> str:
    """把 condition 表达式转成 Kconfig depends on 表达式。

    这里实现一个保守转换：
    - `@FOO` 变成 `FOO`
    - `field.default == true` 变成 `FIELD_SYMBOL`
    - `field.default == false` 变成 `!FIELD_SYMBOL`
    - enum 等比较保留为 `FIELD_SYMBOL == literal`

    更复杂的静态求值可以后续在这里增强。
    """

    def replace_global(match: re.Match[str]) -> str:
        return match.group(1)

    out = re.sub(r"@([A-Z][A-Z0-9_]*)", replace_global, expr)

    # 常见条件形式：xxx.default == true / xxx.default != disabled。
    # 对 enum 字段，将比较改写成 choice 子符号判断，Kconfig 更自然：
    #   hardware_flow_control.default != disabled
    #   -> !STM32F4_UART1_HW_FLOW_CTRL_DISABLED
    comp_re = re.compile(r"\b([a-z][a-z0-9_]*)\.default\s*(==|!=)\s*([A-Za-z0-9_./\"'-]+)")

    def replace_comparison(match: re.Match[str]) -> str:
        field_name, op, raw_value = match.groups()
        raw_value = raw_value.strip("\"'")
        symbol = resolve_sibling_symbol(ctx, current_path, field_name)
        node = resolve_sibling_node(ctx, current_path, field_name)
        if not symbol:
            return match.group(0)
        if raw_value in {"true", "y"}:
            return symbol if op == "==" else f"!{symbol}"
        if raw_value in {"false", "n"}:
            return f"!{symbol}" if op == "==" else symbol
        if isinstance(node, dict) and node.get("type") == "enum":
            opt_symbol = enum_option_symbol(symbol, raw_value)
            return opt_symbol if op == "==" else f"!{opt_symbol}"
        if re.fullmatch(r"(?:0[xX][0-9A-Fa-f]+|[0-9]+)", raw_value):
            return f"{symbol} {op} {raw_value}"
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", raw_value):
            # 全大写字面量按“另一个 Kconfig 符号”处理，其余都是字符串字面量，
            # 必须重新加引号，否则 `== drv_gps` 会让整个 Kconfig 文件无法解析。
            return f"{symbol} {op} {raw_value}"
        escaped = raw_value.replace("\\", "\\\\").replace('"', '\\"')
        return f'{symbol} {op} "{escaped}"'

    out = comp_re.sub(replace_comparison, out)

    field_ref_re = re.compile(r"\b([a-z][a-z0-9_]*)\.default\b")

    def replace_field(match: re.Match[str]) -> str:
        field_name = match.group(1)
        symbol = resolve_sibling_symbol(ctx, current_path, field_name)
        return symbol or field_name.upper()

    out = field_ref_re.sub(replace_field, out)
    out = out.replace("&&", "&&").replace("||", "||")
    out = re.sub(r"\btrue\b", "y", out)
    out = re.sub(r"\bfalse\b", "n", out)
    return out


def resolve_sibling_symbol(ctx: GenerationContext, current_path: str, field_name: str) -> str | None:
    parts = current_path.strip("/").split("/")
    for index in range(len(parts), 0, -1):
        candidate_base = "/" + "/".join(parts[:index])
        if candidate_base.endswith("/fields"):
            candidate = f"{candidate_base}/{field_name}"
            if candidate in ctx.symbol_by_path:
                return ctx.symbol_by_path[candidate]
    # 兜底：找同名字段的最后一个符号。
    suffix = f"/{field_name}"
    for path, symbol in ctx.symbol_by_path.items():
        if path.endswith(suffix):
            return symbol
    return None


def resolve_sibling_node(ctx: GenerationContext, current_path: str, field_name: str) -> dict[str, Any] | None:
    parts = current_path.strip("/").split("/")
    for index in range(len(parts), 0, -1):
        candidate_base = "/" + "/".join(parts[:index])
        if candidate_base.endswith("/fields"):
            candidate = f"{candidate_base}/{field_name}"
            node = ctx.node_by_path.get(candidate)
            if isinstance(node, dict):
                return node
    suffix = f"/{field_name}"
    for path, node in ctx.node_by_path.items():
        if path.endswith(suffix) and isinstance(node, dict):
            return node
    return None


def collect_device_selects(ctx: GenerationContext, device: dict[str, Any]) -> list[str]:
    pref = get_peripheral_ref(device)
    if not isinstance(pref, dict):
        return []
    # YAML转Kconfig规范 §8.1：select 目标按被引用外设的路径查符号表，这样外设
    # 没有显式写 kconfig_symbol 时也能拿到推导出的 ENABLE 符号。
    source = pref.get("__ref_source")
    if isinstance(source, str) and source:
        symbol = ctx.symbol_by_path.get(source)
        if isinstance(symbol, str) and symbol:
            return [sanitize_symbol(symbol)]
    symbol = pref.get("kconfig_symbol")
    if isinstance(symbol, str) and symbol:
        return [sanitize_symbol(symbol)]
    return []


def get_peripheral_ref(device: dict[str, Any]) -> dict[str, Any] | None:
    bus_binding = device.get("bus_binding")
    if isinstance(bus_binding, dict) and isinstance(bus_binding.get("peripheral_ref"), dict):
        return bus_binding["peripheral_ref"]
    return None


def device_override_names(device: dict[str, Any]) -> set[str]:
    """板级设备在 bus_binding 上显式 $override 过的字段名集合。

    直接跑 yaml_to_kconfig 时由 collect_raw_override_fields 从原始 YAML 收集；
    --from-resolved 拿不到原始 YAML，就退回 validator 展开 $override 时留在
    树上的标记。
    """

    names = device.get("__override_fields")
    if not names:
        pref = get_peripheral_ref(device)
        names = pref.get("__board_override_fields") if isinstance(pref, dict) else None
    return {str(name) for name in names or []}


def should_emit_resource(resource: dict[str, Any]) -> bool:
    """判断资源是否值得展示到 menuconfig。

    模板里继承来的 pwr_pin/rst_pin/irq_pin 往往是 optional + default:null，
    对具体设备来说只是“可扩展占位”。如果全部展开，menuconfig 会出现大量
    空的 PWR/RST/IRQ 配置，用户体验很差。只有具备实际默认值、子字段或
    always 存在的资源才展示。
    """

    if isinstance(resource.get("fields"), dict) and resource["fields"]:
        return True
    if resource.get("presence") == "always":
        return True
    default = resource.get("default")
    if isinstance(default, dict) and default:
        return True
    if default not in (None, "disabled"):
        return True
    return False


def short_resource_prompt(resource_name: str, owner_name: str) -> str:
    labels = {
        "pwr_pin": "Power control pin",
        "rst_pin": "Reset pin",
        "irq_pin": "Interrupt pin",
        "gpio_pin": "GPIO pin",
        "cs_pin": "Chip select pin",
        "dc_pin": "Data/command pin",
        "analog_pin": "Analog input pin",
    }
    return labels.get(resource_name, f"Enable {resource_name.upper()} for {owner_name}")


def find_original_peripheral_field_symbols(ctx: GenerationContext, pref: dict[str, Any]) -> dict[str, str]:
    """根据展开后的 peripheral_ref 找到全局外设字段符号。

    board override 字段可能显式写了 BOARD_* kconfig_symbol，展开后会覆盖掉
    原字段符号。为了生成准确的 `# Overrides STM32F4_...` 注释，需要从
    全局 /peripherals/<name>/fields 里找同一个外设的原始字段符号。
    """

    peripheral_symbol = pref.get("kconfig_symbol")
    if not isinstance(peripheral_symbol, str):
        return {}
    out: dict[str, str] = {}
    for path, symbol in ctx.symbol_by_path.items():
        if not path.startswith("/peripherals/") or "/fields/" not in path:
            continue
        node = ctx.node_by_path.get(path)
        # 只取属于当前 peripheral enable 符号前缀的字段，避免 uart1/uart2 混淆。
        expected_prefix = strip_suffix(peripheral_symbol, "_ENABLE")
        if symbol.startswith(expected_prefix + "_") and isinstance(node, dict):
            out[path.rsplit("/", 1)[-1]] = symbol
    return out


def infer_bus_name(peripheral_node: dict[str, Any]) -> str:
    kind = kind_of(peripheral_node)
    if kind:
        return kind
    symbol = str(peripheral_node.get("kconfig_symbol") or "BUS")
    match = re.search(r"_(UART|USART|SPI|I2C|CAN|ADC|TIM|TIMER)[0-9]*_", f"_{symbol}_")
    return match.group(1).lower() if match else "bus"


def emit_depends(buf: KconfigBuffer, depends: list[str]) -> None:
    expr = normalize_depends(depends)
    if expr:
        buf.line(f"depends on {expr}")


def normalize_depends(depends: list[str]) -> str:
    clean: list[str] = []
    for dep in depends:
        if not dep:
            continue
        dep = str(dep).strip()
        if dep and dep not in clean:
            clean.append(dep)
    return " && ".join(clean)


def emit_help(buf: KconfigBuffer, node: dict[str, Any]) -> None:
    help_text = node.get("kconfig_help") or node.get("description")
    emit_inline_help(buf, help_text)


def emit_inline_help(buf: KconfigBuffer, help_text: Any) -> None:
    if not help_text:
        return
    buf.line("help")
    buf.push()
    for line in str(help_text).strip().splitlines():
        buf.line(line.strip())
    buf.pop()


def prompt_of(node: dict[str, Any], fallback_symbol: str) -> str:
    prompt = node.get("kconfig_prompt") or node.get("description")
    if prompt:
        return escape_kconfig_string(short_prompt(str(prompt), fallback_symbol))
    return humanize_symbol(fallback_symbol)


def short_prompt(prompt: str, fallback_symbol: str, max_len: int = 48) -> str:
    """缩短 menuconfig 中的一行 prompt。

    ncurses menuconfig 对中英文混排和长 prompt 很敏感，过长会造成截图里那种
    文本错位。详细说明应放 help，prompt 只保留短标签。
    """

    text = " ".join(prompt.strip().split())
    if len(text) <= max_len:
        return text
    # 优先取括号、逗号之前的短名称。
    for sep in ("（", "(", "，", ",", "。", "."):
        if sep in text and len(text.split(sep, 1)[0]) >= 2:
            text = text.split(sep, 1)[0]
            break
    if len(text) > max_len:
        text = humanize_symbol(fallback_symbol)
    return text


def pin_prompt_base(field: dict[str, Any], symbol: str) -> str:
    prompt = field.get("kconfig_prompt") or field.get("description")
    if prompt:
        text = short_prompt(str(prompt), symbol, max_len=28)
    else:
        text = humanize_symbol(symbol)
    # 去掉末尾常见“引脚/pin”重复词，后面会追加 port/number/AF。
    for suffix in (" 引脚", "引脚", " pin", " Pin"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    return escape_kconfig_string(text)


def kind_of(node: dict[str, Any]) -> str:
    meta = node.get("meta")
    if isinstance(meta, dict) and meta.get("kind"):
        return str(meta["kind"]).lower()
    return "misc"


def file_for_kind(node: dict[str, Any]) -> str:
    return f"Kconfig.{kind_of(node)}"


def default_is_enabled(value: Any) -> bool:
    return value is True or str(value).lower() in {"enabled", "enable", "y", "yes", "true", "1"}


def bool_to_kconfig(value: Any) -> str:
    return "y" if value is True else "n"


def effective_int_range(field: dict[str, Any]) -> tuple[int, int] | None:
    ftype = field.get("type")
    type_ranges = {
        "uint8": (0, 255),
        "uint16": (0, 65535),
        "uint32": (0, 4294967295),
    }
    rng = type_ranges.get(str(ftype))
    yaml_range = field.get("range")
    if isinstance(yaml_range, list) and len(yaml_range) == 2:
        yrng = (int(yaml_range[0]), int(yaml_range[1]))
        if rng:
            return (max(rng[0], yrng[0]), min(rng[1], yrng[1]))
        return yrng
    options = field.get("options")
    if isinstance(options, list) and options and all(isinstance(v, int) and not isinstance(v, bool) for v in options):
        opt_rng = (min(options), max(options))
        if rng:
            return (max(rng[0], opt_rng[0]), min(rng[1], opt_rng[1]))
        return opt_rng
    return rng


def enum_option_symbol(field_symbol: str, option: Any) -> str:
    return sanitize_symbol(f"{field_symbol}_{option_to_symbol(option)}")


def option_to_symbol(value: Any) -> str:
    text = str(value).upper()
    text = re.sub(r"[^A-Z0-9_]", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    if not text:
        text = "EMPTY"
    if text[0].isdigit():
        text = f"V_{text}"
    return text


def sanitize_symbol(symbol: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_]", "_", str(symbol)).upper()
    text = re.sub(r"_+", "_", text).strip("_")
    if not text:
        text = "SYMBOL"
    if text[0].isdigit():
        text = f"V_{text}"
    if not KCONFIG_SYMBOL_RE.match(text):
        raise ValueError(f"Invalid Kconfig symbol: {symbol}")
    return text


def strip_suffix(text: str, suffix: str) -> str:
    return text[: -len(suffix)] if text.endswith(suffix) else text


def escape_kconfig_string(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def humanize_symbol(symbol: str) -> str:
    text = strip_suffix(symbol, "_ENABLE")
    text = text.replace("_", " ").title()
    return escape_kconfig_string(text)


def hex_literal(value: Any) -> str:
    if isinstance(value, int):
        return hex(value)
    return str(value)


def write_output_files(ctx: GenerationContext) -> None:
    ctx.output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    unchanged: list[Path] = []

    for file_name, content in ctx.files.items():
        path = ctx.output_dir / file_name
        old = path.read_text(encoding="utf-8") if path.exists() else None
        if old == content:
            unchanged.append(path)
        else:
            path.write_text(content, encoding="utf-8")
            written.append(path)

    map_path = ctx.output_dir / "hw_kconfig_map.json"
    map_content = json.dumps(ctx.symbol_map, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    old_map = map_path.read_text(encoding="utf-8") if map_path.exists() else None
    if old_map == map_content:
        unchanged.append(map_path)
    else:
        map_path.write_text(map_content, encoding="utf-8")
        written.append(map_path)

    ctx.files_written = written
    ctx.files_unchanged = unchanged


# ---------------------------------------------------------------------------
# CLI：从 YAML 文件开始，复用 yaml_validator 完成 Phase 0~5
# ---------------------------------------------------------------------------


def load_resolved_from_yaml(files: list[Path], *, strict: bool = False) -> dict[str, Any]:
    if HardwareYamlValidator is None or merge_resolved_roots is None:
        raise RuntimeError("Cannot import yaml_validator.py; put yaml_to_kconfig.py beside yaml_validator.py.")

    all_files = expand_entry_files(files)
    validator = HardwareYamlValidator(all_files, strict=strict)
    report = validator.validate()
    if report.errors:
        for diag in report.errors:
            print(diag.format(), file=sys.stderr)
        raise SystemExit(1)

    # 把原始 $override 字段名记录下来。Phase 0~5 展开后，peripheral_ref
    # 里会变成完整外设节点；如果不记录原始 override 列表，生成器无法区分
    # 哪些字段是真正需要生成 BOARD_* override 条目的。
    override_fields = collect_raw_override_fields(all_files)

    for root in validator.resolved_roots.values():
        if isinstance(root, dict):
            attach_override_field_metadata(root, override_fields)

    # 通常传一个入口文件即可，例如 boards.yaml。若 board.meta.mcu_ref 存在，
    # expand_entry_files 会自动把 MCU 外设文件加入，这样同时生成外设 Kconfig。
    # 多个入口文件时合并顶层 sections，后者同名键覆盖前者。
    return merge_resolved_roots(validator.resolved_roots)


def collect_raw_override_fields(files: list[Path]) -> dict[str, dict[str, Any]]:
    """从原始 YAML 中收集每个设备声明过的 $override 字段名。"""

    out: dict[str, dict[str, Any]] = {}
    for file in files:
        try:
            root = yaml.load(file.read_text(encoding="utf-8"), Loader=HardwareYamlLoader)
        except Exception:
            continue
        devices = root.get("devices") if isinstance(root, dict) else None
        if not isinstance(devices, dict):
            continue
        for device_name, device in devices.items():
            if not isinstance(device, dict):
                continue
            pref = get_peripheral_ref(device)
            override = pref.get("$override") if isinstance(pref, dict) else None
            if isinstance(override, dict):
                out[str(device_name)] = {
                    str(name): value if isinstance(value, dict) else {}
                    for name, value in override.items()
                }
    return out


def attach_override_field_metadata(root: dict[str, Any], override_fields: dict[str, dict[str, Any]]) -> None:
    devices = root.get("devices")
    if not isinstance(devices, dict):
        return
    for device_name, overrides in override_fields.items():
        device = devices.get(device_name)
        if not isinstance(device, dict):
            continue
        device["__override_fields"] = list(overrides.keys())
        pref = get_peripheral_ref(device)
        fields = pref.get("fields") if isinstance(pref, dict) else None
        if not isinstance(fields, dict):
            continue
        for field_name, override_node in overrides.items():
            field = fields.get(field_name)
            if not isinstance(field, dict) or not isinstance(override_node, dict):
                continue
            field["__original_kconfig_symbol"] = field.get("kconfig_symbol")
            if override_node.get("kconfig_symbol"):
                field["__override_kconfig_symbol"] = override_node["kconfig_symbol"]


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate Kconfig files from resolved hardware YAML.")
    parser.add_argument("files", nargs="+", help="YAML entry files, usually boards.yaml or stm32f407.yaml.")
    parser.add_argument("-o", "--output-dir", default="kconfig_out", help="Directory to write Kconfig files.")
    parser.add_argument("--strict", action="store_true", help="Run yaml_validator in strict mode before generation.")
    parser.add_argument("--from-resolved", action="store_true", help="Input file is already a resolved YAML tree; skip validator.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    files = [Path(p).resolve() for p in args.files]

    if args.from_resolved:
        if len(files) != 1:
            print("--from-resolved expects exactly one YAML file.", file=sys.stderr)
            return 1
        resolved = yaml.safe_load(files[0].read_text(encoding="utf-8"))
    else:
        resolved = load_resolved_from_yaml(files, strict=args.strict)

    result = generate_kconfig(resolved, Path(args.output_dir))

    print(f"Generated Kconfig files in {Path(args.output_dir).resolve()}")
    print(f"Written: {len(result.files_written)}, unchanged: {len(result.files_unchanged)}")
    for path in result.files_written:
        print(f"  write {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
