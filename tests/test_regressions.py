"""Regression tests for defects found by the multi-agent audit.

Each test names the behaviour that used to be wrong, so a fix cannot silently
back-slide. Run with:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import io
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

try:
    import kconfiglib

    HAVE_KCONFIGLIB = True
except ImportError:
    HAVE_KCONFIGLIB = False

BOARDS_YAML = REPO_ROOT / "boards.yaml"


def write_fixture(name: str, text: str) -> Path:
    directory = Path(tempfile.mkdtemp(prefix="kyte-fix-"))
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def run_validator(path: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "yaml_validator.py"), str(path), *extra],
        cwd=path.parent,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    )


def run_generator(path: Path, out_dir: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "yaml_to_kconfig.py"), str(path), "-o", str(out_dir), *extra],
        cwd=path.parent,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    )


class TestCpuPresets(unittest.TestCase):
    def test_each_cortex_m_core_has_a_reusable_preset(self) -> None:
        from mcu_cpu import CORTEX_M_PROFILES
        from yaml_validator import HardwareYamlValidator

        with tempfile.TemporaryDirectory() as directory:
            chip = Path(directory).resolve() / "chip.yaml"
            shutil.copytree(REPO_ROOT / "cpu_presets", chip.parent / "cpu_presets")
            for core in CORTEX_M_PROFILES:
                with self.subTest(core=core):
                    name = core.lower().replace("+", "plus")
                    chip.write_text(
                        "$type: mcu_peripherals\n"
                        "meta:\n  cpu:\n"
                        f'    $extends: "cpu_presets/{name}.yaml#/meta/cpu"\n'
                        "peripherals: {}\n",
                        encoding="utf-8",
                    )
                    validator = HardwareYamlValidator([chip], strict=True)
                    report = validator.validate()
                    self.assertEqual(report.diagnostics, [])
                    cpu = validator.resolved_roots[str(chip)]["meta"]["cpu"]
                    self.assertEqual(cpu, {"core": core})

    def test_local_cpu_overrides_are_validated_after_inheritance(self) -> None:
        from yaml_validator import HardwareYamlValidator, merge_resolved_roots

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            preset = root / "preset.yaml"
            preset.write_text("$type: cpu_preset\nmeta:\n  cpu: {core: Cortex-M4, fpu: single}\n", encoding="utf-8")
            chip = root / "chip.yaml"
            inherited = (
                "$type: mcu_peripherals\nperipherals: {}\n"
                "meta:\n  cpu:\n    $extends: 'preset.yaml#/meta/cpu'\n"
            )
            chip.write_text(inherited + "    fpu: none\n", encoding="utf-8")
            validator = HardwareYamlValidator([chip, preset], strict=True)
            self.assertEqual(validator.validate().diagnostics, [])
            cpu = merge_resolved_roots(validator.resolved_roots)["meta"]["cpu"]
            self.assertEqual(cpu, {"core": "Cortex-M4", "fpu": "none"})

            chip.write_text(inherited + "    fpu: double\n", encoding="utf-8")
            report = HardwareYamlValidator([chip], strict=True).validate()
            self.assertEqual([(error.code, error.path) for error in report.errors], [("F013", "/meta/cpu/fpu")])


class TestCpuToolchainOptions(unittest.TestCase):
    def test_cortex_m55_mve_linker_variants_and_iar_limit(self) -> None:
        from mcu_cpu import parse_cpu

        for fpu, mve, armlink_suffix, iar_suffix in (
            ("none", "none", ".no_mve.no_fp", ".no_mve"),
            ("none", "integer", ".no_fp", None),
            ("double", "none", ".no_mve", ".no_mve"),
            ("double", "integer", ".no_mvefp", None),
            ("double", "float", "", ""),
        ):
            with self.subTest(fpu=fpu, mve=mve):
                flags = parse_cpu({"cpu": {"core": "Cortex-M55", "fpu": fpu, "mve": mve}}).cmake_variables()
                self.assertEqual(flags["CPU_ARMCLANG_LINK_OPTIONS"], f"--cpu=Cortex-M55{armlink_suffix}")
                if iar_suffix is None:
                    self.assertEqual(flags["CPU_IAR_COMPILE_OPTIONS"], "")
                    self.assertEqual(flags["CPU_IAR_LINK_OPTIONS"], "")
                    self.assertIn("integer-only", flags["CPU_IAR_UNSUPPORTED_REASON"])
                else:
                    self.assertTrue(flags["CPU_IAR_LINK_OPTIONS"].startswith(f"--cpu=Cortex-M55{iar_suffix};"))
                    self.assertEqual(flags["CPU_IAR_UNSUPPORTED_REASON"], "")

    def test_iar_distinguishes_fpu_instructions_from_float_calling_convention(self) -> None:
        from mcu_cpu import parse_cpu

        for abi, fpu, aapcs in (("soft", "none", "std"), ("softfp", "FPv5_SP", "std"), ("hard", "FPv5_SP", "vfp")):
            with self.subTest(abi=abi):
                flags = parse_cpu({"cpu": {"core": "Cortex-M7", "fpu": "single", "float_abi": abi}}).cmake_variables()
                target = f"--cpu=Cortex-M7;--fpu={fpu}"
                self.assertEqual(flags["CPU_IAR_COMPILE_OPTIONS"], f"{target};--aapcs={aapcs}")
                self.assertEqual(flags["CPU_IAR_LINK_OPTIONS"], target)
                armlink_cpu = "Cortex-M7.no_fp" if abi == "soft" else "Cortex-M7.fp.sp"
                self.assertEqual(flags["CPU_ARMCLANG_LINK_OPTIONS"], f"--cpu={armlink_cpu}")


class TestPortableInputAndOutputPaths(unittest.TestCase):
    def test_relative_references_accept_both_path_separators(self) -> None:
        from yaml_validator import expand_entry_files, normalize_ref

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            mcu = root / "mcu files" / "芯片.yaml"
            mcu.parent.mkdir()
            mcu.touch()
            board = root / "board.yaml"
            board.write_text("meta:\n  mcu_ref: 'mcu files\\芯片.yaml'\n", encoding="utf-8")
            for path in ("mcu files/芯片.yaml", "mcu files\\芯片.yaml"):
                with self.subTest(path=path):
                    target = normalize_ref(f"{path}#/peripherals/uart1", board)
                    self.assertEqual(target.file, mcu)
                    self.assertEqual(target.yaml_path, "/peripherals/uart1")
            self.assertEqual(expand_entry_files([board]), [mcu, board])

    def test_references_reject_anchored_paths_on_any_host(self) -> None:
        from yaml_validator import normalize_ref

        for path in ("/mcu.yaml", "C:/mcu.yaml", "C:mcu.yaml", r"\mcu.yaml", r"\\server\share\mcu.yaml"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                normalize_ref(f"{path}#/peripherals/uart1", BOARDS_YAML)

    def test_peripheral_kind_board_keeps_both_output_files(self) -> None:
        from yaml_to_kconfig import generate_kconfig

        definition = {"presence": "optional", "configurable": True, "default": "disabled"}
        tree = {
            "peripherals": {"board1": {**definition, "meta": {"kind": "board"}}},
            "devices": {"dev": {**definition, "meta": {"kind": "device"}}},
        }
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            result = generate_kconfig(tree, out)
            top = (out / "Kconfig").read_text(encoding="utf-8")
            for symbol in ("MCU_BOARD1_ENABLE", "BOARD_DEV_ENABLE"):
                with self.subTest(symbol=symbol):
                    file_name = result.symbol_map[symbol]["file"]
                    self.assertIn(f'source "{file_name}"', top)
                    self.assertIn(f"config {symbol}", (out / file_name).read_text(encoding="utf-8"))

    def test_nonportable_kind_reports_error_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "resolved.yaml"
            source.write_text('peripherals: {uart1: {meta: {kind: "bad:name"}}}\n', encoding="utf-8")
            output = root / "output"
            proc = run_generator(source, output, "--from-resolved")
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("meta.kind 'bad:name' cannot be used in a Kconfig filename", proc.stderr)
            self.assertFalse(output.exists())


class TestNoGlobalPyYamlMutation(unittest.TestCase):
    """`HardwareYamlLoader` used to edit PyYAML's shared implicit-resolver table,
    which made `yaml.safe_load('a: true')` return the string 'true' for every
    importer in the process."""

    def test_import_leaves_default_loader_alone(self) -> None:
        import yaml

        before = yaml.safe_load("a: true")["a"]
        import yaml_validator  # noqa: F401

        self.assertIs(yaml.safe_load("a: true")["a"], before)
        self.assertEqual(yaml.safe_dump({"a": True}).strip(), "a: true")

    def test_hardware_loader_still_keeps_yaml_12_booleans(self) -> None:
        import yaml
        import yaml_validator

        loader = yaml_validator.HardwareYamlLoader
        self.assertIs(yaml.load("a: true", Loader=loader)["a"], True)
        self.assertEqual(yaml.load("a: off", Loader=loader)["a"], "off")
        self.assertEqual(yaml.load("a: no", Loader=loader)["a"], "no")


class TestEnumOptionSymbolCollisions(unittest.TestCase):
    """Options that sanitize to the same Kconfig symbol used to pass validation
    and then emitted several identical `config` blocks inside one `choice`."""

    YAML = """
