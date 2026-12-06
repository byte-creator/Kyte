#!/usr/bin/env python3
"""
硬件描述 YAML 前置校验器。

这份代码对应两份规范：
  - docs/yaml-format.md
  - docs/yaml-validation.md

校验器按三个阶段工作：
  1. Raw      ：只看原始 YAML，检查文件结构、字段形态、局部类型。
  2. Link     ：检查 $extends / $ref 指向的文件和 YAML 路径是否存在。
  3. Resolved ：按解析器语义展开继承和引用，再检查最终能否生成 Kconfig。

注意：
  Raw 阶段不能把“子类覆写字段”当成完整字段强制校验，因为子类字段经常
  只写 default / options / kconfig_symbol，其他内容要从父类继承。
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Iterable

from mcu_cpu import CpuConfig, CpuConfigError, parse_cpu

if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover - exercised only without deps.
    print(
        "Missing dependency: PyYAML. Install it with "
        "`python -m pip install PyYAML`.",
        file=sys.stderr,
    )
    raise


# PyYAML 默认采用 YAML 1.1 的布尔解析规则，会把 off/on/yes/no 解析成
# False/True。这对硬件配置里的 enum 很危险，例如：
#   options: [off, x2, x4]
# 会变成 [False, "x2", "x4"]。
# 这里改成 YAML 1.2 风格：只有 true/false 会被解析成布尔值。
class HardwareYamlLoader(yaml.SafeLoader):
    pass


# 赋一个全新 dict 而不是就地改写：直接 `HardwareYamlLoader.yaml_implicit_resolvers[k] = ...`
# 改的是父类 SafeLoader 的那一张表，会让整个进程的 yaml.safe_load 失去 bool 解析。
HardwareYamlLoader.yaml_implicit_resolvers = {
    first_char: [
        (tag, regexp)
        for tag, regexp in resolvers
        if tag != "tag:yaml.org,2002:bool"
    ]
    for first_char, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}

HardwareYamlLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|false|True|False|TRUE|FALSE)$"),
    list("tTfF"),
)

ALLOWED_FILE_TYPES = {
    "peripheral_types",
    "board_device_types",
    "mcu_peripherals",
    "cpu_preset",
    "board",
    "standalone",
}
ALLOWED_TOP_KEYS = {"$type", "meta", "templates", "peripherals", "devices"}
ALLOWED_PRESENCE = {"always", "optional", "conditional", "absent"}
ALLOWED_TYPES = {
    "bool",
    "int",
    "hex",
    "string",
    "enum",
    "uint8",
    "uint16",
    "uint32",
    "float",
    "pin",
    "ref",
}
ALLOWED_FIELD_KEYS = {
    "presence",
    "configurable",
    "default",
    "type",
    "options",
    "options_add",
    "options_replace",
    "options_free",
    "range",
    "condition",
    "kconfig_symbol",
    "kconfig_prompt",
    "kconfig_help",
    "depends_on",
    "description",
    "unit",
    "meta",
    "fields",
    "resources",
    "bus_binding",
    "$extends",
    "$ref",
    "$override",
    "$strict",
    "$replace",
    "$merge",
    "$force_absent",
    "$resurrect",
}
CONTROL_KEYS = {
    "$extends",
    "$ref",
    "$override",
    "$strict",
    "$replace",
    "$merge",
    "$force_absent",
    "$resurrect",
}
EXPANSION_MARKERS = {"$extends", "$ref", "$override", "$strict", "$replace", "$merge"}
KCONFIG_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
LOWER_SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
PERIPHERAL_NAME_RE = re.compile(r"^[a-z][a-z0-9]*[0-9]$")


@dataclass
class Diagnostic:
    level: str
    code: str
    message: str
    file: str
    path: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "level": self.level,
            "code": self.code,
            "message": self.message,
            "file": self.file,
            "path": self.path,
        }

    def format(self) -> str:
        location = self.file
        if self.path:
            location = f"{location}:{self.path}"
        return f"{self.level} {self.code} {location}: {self.message}"


@dataclass
class ValidationReport:
    diagnostics: list[Diagnostic] = field(default_factory=list)

    def error(self, code: str, message: str, file: Path | str, path: str = "") -> None:
        self.diagnostics.append(Diagnostic("Error", code, message, str(file), path))

    def warning(self, code: str, message: str, file: Path | str, path: str = "") -> None:
        self.diagnostics.append(Diagnostic("Warning", code, message, str(file), path))

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.level == "Error"]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.level == "Warning"]

    def extend(self, other: "ValidationReport") -> None:
        self.diagnostics.extend(other.diagnostics)


class ValidationFailure(Exception):
    """Internal control-flow exception for impossible expansion steps."""


@dataclass(frozen=True)
class RefTarget:
    file: Path
    yaml_path: str

    def key(self) -> tuple[str, str]:
        return str(self.file), self.yaml_path


class FileCache:
    def __init__(self, report: ValidationReport) -> None:
        self.report = report
        self.data: dict[Path, Any] = {}
        self.raw_text: dict[Path, str] = {}

    def load(self, file: Path | str, requester: str = "") -> Any:
        path = Path(file).resolve()
        if path in self.data:
            return self.data[path]
        try:
            text = path.read_text(encoding="utf-8")
            self.raw_text[path] = text
        except OSError as exc:
            self.report.error(
                "F001",
                f"YAML file {path} cannot be read: {exc}.",
                path,
                requester,
            )
            self.data[path] = None
            return None
        try:
            obj = yaml.load(text, Loader=HardwareYamlLoader)
        except yaml.composer.ComposerError as exc:
            self.report.error(
                "F011",
                f"YAML anchor in {path} cannot be resolved across files; use $ref instead. {exc}",
                path,
                requester,
            )
            self.data[path] = None
            return None
        except yaml.YAMLError as exc:
            self.report.error("F001", f"YAML file {path} cannot be parsed: {exc}.", path)
            self.data[path] = None
            return None
        if not isinstance(obj, dict):
            self.report.error("F001", f"YAML root of {path} must be a mapping object.", path)
        self.data[path] = obj
        return obj

    def get_node(self, target: RefTarget) -> Any:
        root = self.load(target.file)
        if root is None:
            raise ValidationFailure(f"Cannot load {target.file}")
        return get_by_yaml_path(root, target.yaml_path)


def is_mapping(value: Any) -> bool:
    return isinstance(value, dict)


def yaml_path_join(base: str, key: Any) -> str:
    part = str(key).replace("~", "~0").replace("/", "~1")
    return f"{base}/{part}" if base else f"/{part}"


def split_yaml_path(path: str) -> list[str]:
    if not path.startswith("/"):
        raise KeyError(path)
    if path == "/":
        return []
    parts = []
    for part in path[1:].split("/"):
        parts.append(part.replace("~1", "/").replace("~0", "~"))
    return parts


def get_by_yaml_path(root: Any, path: str) -> Any:
    cur = root
    for part in split_yaml_path(path):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise KeyError(path)
    return cur


def normalize_ref(
        raw: str,
        current_file: Path,
        *,
        allow_same_file: bool = True,
        file_aliases: dict[str, str] | None = None,
) -> RefTarget:
    """把 `$ref` / `$extends` 字符串转换成规范化后的文件路径和 YAML 路径。

    规范要求使用相对路径。但你当前样例里有两个很常见的工程组织变体：
      - 文档里叫 board_device_types.yaml，实际文件叫 devices_types.yaml
      - 示例路径写 ../../common/peripheral_types.yaml，实际当前目录有 peripheral_types.yaml

    这里先严格按原路径解析；如果文件不存在，再尝试“同目录同名”和别名兜底。
    这样不会放松 YAML 语义，只是让校验器适配你当前单目录样例工程。
    """
    if "#" not in raw:
        raise ValueError(raw)
    file_part, yaml_part = raw.split("#", 1)
    if not yaml_part.startswith("/"):
        raise ValueError(raw)
    if file_part == "":
        if not allow_same_file:
            raise ValueError(raw)
        target_file = current_file.resolve()
    else:
        relative_path = PureWindowsPath(file_part)
        if relative_path.anchor:
            raise ValueError(raw)
        target_file = (current_file.parent / relative_path.as_posix()).resolve()
        if relative_path.name and not target_file.exists():
            basename = relative_path.name
            alias_name = (file_aliases or {}).get(basename, basename)
            same_dir_candidate = (current_file.parent / alias_name).resolve()
            if same_dir_candidate.exists():
                target_file = same_dir_candidate
            else:
                sibling_candidate = (current_file.parent / basename).resolve()
                if sibling_candidate.exists():
                    target_file = sibling_candidate
    return RefTarget(target_file, yaml_part)


def iter_dict_nodes(root: Any, path: str = "") -> Iterable[tuple[str, dict[str, Any]]]:
    if isinstance(root, dict):
        yield path, root
        for key, value in root.items():
            yield from iter_dict_nodes(value, yaml_path_join(path, key))
    elif isinstance(root, list):
        for index, value in enumerate(root):
            yield from iter_dict_nodes(value, yaml_path_join(path, index))


def path_has_key(path: str, key: str) -> bool:
    return f"/{key}" in path.split("/") or path.endswith(f"/{key}")


class HardwareYamlValidator:
    def __init__(self, entry_files: list[Path], *, strict: bool = False) -> None:
        self.entry_files = [Path(p).resolve() for p in entry_files]
        # 默认采用“工程友好模式”：能明确推导出用户意图的写法给 Warning，
        # 不阻断后续 Kconfig 生成。--strict 会切回前置校验规范的严格 Error。
        self.strict = strict
        self.report = ValidationReport()
        self.cache = FileCache(self.report)
        self.raw_validated: set[Path] = set()
        self.extends_resolved: dict[tuple[str, str], Any] = {}
        self.ref_resolved: dict[tuple[str, str], Any] = {}
        self.presence_transitions: list[tuple[Path, str, str | None, str | None, dict[str, Any]]] = []
        self.resolved_roots: dict[str, Any] = {}
        self.unresolved_paths: set[tuple[str, str]] = set()
        self.file_aliases = {
            "board_device_types.yaml": "devices_types.yaml",
        }

    def validate(self) -> ValidationReport:
        for file in self.entry_files:
            self.cache.load(file)
        self._validate_raw_all_reachable()
        self._validate_link_graphs()
        first_cpu: tuple[Path, CpuConfig] | None = None
        for file in self.entry_files:
            root = self._resolve_file(file)
            self.resolved_roots[str(file)] = root
            self._validate_resolved_file(file, root)
            if not isinstance(root, dict):
                continue
            cpu = self._validate_resolved_cpu(file, root)
            if cpu is None or root.get("$type") == "cpu_preset":
                continue
            if first_cpu is None:
                first_cpu = (file, cpu)
            elif cpu != first_cpu[1]:
                self.report.error("F013", f"CPU configuration conflicts with {first_cpu[0]}.", file, "/meta/cpu")
        return self.report

    def _validate_raw_all_reachable(self) -> None:
        queue = list(self.entry_files)
        while queue:
            file = queue.pop(0).resolve()
            if file in self.raw_validated:
                continue
            root = self.cache.load(file)
            self.raw_validated.add(file)
            if isinstance(root, dict):
                self._validate_raw_file(file, root)
                for ref_text, path, kind in self._find_reference_strings(root):
                    try:
                        target = normalize_ref(ref_text, file, file_aliases=self.file_aliases)
                    except ValueError:
                        continue
                    if not target.file.exists():
                        code = "E004" if kind == "$extends" else "R004"
                        self.report.error(
                            code,
                            f"{kind} target file '{target.file}' referenced at {path} was not found or cannot be loaded.",
                            file,
                            path,
                        )
                        continue
                    queue.append(target.file)

    def _validate_raw_file(self, file: Path, root: dict[str, Any]) -> None:
        ftype = root.get("$type")
        if "$type" not in root:
            self.report.error("F002", f"Missing required top-level key '$type' in {file}.", file)
        elif ftype not in ALLOWED_FILE_TYPES:
            self.report.error(
                "F003",
                f"UnknownFileTypeError: invalid $type '{ftype}' in {file}.",
                file,
                "/$type",
            )
        meta = root.get("meta")
        if "meta" in root and not is_mapping(meta):
            self.report.error("F004", f"Top-level meta in {file} must be a mapping.", file, "/meta")
        elif isinstance(meta, dict) and "cpu" in meta:
            if ftype not in {"mcu_peripherals", "standalone", "cpu_preset"}:
                self.report.error("F013", "meta.cpu is only valid in MCU, standalone or CPU preset YAML files.",
                                  file, "/meta/cpu")
            cpu = meta["cpu"]
            if not is_mapping(cpu):
                self.report.error("F013", "meta.cpu must be a mapping.", file, "/meta/cpu")
            elif "$extends" in cpu:
                self._validate_ref_like(file, cpu["$extends"], "/meta/cpu", "$extends")
        elif ftype == "cpu_preset":
            self.report.error("F013", "CPU preset files must define meta.cpu.", file, "/meta/cpu")

        required = {
            "peripheral_types": ("templates", "F005"),
            "board_device_types": ("templates", "F006"),
            "mcu_peripherals": ("peripherals", "F007"),
            "board": ("devices", "F008"),
        }
        if ftype in required:
            key, code = required[ftype]
            if key not in root or not is_mapping(root.get(key)):
                self.report.error(
                    code,
                    f"File {file} with $type={ftype} must contain mapping key '{key}'.",
                    file,
                    f"/{key}",
                )
        if ftype == "standalone":
            missing = [k for k in ("templates", "peripherals", "devices") if not is_mapping(root.get(k))]
            if missing:
                self.report.error(
                    "F009",
                    f"Standalone file {file} must contain mapping sections: templates, peripherals, devices.",
                    file,
                )

        for key in root:
            if key in ALLOWED_TOP_KEYS:
                continue
            if str(key).startswith("_"):
                continue
            self.report.warning(
                "F010",
                f"Unknown top-level key '{key}' in {file}; only schema sections or '_' anchor helpers are expected.",
                file,
                yaml_path_join("", key),
            )

        self._validate_named_section(file, root, "templates", "Template", "N001")
        self._validate_named_section(file, root, "peripherals", "Peripheral instance", "N002")
        self._validate_named_section(file, root, "devices", "Device instance", "N003")

    def _validate_named_section(
            self,
            file: Path,
            root: dict[str, Any],
            section: str,
            label: str,
            mapping_error: str,
    ) -> None:
        items = root.get(section)
        if not is_mapping(items):
            return
        for name, node in items.items():
            path = f"/{section}/{name}"
            if not is_mapping(node):
                self.report.error(
                    mapping_error,
                    f"{label} '{name}' at {path} must be a mapping.",
                    file,
                    path,
                )
                continue
            if section == "templates" and not str(name).startswith("base_"):
                self.report.warning(
                    "N004",
                    f"Template name '{name}' at {path} should follow 'base_<kind>'.",
                    file,
                    path,
                )
            elif section == "peripherals" and not PERIPHERAL_NAME_RE.match(str(name)):
                self.report.warning(
                    "N005",
                    f"Peripheral instance name '{name}' at {path} should follow '<kind><index>' lowercase style.",
                    file,
                    path,
                )
            elif section == "devices" and not LOWER_SNAKE_RE.match(str(name)):
                self.report.warning(
                    "N006",
                    f"Device instance name '{name}' at {path} should use lowercase snake_case.",
                    file,
                    path,
                )
            self._validate_node_raw(file, node, path, inherited=("$extends" in node))

    def _validate_node_raw(self, file: Path, node: dict[str, Any], path: str, *, inherited: bool) -> None:
        if "meta" in node and not is_mapping(node["meta"]):
            self.report.error("N007", f"meta at {path} must be a mapping.", file, yaml_path_join(path, "meta"))
        for key in ("fields", "resources", "bus_binding"):
            if key in node and node[key] is not None and not is_mapping(node[key]):
                code = {"fields": "N011", "resources": "N012", "bus_binding": "N013"}[key]
                self.report.error(code, f"{key} at {path} must be a mapping.", file, yaml_path_join(path, key))

        self._validate_common_control_keys(file, node, path)
        if "$extends" in node:
            self._validate_ref_like(file, node["$extends"], path, "$extends")
        if "$ref" in node:
            self._validate_ref_like(file, node["$ref"], path, "$ref", allow_null=path.endswith("/peripheral_ref"))
        if "$override" in node:
            if not is_mapping(node["$override"]):
                self.report.error("O001", f"$override at {path} must be a mapping.", file,
                                  yaml_path_join(path, "$override"))
            if "$ref" not in node:
                self.report.error("O002", f"$override at {path} must be used with $ref.", file, path)
            else:
                for field_name, value in (node.get("$override") or {}).items():
                    if not is_mapping(value):
                        self.report.error(
                            "O004",
                            f"$override field '{field_name}' at {path} must be a mapping.",
                            file,
                            yaml_path_join(yaml_path_join(path, "$override"), field_name),
                        )
        if "$strict" in node and node["$strict"] is not False:
            self.report.error("O003", f"$strict at {path} must be false when present.", file,
                              yaml_path_join(path, "$strict"))

        if not inherited and node.get("presence") != "absent":
            for triad_key in ("presence", "configurable", "default"):
                if triad_key not in node:
                    self.report.error(
                        "N009",
                        f"Node {path} must define presence, configurable and default unless inherited by $extends or marked absent.",
                        file,
                        path,
                    )
                    break

        for section in ("fields", "resources"):
            value = node.get(section)
            if is_mapping(value):
                self._validate_field_map_raw(
                    file,
                    value,
                    yaml_path_join(path, section),
                    partial_allowed=inherited,
                    is_resource=(section == "resources"),
                )

        bus_binding = node.get("bus_binding")
        if is_mapping(bus_binding):
            self._validate_bus_binding_raw(file, bus_binding, yaml_path_join(path, "bus_binding"))

    def _validate_common_control_keys(self, file: Path, node: dict[str, Any], path: str) -> None:
        if "$replace" in node:
            if node["$replace"] is not True:
                self.report.error("E007", f"$replace at {path} must be true when present.", file,
                                  yaml_path_join(path, "$replace"))
            for key in ("presence", "configurable", "default"):
                if key not in node:
                    self.report.error(
                        "E008",
                        f"$replace field {path} must explicitly define presence, configurable and default.",
                        file,
                        path,
                    )
                    break
        if "$merge" in node and node["$merge"] is not True:
            self.report.error("E009", f"$merge at {path} must be true when present.", file,
                              yaml_path_join(path, "$merge"))
        if "$force_absent" in node and node["$force_absent"] is not True:
            self.report.error("PR009", f"$force_absent at {path} must be true when present.", file,
                              yaml_path_join(path, "$force_absent"))
        if "$resurrect" in node and node["$resurrect"] is not True:
            self.report.error("PR010", f"$resurrect at {path} must be true when present.", file,
                              yaml_path_join(path, "$resurrect"))

    def _validate_ref_like(
            self,
            file: Path,
            value: Any,
            path: str,
            kind: str,
            *,
            allow_null: bool = False,
    ) -> None:
        if value is None and allow_null:
            return
        if not isinstance(value, str):
            code = "E001" if kind == "$extends" else "R001"
            self.report.error(code, f"{kind} at {path} must be a string.", file, yaml_path_join(path, kind))
            return
        file_part, separator, _ = value.partition("#")
        if separator and PureWindowsPath(file_part).anchor:
            self.report.error(
                "E003" if kind == "$extends" else "R003",
                f"{kind} at {path} must use a relative file path.",
                file,
                yaml_path_join(path, kind),
            )
            return
        try:
            target = normalize_ref(value, file, file_aliases=self.file_aliases)
        except ValueError:
            if kind == "$extends":
                self.report.error(
                    "E002",
                    f"$extends at {path} must match '<relative_path>#/<yaml_path>' or '#/<yaml_path>', got '{value}'.",
                    file,
                    yaml_path_join(path, "$extends"),
                )
            else:
                self.report.error(
                    "R002",
                    f"$ref at {path} must match '<relative_path>#/<yaml_path>' or '#/<yaml_path>', got '{value}'.",
                    file,
                    yaml_path_join(path, "$ref"),
                )
            return
        if target.file.exists():
            try:
                self.cache.load(target.file)
                self.cache.get_node(target)
            except (KeyError, ValidationFailure):
                self.report.error(
                    "E005" if kind == "$extends" else "R005",
                    f"{kind} target path '{target.yaml_path}' referenced at {path} was not found in {target.file}.",
                    file,
                    yaml_path_join(path, kind),
                )

    def _validate_field_map_raw(
            self,
            file: Path,
            fields: dict[str, Any],
            path: str,
            *,
            partial_allowed: bool,
            is_resource: bool = False,
    ) -> None:
        for name, field_node in fields.items():
            field_path = yaml_path_join(path, name)
            if not is_mapping(field_node):
                code = "FLD002" if is_resource else "FLD001"
                noun = "Resource" if is_resource else "Field"
                self.report.error(code, f"{noun} '{name}' at {path} must be a mapping.", file, field_path)
                continue
            if not LOWER_SNAKE_RE.match(str(name)):
                self.report.warning("FLD003", f"Field name '{name}' at {path} should use lowercase snake_case.", file,
                                    field_path)
            self._validate_field_raw(file, field_node, field_path, partial_allowed=partial_allowed)

    def _validate_field_raw(self, file: Path, node: dict[str, Any], path: str, *, partial_allowed: bool) -> None:
        self._validate_common_control_keys(file, node, path)
        for key in node:
            if key not in ALLOWED_FIELD_KEYS:
                self.report.error("FLD004", f"Unknown field key '{key}' at {path}.", file, yaml_path_join(path, key))

        if "presence" in node and node["presence"] not in ALLOWED_PRESENCE:
            self.report.error("FLD005", f"InvalidPresenceValueError: invalid presence '{node['presence']}' at {path}.",
                              file, yaml_path_join(path, "presence"))
        if "configurable" in node and not isinstance(node["configurable"], bool):
            self.report.error("FLD006", f"configurable at {path} must be true or false.", file,
                              yaml_path_join(path, "configurable"))
        if "type" in node and node["type"] not in ALLOWED_TYPES:
            self.report.error("FLD007", f"Invalid type '{node['type']}' at {path}.", file, yaml_path_join(path, "type"))
        if "kconfig_symbol" in node and (
                not isinstance(node["kconfig_symbol"], str) or not KCONFIG_SYMBOL_RE.match(node["kconfig_symbol"])
        ):
            self.report.error("FLD011", f"kconfig_symbol at {path} must be an uppercase Kconfig symbol string.", file,
                              yaml_path_join(path, "kconfig_symbol"))
        for key, code in (("kconfig_prompt", "FLD012"), ("kconfig_help", "FLD013")):
            if key in node and not isinstance(node[key], str):
                self.report.error(code, f"{key} at {path} must be a string.", file, yaml_path_join(path, key))
        if "depends_on" in node and (
                not isinstance(node["depends_on"], list) or any(not isinstance(x, str) for x in node["depends_on"])
        ):
            self.report.error("FLD014", f"depends_on at {path} must be a list of Kconfig expression strings.", file,
                              yaml_path_join(path, "depends_on"))
        for key in ("description", "unit"):
            if key in node and not isinstance(node[key], str):
                self.report.error("FLD015", f"{key} at {path} must be a string.", file, yaml_path_join(path, key))
        if "$extends" in node:
            self._validate_ref_like(file, node["$extends"], path, "$extends")
        if "$ref" in node:
            self._validate_ref_like(file, node["$ref"], path, "$ref")
        if "$override" in node:
            if not is_mapping(node["$override"]):
                self.report.error("O001", f"$override at {path} must be a mapping.", file,
                                  yaml_path_join(path, "$override"))
            if "$ref" not in node:
                self.report.error("O002", f"$override at {path} must be used with $ref.", file, path)
        if "fields" in node and node["fields"] is not None and not is_mapping(node["fields"]):
            self.report.error("N011", f"fields at {path} must be a mapping.", file, yaml_path_join(path, "fields"))

        option_ops = [k for k in ("options", "options_add", "options_replace", "options_free") if k in node]
        if len(option_ops) > 1:
            self.report.error(
                "T015",
                f"Field {path} must use only one options operation among options, options_add, options_replace, options_free.",
                file,
                path,
            )
        self._validate_type_value_shape(file, node, path, raw=True, partial_allowed=partial_allowed)
        self._validate_condition_raw(file, node, path)

        if not partial_allowed and not node.get("$replace") and node.get("presence") != "absent":
            for key in ("presence", "configurable", "default"):
                if key not in node:
                    code = {
                        "presence": "MissingPresenceError",
                        "configurable": "MissingConfigurableError",
                        "default": "MissingDefaultError",
                    }[key]
                    self.report.error("FLD008", f"{code}: field {path} is missing required key '{key}'.", file, path)

        if node.get("presence") == "absent":
            extras = set(node) - {"presence", "$force_absent", "$resurrect", "description"}
            if extras:
                self.report.warning(
                    "FLD009",
                    f"Field {path} is absent; extra keys other than exemption markers will be ignored by generation.",
                    file,
                    path,
                )
        if "fields" in node and is_mapping(node["fields"]):
            self._validate_field_map_raw(file, node["fields"], yaml_path_join(path, "fields"),
                                         partial_allowed=partial_allowed)

    def _validate_bus_binding_raw(self, file: Path, node: dict[str, Any], path: str) -> None:
        if "peripheral_ref" not in node:
            return
        pref = node["peripheral_ref"]
        pref_path = yaml_path_join(path, "peripheral_ref")
        if pref is None:
            return
        if not is_mapping(pref):
            self.report.error("B002",
                              f"bus_binding.peripheral_ref at {path} must be null in template or a mapping with $ref in device instance.",
                              file, pref_path)
            return
        if "$ref" not in pref:
            self.report.error("B003", f"bus_binding.peripheral_ref at {path} must contain $ref.", file, pref_path)
        elif pref["$ref"] is not None:
            self._validate_ref_like(file, pref["$ref"], pref_path, "$ref")
        elif not path.startswith("/templates/"):
            self.report.error("B003", f"bus_binding.peripheral_ref at {path} must contain $ref.", file, pref_path)
        if "$override" in pref:
            if not is_mapping(pref["$override"]):
                self.report.error("O001", f"$override at {pref_path} must be a mapping.", file,
                                  yaml_path_join(pref_path, "$override"))
            else:
                for field_name, value in pref["$override"].items():
                    if not is_mapping(value):
                        self.report.error(
                            "O004",
                            f"$override field '{field_name}' at {pref_path} must be a mapping.",
                            file,
                            yaml_path_join(yaml_path_join(pref_path, "$override"), field_name),
                        )
        if "$strict" in pref and pref["$strict"] is not False:
            self.report.error("O003", f"$strict at {pref_path} must be false when present.", file,
                              yaml_path_join(pref_path, "$strict"))

    def _validate_type_value_shape(self, file: Path, node: dict[str, Any], path: str, *, raw: bool,
                                   partial_allowed: bool = False) -> None:
        if "range" in node:
            rng = node["range"]
            if (
                    not isinstance(rng, list)
                    or len(rng) != 2
                    or not all(isinstance(v, (int, float)) for v in rng)
                    or rng[0] > rng[1]
            ):
                self.report.error("T010", f"range at {path} must be [min, max] with min <= max.", file,
                                  yaml_path_join(path, "range"))
        if "options" in node and not isinstance(node["options"], list):
            self.report.error("T012", f"options at {path} must be a list.", file, yaml_path_join(path, "options"))
        if "options_add" in node:
            values = node["options_add"]
            if not isinstance(values, list):
                self.report.error("T016", f"options_add at {path} must be a list.", file,
                                  yaml_path_join(path, "options_add"))
            else:
                dup = duplicates(values)
                if dup:
                    self.report.error("T016",
                                      f"OptionsDuplicateError: options_add at {path} contains duplicate values: {dup}.",
                                      file, yaml_path_join(path, "options_add"))
        if "options_replace" in node and not isinstance(node["options_replace"], list):
            self.report.error("T017", f"options_replace at {path} must be a list.", file,
                              yaml_path_join(path, "options_replace"))
        if node.get("options_free") is True:
            if "range" not in node and node.get("type") == "enum":
                self.report.error("T018",
                                  f"OptionsFreeWithoutRangeError: options_free at {path} requires range or non-enum type.",
                                  file, yaml_path_join(path, "options_free"))

        presence = node.get("presence")
        if presence == "absent":
            return
        ftype = node.get("type")
        if not ftype or "default" not in node:
            return
        # Raw 阶段里，继承节点下的字段经常只是“局部覆写”：
        #   device_address:
        #     default: 0x76
        #     options: [0x76, 0x77]
        # 此时 range/type/default 的最终合法性要等父类合并后再判断。
        # 如果现在强制要求 hex 必须写 range，就会对规范内的覆写写法误报。
        if raw and partial_allowed:
            return
        default = node.get("default")
        if default is None:
            return
        if ftype == "bool" and not isinstance(default, bool):
            self.report.error("T001", f"Default at {path} must be boolean for type bool.", file,
                              yaml_path_join(path, "default"))
        elif ftype == "int":
            if "range" not in node:
                self.report.error("T002", f"Field {path} with type int must define range [min, max].", file, path)
            elif not isinstance(default, int) or isinstance(default, bool):
                self.report.error("T011", f"Default {default} at {path} is outside range {node.get('range')}.", file,
                                  yaml_path_join(path, "default"))
        elif ftype == "hex":
            if "range" not in node:
                emit = self.report.error if self.strict else self.report.warning
                emit("T003",
                     f"Field {path} with type hex should define range [min, max]. In non-strict mode this is treated as an unconstrained hex value.",
                     file, path)
            elif not isinstance(default, int) or isinstance(default, bool):
                self.report.error("T011", f"Default {default} at {path} is outside range {node.get('range')}.", file,
                                  yaml_path_join(path, "default"))
        elif ftype in ("uint8", "uint16", "uint32"):
            limits = {"uint8": 255, "uint16": 65535, "uint32": 4294967295}
            if not isinstance(default, int) or isinstance(default, bool) or default < 0 or default > limits[ftype]:
                code = {"uint8": "T004", "uint16": "T005", "uint32": "T006"}[ftype]
                self.report.error(code, f"Default {default} at {path} is out of {ftype} range 0..{limits[ftype]}.",
                                  file, yaml_path_join(path, "default"))
        elif ftype == "float" and not isinstance(default, (int, float)):
            self.report.error("T007", f"Default at {path} must be numeric for type float.", file,
                              yaml_path_join(path, "default"))
        elif ftype == "string" and not isinstance(default, str):
            self.report.error("T008", f"Default at {path} must be string for type string.", file,
                              yaml_path_join(path, "default"))
        elif ftype == "enum":
            if "options" not in node and node.get("options_free") is not True:
                self.report.error("T009", f"MissingOptionsForEnumError: field {path} has type enum but no options.",
                                  file, path)
        elif ftype == "pin":
            self._validate_pin_default(file, default, path)

        if isinstance(node.get("range"), list) and len(node["range"]) == 2 and isinstance(default, (int,
                                                                                                    float)) and not isinstance(
                default, bool):
            rng = node["range"]
            if isinstance(rng[0], (int, float)) and isinstance(rng[1], (int, float)) and not (
                    rng[0] <= default <= rng[1]):
                self.report.error("T011", f"Default {default} at {path} is outside range {rng}.", file,
                                  yaml_path_join(path, "default"))
        if isinstance(node.get("options"), list):
            options = node["options"]
            for option in options:
                if not option_compatible(ftype, option, default):
                    self.report.error(
                        "T013",
                        f"Option value '{option}' at {path} is incompatible with field type/default.",
                        file,
                        yaml_path_join(path, "options"),
                    )
            if "default" in node and default not in options:
                self.report.error("T014", f"Default {default} at {path} must be one of options {options}.", file,
                                  yaml_path_join(path, "default"))

    def _validate_pin_default(self, file: Path, default: Any, path: str) -> None:
        if default is None:
            return
        if not is_mapping(default):
            self.report.error("P001", f"Default at {path} must be null or a pin mapping for type pin.", file,
                              yaml_path_join(path, "default"))
            return
        for key in ("port", "number", "af", "direction", "mode", "pull", "speed"):
            if key not in default:
                self.report.error("P002", f"Pin default at {path} is missing required key '{key}'.", file,
                                  yaml_path_join(path, "default"))
        if "number" in default and (not isinstance(default["number"], int) or isinstance(default["number"], bool)):
            self.report.error("P003", f"Pin number at {path} must be an integer.", file,
                              yaml_path_join(path, "default/number"))
        if "af" in default and default["af"] is not None and not isinstance(default["af"], str):
            self.report.error("P004", f"Pin af at {path} must be string or null.", file,
                              yaml_path_join(path, "default/af"))
        # 规范正文列出 gpio / alternate / analog / input。样例中 I2C 引脚使用
        # alternate_open_drain 表达“复用开漏”，这是 MCU 引脚模式里非常常见的
        # 细分值。这里把它纳入校验器的实际可接受集合，避免把规范样例误判为错。
        allowed_pin_modes = {"gpio", "alternate", "alternate_open_drain", "analog", "input"}
        if "mode" in default and default["mode"] not in allowed_pin_modes:
            self.report.error("P005", f"Pin mode at {path} must be one of {', '.join(sorted(allowed_pin_modes))}.",
                              file, yaml_path_join(path, "default/mode"))
        if "pull" in default and default["pull"] not in {"none", "up", "down"}:
            self.report.error("P006", f"Pin pull at {path} must be one of none, up, down.", file,
                              yaml_path_join(path, "default/pull"))
        if "speed" in default and default["speed"] not in {"low", "medium", "high", "very_high", None}:
            self.report.error("P007", f"Pin speed at {path} must be one of low, medium, high, very_high, or null.",
                              file, yaml_path_join(path, "default/speed"))

    def _validate_condition_raw(self, file: Path, node: dict[str, Any], path: str) -> None:
        if node.get("presence") == "conditional":
            if "condition" not in node:
                self.report.error("C001", f"MissingConditionError: conditional field {path} must define condition.",
                                  file, path)
                return
        elif "condition" in node:
            self.report.warning("C009", f"condition at {path} is defined but presence is not conditional.", file,
                                yaml_path_join(path, "condition"))
        if "condition" not in node:
            return
        expr = node["condition"]
        if not isinstance(expr, str):
            self.report.error("C002", f"condition at {path} must be a string.", file, yaml_path_join(path, "condition"))
            return
        try:
            tokens = tokenize_condition(expr)
        except ValueError as exc:
            self.report.error("C003", f"Invalid condition token '{exc}' at {path}.", file,
                              yaml_path_join(path, "condition"))
            return
        depth = 0
        for typ, tok in tokens:
            if typ == "LPAREN":
                depth += 1
            elif typ == "RPAREN":
                depth -= 1
                if depth < 0:
                    break
            elif typ == "GLOBAL":
                symbol = tok[1:]
                if not KCONFIG_SYMBOL_RE.match(symbol):
                    self.report.error("C006",
                                      f"Invalid global Kconfig symbol reference '{symbol}' in condition at {path}.",
                                      file, yaml_path_join(path, "condition"))
        if depth != 0:
            self.report.error("C004", f"Unbalanced parentheses in condition at {path}.", file,
                              yaml_path_join(path, "condition"))

    def _find_reference_strings(self, root: Any) -> Iterable[tuple[str, str, str]]:
        for path, node in iter_dict_nodes(root):
            for key in ("$extends", "$ref"):
                value = node.get(key)
                if isinstance(value, str):
                    yield value, path, key

    def _validate_link_graphs(self) -> None:
        for file in list(self.raw_validated):
            root = self.cache.load(file)
            if isinstance(root, dict):
                for path, node in iter_dict_nodes(root):
                    if "$extends" in node and isinstance(node["$extends"], str):
                        self._check_extends_depth(file, path, node["$extends"], [])
                    if "$ref" in node and isinstance(node["$ref"], str):
                        self._check_ref_depth_and_cycle(file, path, node["$ref"], [])

    def _check_extends_depth(self, file: Path, path: str, raw: str, stack: list[tuple[str, str]]) -> None:
        if len(stack) >= 16:
            self.report.error("E006", f"InheritanceDepthError: $extends depth exceeds 16 at {path}.", file, path)
            return
        try:
            target = normalize_ref(raw, file, file_aliases=self.file_aliases)
            key = target.key()
            if key in stack:
                cycle = " -> ".join([f"{f}#{p}" for f, p in stack + [key]])
                self.report.error("E006", f"InheritanceDepthError: circular $extends detected: {cycle}.", file, path)
                return
            target_node = self.cache.get_node(target)
        except (ValueError, KeyError, ValidationFailure):
            return
        if is_mapping(target_node) and isinstance(target_node.get("$extends"), str):
            self._check_extends_depth(target.file, target.yaml_path, target_node["$extends"], stack + [key])

    def _check_ref_depth_and_cycle(self, file: Path, path: str, raw: str, stack: list[tuple[str, str]]) -> None:
        if len(stack) >= 16:
            self.report.error("R007", f"RefDepthError: $ref expansion depth exceeds 16 at {path}.", file, path)
            return
        try:
            target = normalize_ref(raw, file, file_aliases=self.file_aliases)
            key = target.key()
            if key in stack:
                cycle = " -> ".join([f"{f}#{p}" for f, p in stack + [key]])
                self.report.error("R006", f"CircularReferenceError: circular $ref detected: {cycle}.", file, path)
                return
            target_node = self.cache.get_node(target)
        except (ValueError, KeyError, ValidationFailure):
            return
        if is_mapping(target_node):
            for child_path, node in iter_dict_nodes(target_node, target.yaml_path):
                if "$ref" in node and isinstance(node["$ref"], str):
                    self._check_ref_depth_and_cycle(target.file, child_path, node["$ref"], stack + [key])

    def _resolve_file(self, file: Path) -> Any:
        root = copy.deepcopy(self.cache.load(file))
        if not isinstance(root, dict):
            return root
        root = self._resolve_extends_in_tree(file, root, "")
        root = self._resolve_refs_in_tree(file, root, "")
        return root

    def _resolve_extends_in_tree(self, file: Path, value: Any, path: str, depth: int = 0) -> Any:
        if isinstance(value, list):
            return [self._resolve_extends_in_tree(file, item, yaml_path_join(path, i), depth) for i, item in
                    enumerate(value)]
        if not is_mapping(value):
            return value
        if "$extends" in value and isinstance(value["$extends"], str):
            value = self._resolve_single_extends(file, value, path, depth)
        resolved: dict[str, Any] = {}
        for key, child in value.items():
            resolved[key] = self._resolve_extends_in_tree(file, child, yaml_path_join(path, key), depth)
        return resolved

    def _resolve_single_extends(self, file: Path, child: dict[str, Any], path: str, depth: int) -> dict[str, Any]:
        # 展开继承的核心入口：
        #   1. 找到父模板
        #   2. 先递归展开父模板自己的 $extends
        #   3. 再按规范的三层合并规则把 child 覆盖到 parent 上
        if depth >= 16:
            self.report.error("E006", f"InheritanceDepthError: $extends depth exceeds 16 at {path}.", file, path)
            return child
        try:
            target = normalize_ref(child["$extends"], file, file_aliases=self.file_aliases)
            parent_raw = copy.deepcopy(self.cache.get_node(target))
        except (ValueError, KeyError, ValidationFailure):
            return child
        if not is_mapping(parent_raw):
            self.report.error("E005", f"$extends target path referenced at {path} must resolve to a mapping.", file,
                              path)
            return child
        parent = self._resolve_extends_in_tree(target.file, parent_raw, target.yaml_path, depth + 1)
        merged = self._merge_extends_node(parent, child, file, path)
        merged.pop("$extends", None)
        return merged

    def _merge_extends_node(self, parent: dict[str, Any], child: dict[str, Any], file: Path, path: str) -> dict[
        str, Any]:
        result = copy.deepcopy(parent)
        for key, value in child.items():
            if key == "$extends":
                continue
            if key in ("fields", "resources") and is_mapping(value) and is_mapping(result.get(key)):
                result[key] = self._merge_field_map(result[key], value, file, yaml_path_join(path, key))
            elif key == "bus_binding" and is_mapping(value) and is_mapping(result.get(key)):
                result[key] = self._merge_plain_mapping(result[key], value)
            elif key == "meta" and is_mapping(value) and is_mapping(result.get(key)):
                result[key] = self._merge_plain_mapping(result[key], value)
            else:
                result[key] = copy.deepcopy(value)
        return result

    def _merge_field_map(self, parent: dict[str, Any], child: dict[str, Any], file: Path, path: str) -> dict[str, Any]:
        result = copy.deepcopy(parent)
        for name, child_field in child.items():
            field_path = yaml_path_join(path, name)
            parent_field = parent.get(name)
            if not is_mapping(parent_field) or not is_mapping(child_field):
                result[name] = copy.deepcopy(child_field)
                continue
            result[name] = self._merge_field_object(parent_field, child_field, file, field_path)
        return result

    def _merge_field_object(self, parent: dict[str, Any], child: dict[str, Any], file: Path, path: str) -> dict[
        str, Any]:
        # 字段合并是最容易误判的地方：
        # - 默认是键级合并，child 写了哪个键就覆盖哪个键。
        # - $replace: true 表示完全丢弃父字段。
        # - $merge: true 表示递归合并嵌套 fields。
        # - presence: absent 是“屏蔽字段”，屏蔽后父字段的 type/options/condition
        #   不应该继续残留，否则会产生 condition 非 conditional 等噪声告警。
        parent_presence = parent.get("presence")
        child_presence = child.get("presence", parent_presence)
        self.presence_transitions.append((file, path, parent_presence, child_presence, child))
        if child.get("$replace") is True:
            replaced = copy.deepcopy(child)
            replaced.pop("$replace", None)
            return replaced
        if child.get("presence") == "absent":
            self._validate_presence_transition(file, path, parent, child)
            masked = {k: copy.deepcopy(v) for k, v in child.items()
                      if k in {"presence", "$force_absent", "$resurrect", "description"}}
            # 豁免标记只是 presence 转换的输入，判定完就该消费掉；留着会被
            # resolved 阶段当成“展开后仍残留的控制键”报 PR011。
            for key in ("$force_absent", "$resurrect"):
                masked.pop(key, None)
            return masked
        if child.get("$merge") is True:
            merged = self._deep_merge(parent, child)
            merged.pop("$merge", None)
        else:
            merged = copy.deepcopy(parent)
            for key, value in child.items():
                merged[key] = copy.deepcopy(value)
        self._validate_presence_transition(file, path, parent, child)
        for key in ("$force_absent", "$resurrect"):
            merged.pop(key, None)
        self._apply_options_merge(file, path, merged, parent, child, strict_override=False)
        return merged

    def _merge_plain_mapping(self, parent: dict[str, Any], child: dict[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(parent)
        for key, value in child.items():
            if is_mapping(value) and is_mapping(result.get(key)):
                result[key] = self._merge_plain_mapping(result[key], value)
            else:
                result[key] = copy.deepcopy(value)
        return result

    def _deep_merge(self, parent: Any, child: Any) -> Any:
        if is_mapping(child) and child.get("$replace") is True:
            out = copy.deepcopy(child)
            out.pop("$replace", None)
            return out
        if is_mapping(parent) and is_mapping(child):
            out = copy.deepcopy(parent)
            for key, value in child.items():
                if key == "$merge":
                    continue
                out[key] = self._deep_merge(parent.get(key), value) if key in parent else copy.deepcopy(value)
            return out
        return copy.deepcopy(child)

    def _validate_presence_transition(
            self,
            file: Path,
            path: str,
            parent: dict[str, Any],
            child: dict[str, Any],
    ) -> None:
        parent_presence = parent.get("presence")
        child_presence = child.get("presence", parent_presence)
        force_absent = child.get("$force_absent") is True
        resurrect = child.get("$resurrect") is True
        if parent_presence == "always" and child_presence == "absent" and not force_absent:
            self.report.error("PR005",
                              f"PresenceForceAbsentRequired: field {path} changes presence always to absent without $force_absent: true.",
                              file, path)
        if parent_presence == "always" and child_presence in {"optional", "conditional"}:
            self.report.warning("PR006" if child_presence == "optional" else "PR007",
                                f"WarnPresenceDowngrade: field {path} downgrades presence always to {child_presence}.",
                                file, path)
        if parent_presence == "absent" and child_presence != "absent" and not resurrect:
            self.report.error("PR008",
                              f"PresenceResurrectRequired: field {path} resurrects absent parent without $resurrect: true.",
                              file, path)
        if force_absent and not (parent_presence == "always" and child_presence == "absent"):
            self.report.warning("PR012",
                                f"Presence exemption marker '$force_absent' at {path} is not required by the actual presence transition.",
                                file, path)
        if resurrect and not (parent_presence == "absent" and child_presence != "absent"):
            self.report.warning("PR012",
                                f"Presence exemption marker '$resurrect' at {path} is not required by the actual presence transition.",
                                file, path)

    def _apply_options_merge(
            self,
            file: Path,
            path: str,
            merged: dict[str, Any],
            parent: dict[str, Any],
            child: dict[str, Any],
            *,
            strict_override: bool,
    ) -> None:
        if strict_override:
            if "options_add" in child:
                self.report.error("O006",
                                  f"OverrideOptionsAddForbiddenError: options_add is forbidden in strict $override at {path}.",
                                  file, path)
            if "options_replace" in child:
                self.report.error("O007",
                                  f"OverrideOptionsReplaceForbiddenError: options_replace is forbidden in strict $override at {path}.",
                                  file, path)
            if "options_free" in child:
                self.report.error("O008",
                                  f"OverrideOptionsFreeForbiddenError: options_free is forbidden in strict $override at {path}.",
                                  file, path)
        parent_options = parent.get("options")
        if "options" in child and isinstance(child["options"], list) and isinstance(parent_options, list):
            illegal = [v for v in child["options"] if v not in parent_options]
            if illegal:
                code = "O009" if strict_override else "T019"
                message = f"OptionsNotSubsetError: options at {path} contain values outside parent options: {illegal}."
                if strict_override or self.strict:
                    self.report.error(code, message, file, path)
                else:
                    self.report.warning(
                        code,
                        message + " Non-strict mode accepts this as an intentional options extension; use options_add/options_replace to make the intent explicit.",
                        file,
                        path,
                    )
            if not child["options"]:
                self.report.warning("T021", f"WarnOptionsNarrowEmpty: narrowed options at {path} are empty.", file,
                                    path)
        if "options_add" in child and not strict_override and isinstance(child["options_add"], list):
            base = parent_options if isinstance(parent_options, list) else []
            dup = [v for v in child["options_add"] if v in base]
            dup.extend(duplicates(child["options_add"]))
            if dup:
                self.report.error("T020",
                                  f"OptionsDuplicateError: options_add at {path} introduces duplicate values: {dedupe(dup)}.",
                                  file, path)
            merged["options"] = list(base) + list(child["options_add"])
            merged.pop("options_add", None)
        if "options_replace" in child and not strict_override and isinstance(child["options_replace"], list):
            merged["options"] = list(child["options_replace"])
            merged.pop("options_replace", None)
        if child.get("options_free") is True and not strict_override:
            if "range" not in merged and merged.get("type") == "enum":
                self.report.error("T018",
                                  f"OptionsFreeWithoutRangeError: options_free at {path} requires range or non-enum type.",
                                  file, path)
            merged.pop("options", None)
        if merged.get("type") == "enum" and "options" not in merged and merged.get("options_free") is not True:
            self.report.error("T009", f"MissingOptionsForEnumError: field {path} has type enum but no options.", file,
                              path)
        for key in ("options_add", "options_replace"):
            merged.pop(key, None)

    def _resolve_refs_in_tree(self, file: Path, value: Any, path: str, depth: int = 0) -> Any:
        # 引用展开必须在继承展开之后做。否则引用到的目标里还带着 $extends，
        # 后续 $override 就不知道应该覆盖父类字段还是子类字段。
        if isinstance(value, list):
            return [self._resolve_refs_in_tree(file, item, yaml_path_join(path, i), depth) for i, item in
                    enumerate(value)]
        if not is_mapping(value):
            return value
        if "$ref" in value and isinstance(value["$ref"], str):
            value = self._resolve_single_ref(file, value, path, depth)
        out: dict[str, Any] = {}
        for key, child in value.items():
            out[key] = self._resolve_refs_in_tree(file, child, yaml_path_join(path, key), depth)
        return out

    def _resolve_single_ref(self, file: Path, node: dict[str, Any], path: str, depth: int) -> dict[str, Any]:
        # $ref + $override 的语义：
        #   先把目标节点深拷贝进来，再把 $override 作为局部补丁应用。
        # 这样同一个外设被多个板级设备引用时，不会互相污染。
        if depth >= 16:
            self.report.error("R007", f"RefDepthError: $ref expansion depth exceeds 16 at {path}.", file, path)
            # 必须把 $ref 摘掉再返回：上层 _resolve_refs_in_tree 会用同一个 depth
            # 重新遍历子树，留着标记就会在同一层反复触发同一个分支直到爆栈。
            unresolved = dict(node)
            unresolved.pop("$ref", None)
            return unresolved
        try:
            target = normalize_ref(node["$ref"], file, file_aliases=self.file_aliases)
            target_raw = copy.deepcopy(self.cache.get_node(target))
        except (ValueError, KeyError, ValidationFailure):
            return node
        target_resolved = self._resolve_extends_in_tree(target.file, target_raw, target.yaml_path)
        if contains_key(target_resolved, "$extends"):
            self.report.error("R008",
                              f"$ref target {target.file}#{target.yaml_path} referenced at {path} must be resolved before ref expansion.",
                              file, path)
            return node
        target_resolved = self._resolve_refs_in_tree(target.file, target_resolved, target.yaml_path, depth + 1)
        if not is_mapping(target_resolved):
            self.report.error("R005",
                              f"$ref target path '{target.yaml_path}' referenced at {path} must resolve to a mapping.",
                              file, path)
            return node
        expanded = copy.deepcopy(target_resolved)
        # 记下引用目标在树内的路径。YAML转Kconfig规范 §8.1 要求 select 目标通过
        # 符号表按该路径查得；不保留出处就只能依赖节点上恰好写了的
        # kconfig_symbol，没写的外设会静默丢掉 select。
        expanded["__ref_source"] = target.yaml_path
        if "$override" in node:
            expanded = self._apply_override(file, expanded, node, path)
        for key, value in node.items():
            if key not in {"$ref", "$override", "$strict"}:
                expanded[key] = self._resolve_refs_in_tree(file, value, yaml_path_join(path, key), depth)
        return expanded

    def _apply_override(self, file: Path, target: dict[str, Any], ref_node: dict[str, Any], path: str) -> dict[
        str, Any]:
        overrides = ref_node.get("$override")
        if not is_mapping(overrides):
            return target
        # 把被覆盖的字段名留在展开结果上。生成器需要它来决定哪些字段要另开
        # BOARD_* override 条目；$override 本身会被展开掉，不记录的话
        # --dump-resolved 产出的树就丢失了这份出处信息。
        target["__board_override_fields"] = sorted(str(name) for name in overrides)
        strict = ref_node.get("$strict") is not False
        for field_name, override in overrides.items():
            override_path = yaml_path_join(yaml_path_join(path, "$override"), field_name)
            if not is_mapping(override):
                continue
            # `fields` 和 `resources` 都是引用目标里的具名子节点，$override
            # 对二者的有效性一致；只查 fields 会把合法的资源覆写误报成 O005。
            container = next(
                (
                    group
                    for group in (target.get("fields"), target.get("resources"))
                    if is_mapping(group) and field_name in group
                ),
                None,
            )
            if container is not None:
                parent_field = container[field_name]
                if is_mapping(parent_field):
                    merged = copy.deepcopy(parent_field)
                    for key, value in override.items():
                        merged[key] = copy.deepcopy(value)
                    self._apply_options_merge(file, override_path, merged, parent_field, override,
                                              strict_override=strict)
                else:
                    merged = copy.deepcopy(override)
                # 区分覆写显式声明的符号与继承自外设的符号。
                merged.pop("__override_kconfig_symbol", None)
                if override.get("kconfig_symbol"):
                    merged["__override_kconfig_symbol"] = override["kconfig_symbol"]
                if is_mapping(parent_field) and parent_field.get("kconfig_symbol"):
                    merged.setdefault("__original_kconfig_symbol", parent_field["kconfig_symbol"])
                container[field_name] = merged
            elif field_name in target:
                parent_value = target[field_name]
                if is_mapping(parent_value):
                    merged = copy.deepcopy(parent_value)
                    for key, value in override.items():
                        merged[key] = copy.deepcopy(value)
                    target[field_name] = merged
                else:
                    target[field_name] = copy.deepcopy(override)
            else:
                self.report.error("O005",
                                  f"OverrideFieldNotFoundError: $override field '{field_name}' at {path} does not exist in referenced node.",
                                  file, override_path)
        return target

    def _validate_resolved_cpu(self, file: Path, root: dict[str, Any]) -> CpuConfig | None:
        meta = root.get("meta")
        cpu = meta.get("cpu") if is_mapping(meta) else None
        if not is_mapping(cpu) or cpu.keys() & EXPANSION_MARKERS:
            return None
        try:
            return parse_cpu(meta)
        except CpuConfigError as exc:
            self.report.error("F013", str(exc), file, exc.yaml_path)
            return None

    def _validate_resolved_file(self, file: Path, root: Any) -> None:
        if not isinstance(root, dict):
            return
        for path, node in iter_dict_nodes(root):
            for key in EXPANSION_MARKERS:
                if key in node:
                    if self._is_template_bus_ref_placeholder(path, node, key):
                        continue
                    code = \
                    {"$extends": "E010", "$replace": "E010", "$merge": "E010", "$ref": "R009", "$override": "O010",
                     "$strict": "O010"}[key]
                    self.report.error(code, f"Expansion marker '{key}' remains at {path} after resolution.", file,
                                      yaml_path_join(path, key))
            for key in ("$force_absent", "$resurrect"):
                if key not in node:
                    continue
                if path.startswith("/templates/"):
                    # 模板里的豁免标记是留给 $extends 消费用的，和 `$ref: null`
                    # 占位同理，不能当成展开残留。
                    continue
                self.report.error("PR011", f"Presence exemption marker '{key}' remains at {path} after validation.",
                                  file, yaml_path_join(path, key))

        blocked = self._unresolved_marker_paths(root)
        for section in ("templates", "peripherals", "devices"):
            nodes = root.get(section)
            if not is_mapping(nodes):
                continue
            for name, node in nodes.items():
                if not is_mapping(node):
                    continue
                path = f"/{section}/{name}"
                if any(item == path or item.startswith(f"{path}/") for item in blocked):
                    # 这个节点自身没展开成功，继续做语义检查只会产出连锁噪音。
                    # 同文件里其它节点必须照旧检查——整文件跳过会让重复
                    # kconfig_symbol 之类的错误静默漏掉。
                    continue
                self._validate_resolved_node(file, root, section, str(name), node, path)
        self._validate_kconfig_symbols(file, root)

    def _unresolved_marker_paths(self, root: Any) -> list[str]:
        """列出展开后仍残留控制键的 YAML 路径，模板里的 `$ref: null` 占位除外。"""

        found: list[str] = []
        for path, node in iter_dict_nodes(root):
            for key in EXPANSION_MARKERS:
                if key in node and not self._is_template_bus_ref_placeholder(path, node, key):
                    found.append(path)
                    break
        return found

    def _validate_resolved_node(
            self,
            file: Path,
            root: dict[str, Any],
            section: str,
            name: str,
            node: dict[str, Any],
            path: str,
    ) -> None:
        if node.get("presence") != "absent":
            for key in ("presence", "configurable", "default"):
                if key not in node:
                    self.report.error("N010", f"Resolved node {path} is missing required triad key '{key}'.", file,
                                      path)
        if section in {"peripherals", "devices"} and not (is_mapping(node.get("meta")) and node["meta"].get("kind")):
            self.report.error("N008", f"Resolved node {path} must define meta.kind for Kconfig grouping.", file, path)
        if "presence" in node and node["presence"] not in ALLOWED_PRESENCE:
            self.report.error("PR001", f"InvalidPresenceValueError: invalid presence '{node['presence']}' at {path}.",
                              file, yaml_path_join(path, "presence"))
        if "configurable" in node and not isinstance(node["configurable"], bool):
            self.report.error("FLD006", f"configurable at {path} must be true or false.", file,
                              yaml_path_join(path, "configurable"))

        top_fields = node.get("fields") if is_mapping(node.get("fields")) else {}
        if is_mapping(node.get("fields")):
            self._validate_resolved_field_map(file, node["fields"], yaml_path_join(path, "fields"),
                                              top_fields=top_fields, current_fields=top_fields)
        if is_mapping(node.get("resources")):
            for resource_name, resource in node["resources"].items():
                res_path = yaml_path_join(yaml_path_join(path, "resources"), resource_name)
                if is_mapping(resource):
                    self._validate_resolved_field(file, resource, res_path, top_fields=top_fields,
                                                  current_fields=node["resources"])
                    if is_mapping(resource.get("fields")):
                        self._validate_resolved_field_map(
                            file,
                            resource["fields"],
                            yaml_path_join(res_path, "fields"),
                            top_fields=top_fields,
                            current_fields=resource["fields"],
                        )
        if is_mapping(node.get("bus_binding")):
            self._validate_resolved_bus_binding(file, root, node["bus_binding"],
                                                yaml_path_join(path, "bus_binding"))

    def _validate_resolved_field_map(
            self,
            file: Path,
            fields: dict[str, Any],
            path: str,
            *,
            top_fields: dict[str, Any],
            current_fields: dict[str, Any],
    ) -> None:
        for name, node in fields.items():
            field_path = yaml_path_join(path, name)
            if not is_mapping(node):
                self.report.error("FLD001", f"Field '{name}' at {path} must be a mapping.", file, field_path)
                continue
            self._validate_resolved_field(file, node, field_path, top_fields=top_fields, current_fields=current_fields)
            if is_mapping(node.get("fields")):
                self._validate_resolved_field_map(
                    file,
                    node["fields"],
                    yaml_path_join(field_path, "fields"),
                    top_fields=top_fields,
                    current_fields=node["fields"],
                )

    def _validate_resolved_field(
            self,
            file: Path,
            node: dict[str, Any],
            path: str,
            *,
            top_fields: dict[str, Any],
            current_fields: dict[str, Any],
    ) -> None:
        presence = node.get("presence")
        if presence not in ALLOWED_PRESENCE:
            self.report.error("PR001", f"InvalidPresenceValueError: invalid presence '{presence}' at {path}.", file,
                              yaml_path_join(path, "presence"))
        if presence != "absent":
            for key, code, msg in (
                    ("presence", "PR002", "MissingPresenceError: field {path} is missing presence."),
                    ("configurable", "PR003", "MissingConfigurableError: field {path} is missing configurable."),
                    ("default", "PR004", "MissingDefaultError: field {path} is missing default."),
            ):
                if key not in node:
                    self.report.error(code, msg.format(path=path), file, path)
        if "configurable" in node and not isinstance(node["configurable"], bool):
            self.report.error("FLD006", f"configurable at {path} must be true or false.", file,
                              yaml_path_join(path, "configurable"))
        if "type" in node and node["type"] not in ALLOWED_TYPES:
            self.report.error("FLD007", f"Invalid type '{node['type']}' at {path}.", file, yaml_path_join(path, "type"))
        self._validate_type_value_shape(file, node, path, raw=False)
        self._validate_condition_raw(file, node, path)
        self._validate_condition_scope(file, node, path, top_fields=top_fields, current_fields=current_fields)

    def _validate_condition_scope(
            self,
            file: Path,
            node: dict[str, Any],
            path: str,
            *,
            top_fields: dict[str, Any],
            current_fields: dict[str, Any],
    ) -> None:
        expr = node.get("condition")
        if not isinstance(expr, str):
            return
        try:
            tokens = tokenize_condition(expr)
        except ValueError:
            return
        for typ, tok in tokens:
            if typ != "FIELD":
                continue
            field_name = tok.rsplit(".", 1)[0]
            target = None
            if field_name in current_fields and is_mapping(current_fields[field_name]):
                target = current_fields[field_name]
            elif field_name in top_fields and is_mapping(top_fields[field_name]):
                target = top_fields[field_name]
            if target is None:
                self.report.error("C007",
                                  f"ConditionFieldNotFoundError: condition at {path} references unknown field '{field_name}'.",
                                  file, yaml_path_join(path, "condition"))
            elif "default" not in target and "@" not in expr:
                self.report.error("C008",
                                  f"Condition reference '{field_name}.default' at {path} has no resolvable default.",
                                  file, yaml_path_join(path, "condition"))

    def _validate_resolved_bus_binding(
            self,
            file: Path,
            root: dict[str, Any],
            node: dict[str, Any],
            path: str,
    ) -> None:
        pref = node.get("peripheral_ref")
        if pref is None:
            return
        if not is_mapping(pref):
            self.report.error("B002",
                              f"bus_binding.peripheral_ref at {path} must be null in template or a mapping with $ref in device instance.",
                              file, yaml_path_join(path, "peripheral_ref"))
            return
        if path.startswith("/templates/") and pref.get("$ref") is None:
            return
        if not (is_mapping(pref.get("meta")) and pref["meta"].get("kind")):
            self.report.error("B005", f"bus_binding.peripheral_ref at {path} must resolve to a peripheral instance.",
                              file, yaml_path_join(path, "peripheral_ref"))
            return
        # $override 之后这里才是一份独立节点：没覆写时它是被引用外设的逐字副本，
        # 已经在自己的路径下校验过，再查只会产出重复诊断。覆写过则必须按本路径
        # 重查，否则被覆写出来的非法 presence、越界 default 会静默通过。
        if pref.get("__board_override_fields"):
            self._validate_resolved_node(file, root, "bus_binding", "", pref,
                                         yaml_path_join(path, "peripheral_ref"))

    def _is_template_bus_ref_placeholder(self, path: str, node: dict[str, Any], key: str) -> bool:
        if not path.startswith("/templates/") or not path.endswith("/bus_binding/peripheral_ref"):
            return False
        if key == "$ref" and node.get("$ref") is None:
            return True
        if key == "$override" and node.get("$ref") is None and is_mapping(node.get("$override")):
            return True
        return False

    def _validate_kconfig_symbols(self, file: Path, root: dict[str, Any]) -> None:
        seen: dict[str, str] = {}
        mcu_family = str(root.get("meta", {}).get("mcu_family", "MCU")) if is_mapping(root.get("meta")) else "MCU"
        for section in ("peripherals", "devices"):
            nodes = root.get(section)
            if not is_mapping(nodes):
                continue
            for name, node in nodes.items():
                if not is_mapping(node):
                    continue
                path = f"/{section}/{name}"
                if section == "peripherals" and not PERIPHERAL_NAME_RE.match(str(name)):
                    self.report.error("K003",
                                      f"Peripheral instance name '{name}' at {path} cannot be used to generate Kconfig symbol.",
                                      file, path)
                if section == "devices" and not LOWER_SNAKE_RE.match(str(name)):
                    self.report.error("K004",
                                      f"Device instance name '{name}' at {path} cannot be used to generate board Kconfig symbol.",
                                      file, path)
                base_sym = node.get("kconfig_symbol")
                if not base_sym:
                    base_sym = (
                        f"{mcu_family}_{str(name).upper()}_ENABLE"
                        if section == "peripherals"
                        else f"BOARD_{str(name).upper()}_ENABLE"
                    )
                self._record_symbol(file, seen, str(base_sym), path)
                if is_mapping(node.get("fields")):
                    self._record_field_symbols(file, seen, node["fields"], yaml_path_join(path, "fields"),
                                               str(base_sym))
                if is_mapping(node.get("resources")):
                    self._record_field_symbols(file, seen, node["resources"], yaml_path_join(path, "resources"),
                                               str(base_sym))

    def _record_field_symbols(self, file: Path, seen: dict[str, str], fields: dict[str, Any], path: str,
                              prefix: str) -> None:
        for name, node in fields.items():
            field_path = yaml_path_join(path, name)
            if not is_mapping(node) or node.get("presence") == "absent":
                continue
            symbol = node.get("kconfig_symbol") or f"{prefix}_{str(name).upper()}"
            if not isinstance(symbol, str) or not KCONFIG_SYMBOL_RE.match(symbol):
                self.report.error("K002", f"Invalid Kconfig symbol '{symbol}' generated for {field_path}.", file,
                                  field_path)
            else:
                self._record_symbol(file, seen, symbol, field_path)
            if node.get("type") == "pin":
                for suffix in ("PORT", "PIN", "AF"):
                    self._record_symbol(file, seen, f"{symbol}_{suffix}", field_path)
            if node.get("type") == "enum" and node.get("configurable") is True and isinstance(node.get("options"),
                                                                                              list):
                for option in node["options"]:
                    option_sym = f"{symbol}_{option_to_symbol(option)}"
                    if not KCONFIG_SYMBOL_RE.match(option_sym):
                        self.report.error("K005",
                                          f"Enum option '{option}' at {field_path} cannot be converted to a Kconfig choice symbol.",
                                          file, field_path)
                    else:
                        # 必须登记：`a-b` / `a_b` / `a b` 会规范成同一个符号，
                        # 不登记就查不出来，生成器会在同一个 choice 里写出多个
                        # 同名 config，Kconfig 直接不可解析。
                        self._record_symbol(
                            file, seen, option_sym,
                            yaml_path_join(field_path, f"[{option!r}]"),
                        )
            if is_mapping(node.get("fields")):
                self._record_field_symbols(file, seen, node["fields"], yaml_path_join(field_path, "fields"), symbol)

    def _record_symbol(self, file: Path, seen: dict[str, str], symbol: str, path: str) -> None:
        if not KCONFIG_SYMBOL_RE.match(symbol):
            self.report.error("K002", f"Invalid Kconfig symbol '{symbol}' generated for {path}.", file, path)
            return
        if symbol in seen:
            self.report.error("FLD016", f"Duplicate Kconfig symbol '{symbol}' generated by {path} and {seen[symbol]}.",
                              file, path)
        else:
            seen[symbol] = path


def contains_key(value: Any, key: str) -> bool:
    if isinstance(value, dict):
        if key in value:
            return True
        return any(contains_key(v, key) for v in value.values())
    if isinstance(value, list):
        return any(contains_key(v, key) for v in value)
    return False


def duplicates(values: list[Any]) -> list[Any]:
    seen: list[Any] = []
    dup: list[Any] = []
    for value in values:
        if value in seen and value not in dup:
            dup.append(value)
        seen.append(value)
    return dup


def dedupe(values: list[Any]) -> list[Any]:
    out: list[Any] = []
    for value in values:
        if value not in out:
            out.append(value)
    return out


CONDITION_TOKEN_RE = re.compile(
    r"""
    (?P<SPACE>\s+)
  | (?P<GLOBAL>@[A-Za-z_][A-Za-z0-9_]*)
  | (?P<FIELD>[a-z_][a-z0-9_]*\.default)
  | (?P<STRING>"[^"\\]*(?:\\.[^"\\]*)*"|'[^'\\]*(?:\\.[^'\\]*)*')
  | (?P<BOOL>\btrue\b|\bfalse\b)
  | (?P<NUMBER>\b\d+(?:\.\d+)?\b)
  | (?P<OP>==|!=|>=|<=|>|<|&&|\|\||!)
  | (?P<LPAREN>\()
  | (?P<RPAREN>\))
  | (?P<BARE>[A-Za-z_][A-Za-z0-9_./-]*)
  | (?P<MISMATCH>.)
    """,
    re.VERBOSE,
)


def tokenize_condition(expr: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(expr):
        match = CONDITION_TOKEN_RE.match(expr, pos)
        if not match:
            raise ValueError(expr[pos:])
        typ = match.lastgroup or "MISMATCH"
        tok = match.group(typ)
        pos = match.end()
        if typ == "SPACE":
            continue
        if typ == "MISMATCH":
            raise ValueError(tok)
        tokens.append((typ, tok))
    return tokens


def option_to_symbol(value: Any) -> str:
    text = str(value).upper()
    text = re.sub(r"[^A-Z0-9_]", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    if not text:
        text = "EMPTY"
    if text[0].isdigit():
        text = f"V_{text}"
    return text


def option_compatible(ftype: Any, option: Any, default: Any) -> bool:
    if ftype in {"int", "hex", "uint8", "uint16", "uint32"}:
        return isinstance(option, int) and not isinstance(option, bool)
    if ftype == "bool":
        return isinstance(option, bool)
    if ftype == "float":
        return isinstance(option, (int, float)) and not isinstance(option, bool)
    if ftype == "string":
        return isinstance(option, str)
    if ftype == "enum":
        if default is None:
            return isinstance(option, (str, int, float, bool))
        return isinstance(option, type(default))
    return True


def dump_yaml(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8", newline="\n")


def expand_entry_files(files: list[Path]) -> list[Path]:
    """根据 board.meta.mcu_ref 自动补入 MCU 外设 YAML。

    用户通常只传 boards.yaml，但 Kconfig 需要输出 Kconfig.uart/spi/i2c 等
    外设文件，board 的 meta.mcu_ref 正好描述了 MCU 外设文件位置。三个阶段必须
    使用同一套入口扩展，否则 hw_kconfig_map.json 里的外设路径会在 resolved 树中
    找不到。
    """

    result: list[Path] = []
    for file in files:
        resolved = Path(file).resolve()
        if resolved not in result:
            result.append(resolved)
        try:
            root = yaml.load(resolved.read_text(encoding="utf-8"), Loader=HardwareYamlLoader)
        except Exception:
            continue
        meta = root.get("meta") if isinstance(root, dict) else None
        if isinstance(meta, dict) and meta.get("mcu_ref"):
            mcu_ref = str(meta["mcu_ref"])
            relative_path = PureWindowsPath(mcu_ref)
            mcu_path = mcu_ref if relative_path.anchor else relative_path.as_posix()
            mcu_file = (resolved.parent / mcu_path).resolve()
            if mcu_file.exists() and mcu_file not in result:
                result.insert(0, mcu_file)
    return result


def merge_resolved_roots(roots: dict[str, Any]) -> dict[str, Any]:
    """Fold every entry file's resolved tree into the single tree the generator uses.

    A single root is returned as-is so top-level sections the toolchain does not
    know about yet are not dropped; merging is what would discard them.
    """

    if len(roots) == 1:
        return next(iter(roots.values()))
    merged: dict[str, Any] = {"meta": {}, "peripherals": {}, "devices": {}, "templates": {}}
    for root in roots.values():
        if not isinstance(root, dict) or root.get("$type") == "cpu_preset":
            continue
        if isinstance(root.get("meta"), dict):
            merged["meta"].update(root["meta"])
        for key in ("peripherals", "devices", "templates"):
            if isinstance(root.get(key), dict):
                merged[key].update(root[key])
    return merged


def supports_color() -> bool:
    return sys.stdout.isatty() or os.environ.get("WT_SESSION") or os.environ.get("ANSICON")


def color(text: str, code: str, enabled: bool) -> str:
    if not enabled:
        return text
    return f"\033[{code}m{text}\033[0m"


def find_line_for_path(file: str, yaml_path: str) -> int | None:
    """尽量把 YAML 路径转换成行号。

    PyYAML 的 safe_load 不保留行号。为了不引入 ruamel.yaml 之类的重依赖，
    这里采用轻量级启发式：取 YAML 路径最后几个键，在文件中搜索最可能的
    `key:` 行。它不是完整 YAML parser，但对定位字段/资源/继承节点很有效。
    """
    if not yaml_path:
        return None
    try:
        lines = Path(file).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    parts = [p.replace("~1", "/").replace("~0", "~") for p in yaml_path.strip("/").split("/") if p]
    container_keys = {"fields", "resources", "devices", "peripherals", "templates", "default", "options"}
    candidates = [p for p in parts if not p.startswith("$") and p not in container_keys]
    if not candidates:
        return None

    # 先定位最外层实例，再在实例之后找目标字段。这样同名 pwr_pin/rst_pin
    # 出现在多个设备时，不会总是跳到第一个设备。
    start_line = 1
    if len(candidates) >= 2:
        outer = candidates[0]
        outer_pattern = re.compile(rf"^\s*{re.escape(outer)}\s*:")
        for index, line in enumerate(lines, 1):
            if outer_pattern.search(line):
                start_line = index
                break

    target_key = candidates[-1]
    target_pattern = re.compile(rf"^\s*{re.escape(target_key)}\s*:")
    for index in range(start_line - 1, len(lines)):
        if target_pattern.search(lines[index]):
            return index + 1

    for key in reversed(candidates[-4:]):
        pattern = re.compile(rf"^\s*{re.escape(key)}\s*:")
        for index in range(start_line - 1, len(lines)):
            if pattern.search(lines[index]):
                return index + 1
    return None


def print_text_report(report: ValidationReport, *, max_errors: int = 0, no_color: bool = False) -> None:
    use_color = supports_color() and not no_color
    printed_errors = 0
    grouped: dict[str, list[Diagnostic]] = {}
    for diag in report.diagnostics:
        grouped.setdefault(diag.file, []).append(diag)

    for file, diagnostics in grouped.items():
        print(color(f"\n{file}", "1;37", use_color))
        for diag in diagnostics:
            if diag.level == "Error":
                printed_errors += 1
                if max_errors and printed_errors > max_errors:
                    continue
            level_style = "1;31" if diag.level == "Error" else "1;33"
            # 等级标签使用 ASCII，避免 Windows 控制台编码不是 UTF-8 时把中文标题
            # 打成乱码；具体解释仍保留在 message 和代码注释里。
            level_name = "ERROR" if diag.level == "Error" else "WARN"
            line_no = find_line_for_path(diag.file, diag.path)
            location = diag.path or "/"
            if line_no:
                location = f"line {line_no}, {location}"
            print(f"  {color(level_name, level_style, use_color)} {color(diag.code, '36', use_color)} {location}")
            print(f"    {diag.message}")
            if line_no:
                print(f"    -> {diag.file}:{line_no}")

    summary = f"Validation finished: {len(report.errors)} error(s), {len(report.warnings)} warning(s)."
    print(color(summary, "1;31" if report.errors else "1;32", use_color),
          file=sys.stderr if report.errors else sys.stdout)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate hardware-description YAML before Kconfig conversion.")
    parser.add_argument("files", nargs="+", help="YAML files to validate.")
    parser.add_argument("--json", action="store_true", help="Print diagnostics as JSON.")
    parser.add_argument("--dump-resolved", metavar="PATH", help="Write resolved YAML tree for the requested files.")
    parser.add_argument("--max-errors", type=int, default=0,
                        help="Stop printing text output after N errors; 0 means no limit.")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI colored text output.")
    parser.add_argument("--strict", action="store_true", help="Treat all spec-level recommendations as hard errors.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    # 与 Kconfig 生成器采用同一套入口扩展，否则 --dump-resolved 产出的树会缺
    # 少 meta.mcu_ref 指向的整棵外设子树，下游 --from-resolved 静默少生成符号。
    entry_files = expand_entry_files([Path(p) for p in args.files])
    validator = HardwareYamlValidator(entry_files, strict=args.strict)
    report = validator.validate()

    if args.dump_resolved:
        try:
            dump_yaml(Path(args.dump_resolved), merge_resolved_roots(validator.resolved_roots))
        except OSError as exc:
            print(f"cannot write --dump-resolved {args.dump_resolved}: {exc}", file=sys.stderr)
            return 3

    if args.json:
        print(json.dumps([d.as_dict() for d in report.diagnostics], ensure_ascii=False, indent=2))
    else:
        print_text_report(report, max_errors=args.max_errors, no_color=args.no_color)

    if report.errors:
        return 1
    if report.warnings:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