$type: board
meta: {name: collide, version: "1", type: board}
devices:
  dev_0:
    meta: {kind: uart_device}
    presence: always
    configurable: true
    default: enabled
    fields:
      mode:
        type: enum
        presence: always
        configurable: true
        default: "a-b"
        options: [ "a-b", "a_b", "a b" ]
"""

    def test_validator_rejects_colliding_options(self) -> None:
        path = write_fixture("collide.yaml", self.YAML)
        proc = run_validator(path)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("FLD016", proc.stdout + proc.stderr)

    def test_generator_refuses_to_emit_duplicate_choice_symbols(self) -> None:
        path = write_fixture("collide.yaml", self.YAML)
        out = path.parent / "out"
        proc = run_generator(path, out)
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        if out.exists():
            text = "\n".join(p.read_text(encoding="utf-8") for p in out.glob("Kconfig*"))
            self.assertLessEqual(text.count("config BOARD_DEV_0_MODE_A_B"), 1)


class TestReferenceCycles(unittest.TestCase):
    """Two devices whose `peripheral_ref.$ref` pointed at each other exhausted the
    recursion limit and printed a traceback instead of the diagnostics."""

    YAML = """
$type: board
meta: {name: cyc, version: "1", type: board}
devices:
  dev_a:
    meta: {kind: x}
    presence: always
    configurable: true
    default: enabled
    bus_binding:
      peripheral_ref:
        $ref: "#/devices/dev_b"
  dev_b:
    meta: {kind: y}
    presence: always
    configurable: true
    default: enabled
    bus_binding:
      peripheral_ref:
        $ref: "#/devices/dev_a"
"""

    def test_mutual_ref_reports_errors_without_crashing(self) -> None:
        path = write_fixture("cycle.yaml", self.YAML)
        proc = run_validator(path)
        combined = proc.stdout + proc.stderr
        self.assertNotIn("Traceback", combined)
        self.assertNotIn("RecursionError", combined)
        self.assertEqual(proc.returncode, 1, combined)
        self.assertTrue(
            "R006" in combined or "R007" in combined,
            f"expected a circular/depth reference error, got:\n{combined}",
        )


class TestConditionLiteralsStayQuoted(unittest.TestCase):
    """`label.default == "drv_gps"` used to be emitted as
    `... && BOARD_DEV_0_LABEL == drv_gps`, which is not parseable Kconfig."""

    YAML = """
$type: board
meta: {name: cond, version: "1", type: board}
devices:
  dev_0:
    meta: {kind: uart_device}
    presence: always
    configurable: true
    default: enabled
    fields:
      label:
        type: string
        presence: always
        configurable: true
        default: "drv_gps"
      gate:
        type: bool
        presence: conditional
        condition: 'label.default == "drv_gps"'
        configurable: true
        default: false
"""

    def test_string_comparison_is_emitted_as_a_quoted_literal(self) -> None:
        path = write_fixture("cond.yaml", self.YAML)
        self.assertEqual(run_validator(path).returncode, 0)
        out = path.parent / "out"
        self.assertEqual(run_generator(path, out).returncode, 0)
        text = (out / "Kconfig.board").read_text(encoding="utf-8")
        self.assertIn('BOARD_DEV_0_LABEL == "drv_gps"', text)
        self.assertNotIn("== drv_gps\n", text)

    @unittest.skipUnless(HAVE_KCONFIGLIB, "kconfiglib not installed")
    def test_reference_config_generated_by_kconfiglib_validates_and_exports(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kyte 硬件配置 ") as directory:
            work = Path(directory)
            proc = run_generator(BOARDS_YAML, work, "--strict")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            # The generated Kconfig sources its siblings by bare relative name.
            previous = os.getcwd()
            os.chdir(work)
            try:
                with contextlib.redirect_stderr(io.StringIO()) as captured:
                    parsed = kconfiglib.Kconfig()
                    parsed.write_config()
            finally:
                os.chdir(previous)
            self.assertTrue(parsed.defined_syms)
            self.assertEqual(captured.getvalue().strip(), "", "kconfiglib reported warnings")

            export = work / "导出"
            proc = subprocess.run(
                [
                    sys.executable, str(REPO_ROOT / "config_validator.py"), str(work / ".config"),
                    "--map", str(work / "hw_kconfig_map.json"), "--yaml-entry", str(BOARDS_YAML),
                    "-o", str(export),
                ],
                cwd=work,
                capture_output=True,
                encoding="utf-8",
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual({path.name for path in export.iterdir()}, {"hw_config.h", "hw_config.json", "hw_config.cmake"})
            cmake = (export / "hw_config.cmake").read_text(encoding="utf-8")
            self.assertIn('set(HW_CPU_ARCH "armv7e-m")', cmake)
            self.assertIn('set(HW_CPU_MPU "ON")', cmake)
            self.assertIn('set(HW_CPU_ICACHE "OFF")', cmake)
            options = "-mcpu=cortex-m4;-mthumb;-mfpu=fpv4-sp-d16;-mfloat-abi=softfp"
            self.assertIn(f'set(HW_CPU_GNU_COMPILE_OPTIONS "{options}")', cmake)
            self.assertIn(f'set(HW_CPU_GNU_LINK_OPTIONS "{options}")', cmake)
            self.assertIn(f'set(HW_CPU_ARMCLANG_COMPILE_OPTIONS "--target=arm-arm-none-eabi;{options}")', cmake)
            self.assertIn('set(HW_CPU_ARMCLANG_LINK_OPTIONS "--cpu=Cortex-M4")', cmake)
            iar_target = "--cpu=Cortex-M4;--fpu=VFPv4_sp"
            self.assertIn(f'set(HW_CPU_IAR_COMPILE_OPTIONS "{iar_target};--aapcs=std")', cmake)
            self.assertIn(f'set(HW_CPU_IAR_LINK_OPTIONS "{iar_target}")', cmake)
            self.assertIn('set(HW_CPU_IAR_UNSUPPORTED_REASON "")', cmake)
            self.assertIn("function(kyte_configure_firmware target)", cmake)
            for path in export.iterdir():
                with self.subTest(file=path.name):
                    self.assertNotIn(b"\r\n", path.read_bytes())


class TestTemplatePlaceholdersDoNotDisableChecks(unittest.TestCase):
    """A template's legal `$ref: null` placeholder used to make the validator skip
    every resolved-stage check for the whole file, so duplicated `kconfig_symbol`
    values passed with '0 error(s)' and only crashed later in the generator."""

    YAML = """
$type: standalone
meta: {name: ph, version: "1", type: standalone}
templates:
  base_i2c_device:
    meta:
      kind: i2c_device
      bus_type: i2c
    presence: optional
    configurable: true
    default: disabled
    bus_binding:
      peripheral_ref:
        $ref: null
        $override: {}
peripherals:
  i2c1:
    meta:
      kind: i2c
    presence: optional
    configurable: true
    default: disabled
devices:
  sensor_a:
    $extends: "#/templates/base_i2c_device"
    meta: {kind: i2c_device}
    presence: optional
    configurable: true
    default: disabled
    kconfig_symbol: SHARED_DUPLICATE_SYMBOL
  sensor_b:
    $extends: "#/templates/base_i2c_device"
    meta: {kind: i2c_device}
    presence: optional
    configurable: true
    default: disabled
    kconfig_symbol: SHARED_DUPLICATE_SYMBOL
"""

    def test_duplicate_symbols_are_still_reported(self) -> None:
        path = write_fixture("placeholder.yaml", self.YAML)
        proc = run_validator(path)
        combined = proc.stdout + proc.stderr
        self.assertIn("FLD016", combined, combined)
        self.assertIn("SHARED_DUPLICATE_SYMBOL", combined, combined)
        self.assertEqual(proc.returncode, 1, combined)


class TestOverriddenPeripheralRefIsValidated(unittest.TestCase):
    """`bus_binding.peripheral_ref` was only checked for `meta.kind`, so an
    `$override` that produced an illegal `presence` or an out-of-range `default`
    passed with "0 errors" and blew up later in the generator."""

    HEAD = """
$type: standalone
templates:
  base_dev:
    meta: {kind: board_device}
    presence: optional
    configurable: true
    default: disabled
peripherals:
  uart1:
    meta: {kind: uart}
    presence: optional
    configurable: true
    default: disabled
    fields:
      baud:
        type: int
        presence: @PRESENCE@
        configurable: true
        default: 1
        range: [0, 7]
devices:
  gps:
    $extends: "#/templates/base_dev"
    meta: {kind: uart_device}
    presence: optional
    configurable: true
    default: disabled
    bus_binding:
      peripheral_ref:
        $ref: "#/peripherals/uart1"
@OVERRIDE@
"""

    OVERRIDE = """        $override:
          baud:
            default: 500
"""

    def _run(self, presence: str = "always", override: str = "") -> tuple[int, str]:
        text = self.HEAD.replace("@PRESENCE@", presence).replace("@OVERRIDE@", override)
        path = write_fixture("pref.yaml", text)
        proc = run_validator(path)
        return proc.returncode, proc.stdout + proc.stderr

    def test_out_of_range_override_is_reported(self) -> None:
        code, output = self._run(override=self.OVERRIDE)
        self.assertEqual(code, 1, output)
        self.assertIn("/devices/gps/bus_binding/peripheral_ref/fields/baud/default", output)

    def test_illegal_presence_from_override_is_reported(self) -> None:
        code, output = self._run(presence="bogus", override=self.OVERRIDE)
        self.assertEqual(code, 1, output)
        self.assertIn("PR001", output)

    def test_unreferenced_violation_is_not_reported_twice(self) -> None:
        # Without $override the expanded node is a verbatim copy of the
        # peripheral, which is already checked at its own canonical path.
        code, output = self._run(presence="bogus")
        self.assertEqual(code, 1, output)
        self.assertEqual(output.count("PR001"), 1, output)
        self.assertIn("/peripherals/uart1/fields/baud/presence", output)


class TestSelectForPeripheralWithoutSymbolName(unittest.TestCase):
    """A device bound to a peripheral that does not declare its own
    `kconfig_symbol` emitted no `select`, so enabling the device never enabled
    the peripheral -- and post-validation missed the same thing, exporting a
    contradictory .config happily."""

    YAML = """
$type: standalone
meta:
  name: selboard
  version: "1"
  type: standalone
  mcu_family: STM32F4
templates:
  base_dev:
    meta: {kind: board_device}
    presence: optional
    configurable: true
    default: disabled
peripherals:
  uart3:
    meta: {kind: uart}
    presence: optional
    configurable: true
    default: disabled
    fields:
      baud:
        type: int
        presence: always
        configurable: true
        default: 9600
        range: [0, 921600]
        options: [9600]
devices:
  modem:
    $extends: "#/templates/base_dev"
    meta: {kind: uart_device}
    presence: optional
    configurable: true
    default: disabled
    bus_binding:
      peripheral_ref:
        $ref: "#/peripherals/uart3"
"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.work = Path(tempfile.mkdtemp(prefix="kyte-select-"))
        cls.board = cls.work / "board.yaml"
        cls.board.write_text(cls.YAML, encoding="utf-8")
        proc = run_generator(cls.board, cls.work / "out")
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def test_device_enables_its_bound_peripheral(self) -> None:
        text = (self.work / "out" / "Kconfig.board").read_text(encoding="utf-8")
        block = text.split("config BOARD_MODEM_ENABLE", 1)
        self.assertTrue(len(block) > 1, text)
        self.assertIn("select STM32F4_UART3_ENABLE", block[1].split("endmenu")[0])

    def test_selected_symbol_is_actually_defined(self) -> None:
        emitted = "\n".join(
            p.read_text(encoding="utf-8") for p in (self.work / "out").glob("Kconfig*")
        )
        self.assertIn("config STM32F4_UART3_ENABLE", emitted, "select would dangle")

    def test_post_validation_rejects_disabled_select_target(self) -> None:
        cfg = self.work / "bad.config"
        cfg.write_text(
            "CONFIG_BOARD_MODEM_ENABLE=y\nCONFIG_STM32F4_UART3_ENABLE=n\n", encoding="utf-8"
        )
        proc = subprocess.run(
            [
                sys.executable, str(REPO_ROOT / "config_validator.py"), str(cfg),
                "--map", str(self.work / "out" / "hw_kconfig_map.json"),
                "--yaml-entry", str(self.board),
                "-o", str(self.work / "export"),
            ],
            cwd=self.work,
            capture_output=True,
            encoding="utf-8",
            timeout=120,
        )
        combined = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 1, combined)
        self.assertIn("PostDeviceEnableSelectsPeripheral", combined)
        self.assertFalse(
            (self.work / "export" / "hw_config.h").exists(),
            "a .config violating select must not be exported",
        )


class TestOverrideCanTargetResources(unittest.TestCase):
    """`$override` only looked inside `fields:`, so overriding a peripheral
    resource raised O005 even though the name exists in the expanded target."""

    YAML = """
$type: standalone
templates:
  base_dev:
    meta: {kind: board_device}
    presence: optional
    configurable: true
    default: disabled
peripherals:
  uart1:
    meta: {kind: uart}
    presence: optional
    configurable: true
    default: disabled
    resources:
      dma_tx:
        type: int
        presence: optional
        configurable: true
        default: 1
        range: [0, 7]
    fields:
      baud_rate:
        type: int
        presence: always
        configurable: true
        default: 115200
        range: [1200, 921600]
devices:
  gps:
    $extends: "#/templates/base_dev"
    meta: {kind: uart_device}
    presence: optional
    configurable: true
    default: disabled
    bus_binding:
      peripheral_ref:
        $ref: "#/peripherals/uart1"
        $override:
          dma_tx:
@TARGET@
"""

    def _resolve(self, target: str) -> dict:
        path = write_fixture("ovr.yaml", self.YAML.replace("@TARGET@", target))
        dump = path.parent / "resolved.yaml"
        proc = run_validator(path, "--dump-resolved", str(dump))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        import yaml

        with dump.open(encoding="utf-8") as handle:
            return yaml.safe_load(handle)

    def test_resource_override_is_applied_keywise(self) -> None:
        root = self._resolve("            default: 3")
        dma = root["devices"]["gps"]["bus_binding"]["peripheral_ref"]["resources"]["dma_tx"]
        self.assertEqual(dma["default"], 3)
        self.assertEqual(dma["range"], [0, 7], "unmentioned attributes must survive")

    def test_unknown_name_still_reports_o005(self) -> None:
        path = write_fixture("ovr.yaml", self.YAML.replace("@TARGET@", "            default: 3"))
        broken = path.read_text(encoding="utf-8").replace("          dma_tx:", "          nope:")
        path.write_text(broken, encoding="utf-8")
        proc = run_validator(path)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("O005", proc.stdout + proc.stderr)


class TestPresenceExemptionMarkers(unittest.TestCase):
    """PR005/PR008 *require* `$force_absent` / `$resurrect`, but PR011 then
    rejected the marker for still being present, so the spec-sanctioned presence
    transition could never be expressed."""

    TEMPLATE = """
$type: peripheral_types
templates:
  base_a:
    meta: {kind: uart}
    presence: always
    configurable: true
    default: enabled
    fields:
      baud:
        type: int
        presence: always
        configurable: true
        default: 115200
        range: [1, 1000000]
        options: [9600, 115200]
  base_child_a:
    $extends: "#/templates/base_a"
    fields:
      baud:
        presence: absent
@MARKER@
"""

    def _validate(self, marker: str) -> tuple[int, str]:
        path = write_fixture("presence.yaml", self.TEMPLATE.replace("@MARKER@", marker))
        proc = run_validator(path)
        return proc.returncode, proc.stdout + proc.stderr

    def test_marker_is_accepted_and_consumed(self) -> None:
        code, output = self._validate("        $force_absent: true")
        self.assertEqual(code, 0, output)
        self.assertNotIn("PR011", output)

    def test_transition_without_marker_still_errors(self) -> None:
        code, output = self._validate("")
        self.assertEqual(code, 1, output)
        self.assertIn("PR005", output)

    def test_marker_does_not_leak_into_resolved_dump(self) -> None:
        path = write_fixture(
            "presence.yaml", self.TEMPLATE.replace("@MARKER@", "        $force_absent: true")
        )
        dump = path.parent / "resolved.yaml"
        proc = run_validator(path, "--dump-resolved", str(dump))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("$force_absent", dump.read_text(encoding="utf-8"))


class TestConfigValueParsing(unittest.TestCase):
    def test_quoted_values_are_not_mojibake(self) -> None:
        from config_validator import parse_config_scalar

        self.assertEqual(parse_config_scalar('"é"'), "é")
        self.assertEqual(parse_config_scalar('"温度"'), "温度")
        self.assertEqual(parse_config_scalar('"C:\\new"'), "C:\new")
        self.assertEqual(parse_config_scalar('"a\\"b"'), 'a"b')
        # Malformed escapes must degrade to literal text, not raise.
        self.assertEqual(parse_config_scalar('"a\\u12"'), "a\\u12")
        self.assertEqual(parse_config_scalar('"\\uD800"'), "\\uD800")

    def test_exported_strings_escape_control_characters(self) -> None:
        from config_validator import escape_c_string

        self.assertEqual(escape_c_string("a\nb"), "a\\nb")
        self.assertEqual(escape_c_string("a\tb"), "a\\tb")
        self.assertNotIn("\n", escape_c_string("line1\nline2"))


class TestParentEnableChecks(unittest.TestCase):
    MAP = {
        "BOARD_LED_ENABLE": {
            "type": None,
            "default": "enabled",
            "field_path": "/devices/led",
            "file": "Kconfig.board",
        },
        "BOARD_LED_BLINK_ENABLE": {
            "type": "bool",
            "default": False,
            "field_path": "/devices/led/fields/blink_support",
            "file": "Kconfig.board",
        },
    }

    RESOLVED = {
        "meta": {},
        "peripherals": {},
        "templates": {},
        "devices": {
            "led": {
                "presence": "always",
                "configurable": True,
                "default": "enabled",
                "fields": {
                    "blink_support": {
                        "type": "bool",
                        "presence": "always",
                        "configurable": True,
                        "default": False,
                    }
                },
            }
        },
    }

    def _validate(self, config_text: str) -> tuple[int, str, Path]:
        work = Path(tempfile.mkdtemp(prefix="kyte-cv-"))
        cfg = work / ".config"
        cfg.write_text(config_text, encoding="utf-8")
        resolved = work / "hw_resolved.yaml"
        import yaml

        resolved.write_text(
            yaml.safe_dump(self.RESOLVED, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        map_path = work / "hw_kconfig_map.json"
        map_path.write_text(json.dumps(self.MAP), encoding="utf-8")
        out_dir = work / "out"
        proc = subprocess.run(
            [
                sys.executable, str(REPO_ROOT / "config_validator.py"), str(cfg),
                "--map", str(map_path), "--resolved", str(resolved),
                "-o", str(out_dir),
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=120,
        )
        return proc.returncode, proc.stdout + proc.stderr, out_dir

    def test_child_enable_under_disabled_parent_is_an_error(self) -> None:
        code, output, out_dir = self._validate(
            "CONFIG_BOARD_LED_ENABLE=n\nCONFIG_BOARD_LED_BLINK_ENABLE=y\n"
        )
        self.assertEqual(code, 1, output)
        self.assertIn("PostParentEnableSatisfied", output)
        self.assertIn("BOARD_LED_ENABLE", output)
        self.assertFalse(
            (out_dir / "hw_config.h").exists(),
            "a contradictory .config must not be exported to hw_config.h",
        )

    def test_consistent_enable_hierarchy_passes(self) -> None:
        code, output, _out_dir = self._validate(
            "CONFIG_BOARD_LED_ENABLE=y\nCONFIG_BOARD_LED_BLINK_ENABLE=n\n"
        )
        self.assertEqual(code, 0, output)

    def test_non_boolean_choice_option_value_is_reported(self) -> None:
        from config_validator import ConfigValue, ExpectedSymbol, Report, check_enum_choices

        report = Report()
        enum = ExpectedSymbol(
            symbol="MCU_UART_PARITY",
            yaml_path="/peripherals/uart1/fields/parity",
            node=None,
            type="enum",
            default="none",
            file="Kconfig.uart",
            emission="enum",
            options=["none", "odd"],
            configurable=True,
            presence="always",
        )
        odd = ExpectedSymbol(
            symbol="MCU_UART_PARITY_ODD",
            yaml_path="/peripherals/uart1/fields/parity",
            node=None,
            type=None,
            default=None,
        )
        check_enum_choices(
            report,
            {enum.symbol: enum, odd.symbol: odd},
            {odd.symbol: ConfigValue(symbol=odd.symbol, value=1, line=3, raw="1")},
        )
        self.assertTrue(
            any("PostBoolValue" in str(d.__dict__) for d in report.diagnostics),
            [d.__dict__ for d in report.diagnostics],
        )


if __name__ == "__main__":
    unittest.main()
