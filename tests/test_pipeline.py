"""End-to-end invariants for the yaml2Kconfig toolchain.

Run from the repository root:

    python3 -m unittest discover -s tests

Only stdlib + PyYAML are required. Generation happens once per process and the
artifacts are shared read-only by every test class.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

BOARDS_YAML = REPO_ROOT / "boards.yaml"
ENTRY_FILES = [BOARDS_YAML, REPO_ROOT / "stm32f407.yaml"]


def run_tool(script: str, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / script), *argv],
        cwd=REPO_ROOT,
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
        timeout=120,
    )


@contextlib.contextmanager
def quiet():
    """Swallow the tools' chatty stdout/stderr so tests stay readable."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


class Artifacts:
    """Resolved tree + generated Kconfig set, built once and reused."""

    _instance: "Artifacts | None" = None

    def __init__(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="kyte-tests-"))
        import yaml
        import yaml_validator
        import yaml_to_kconfig

        with quiet():
            # Canonical tree: exactly what `yaml_to_kconfig.py boards.yaml`
            # consumes, including the MCU file pulled in via meta.mcu_ref.
            self.merged = yaml_to_kconfig.load_resolved_from_yaml([BOARDS_YAML])

            validator = yaml_validator.HardwareYamlValidator(list(ENTRY_FILES), strict=False)
            report = validator.validate()
            if report.errors:
                raise AssertionError([d.format() for d in report.errors])
            root = validator.resolved_roots[str(BOARDS_YAML.resolve())]

            # Persist through the documented --dump-resolved path, then read it
            # back: the generator must accept what the validator emits.
            self.resolved_path = self.tmp / "hw_resolved.yaml"
            yaml_validator.dump_yaml(self.resolved_path, root)
            with self.resolved_path.open(encoding="utf-8") as handle:
                self.resolved = yaml.safe_load(handle)
            self.roundtrip_equal = self.resolved == root

            self.kconfig_dir = self.tmp / "kconfig"
            self.gen = yaml_to_kconfig.generate_kconfig(self.merged, self.kconfig_dir)

        self.map = json.loads((self.kconfig_dir / "hw_kconfig_map.json").read_text(encoding="utf-8"))

    @classmethod
    def get(cls) -> "Artifacts":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def teardown(cls) -> None:
        if cls._instance is not None:
            shutil.rmtree(cls._instance.tmp, ignore_errors=True)
            cls._instance = None


def tearDownModule() -> None:
    Artifacts.teardown()


def config_symbols(text: str) -> list[str]:
    return re.findall(r"^\s*config\s+(\S+)", text, re.M)


class GeneratedOutputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.a = Artifacts.get()

    def text(self) -> str:
        return "\n".join(
            p.read_text(encoding="utf-8")
            for p in sorted(self.a.kconfig_dir.glob("Kconfig*"))
        )


class TestValidation(GeneratedOutputTest):
    def test_reference_inputs_validate_clean(self) -> None:
        proc = run_tool("yaml_validator.py", *[str(p) for p in ENTRY_FILES])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_json_output_is_machine_readable(self) -> None:
        proc = run_tool("yaml_validator.py", "--json", str(BOARDS_YAML))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIsInstance(json.loads(proc.stdout), list)

    def test_json_diagnostic_preserves_unicode_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "不存在.yaml"
            proc = run_tool("yaml_validator.py", "--json", str(missing))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)[0]["file"], str(missing.resolve()))

    def test_resolved_dump_survives_roundtrip(self) -> None:
        self.assertTrue(
            self.a.roundtrip_equal,
            "yaml dumped by --dump-resolved does not reload to the same tree",
        )


class TestKconfigStructure(GeneratedOutputTest):
    def test_expected_files_are_emitted(self) -> None:
        names = {p.name for p in self.a.kconfig_dir.iterdir()}
        self.assertIn("Kconfig", names)
        self.assertIn("hw_kconfig_map.json", names)
        self.assertTrue(self.a.gen.files_written)

    def test_menu_and_endmenu_balance(self) -> None:
        text = self.text()
        opens = len(re.findall(r"^\s*menu\b", text, re.M))
        closes = len(re.findall(r"^\s*endmenu\b", text, re.M))
        self.assertEqual(opens, closes, "unbalanced menu/endmenu breaks the whole set")

    def test_choice_and_endchoice_balance(self) -> None:
        text = self.text()
        self.assertEqual(
            len(re.findall(r"^\s*choice\b", text, re.M)),
            len(re.findall(r"^\s*endchoice\b", text, re.M)),
        )

    def test_no_duplicate_config_symbols(self) -> None:
        symbols = config_symbols(self.text())
        dupes = sorted({s for s in symbols if symbols.count(s) > 1})
        self.assertFalse(dupes, f"symbols defined twice: {dupes}")

    def test_symbol_names_are_legal_kconfig(self) -> None:
        legal = re.compile(r"^[A-Z][A-Z0-9_]*$")
        bad = [s for s in config_symbols(self.text()) if not legal.match(s)]
        self.assertFalse(bad, f"illegal Kconfig symbol names: {bad}")

    def test_every_range_has_min_below_max(self) -> None:
        bad = []
        for line in self.text().splitlines():
            m = re.match(r"\s*range\s+(\S+)\s+(\S+)\s*$", line)
            if not m:
                continue

            def as_int(token: str) -> int | None:
                try:
                    return int(token, 0)
                except ValueError:
                    return None

            lo, hi = (as_int(t) for t in m.groups())
            if lo is not None and hi is not None and lo > hi:
                bad.append(line.strip())
        self.assertFalse(bad, f"`range` with lower bound above upper bound: {bad}")

    def test_choice_blocks_have_at_least_two_options(self) -> None:
        lines = self.text().splitlines()
        depth_options: list[int] = []
        bad: list[int] = []
        for index, line in enumerate(lines, start=1):
            stripped = line.strip()
            if stripped.startswith("choice"):
                depth_options.append(0)
            elif stripped.startswith("endchoice"):
                if depth_options and depth_options.pop() < 2:
                    bad.append(index)
            elif depth_options and (
                stripped.startswith("config ") or stripped.startswith("bool ")
            ):
                depth_options[-1] += 1
        self.assertFalse(bad, f"choice blocks with <2 options ending at lines: {bad}")


class TestDocumentedTwoStepPipeline(unittest.TestCase):
    def test_dump_then_from_resolved_matches_direct_generation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kyte 硬件配置 ") as directory:
            work = Path(directory)
            resolved = work / "hw_resolved.yaml"
            one_step = work / "one-step"
            two_step = work / "two-step"

            dumped = run_tool(
                "yaml_validator.py", str(BOARDS_YAML), "--dump-resolved", str(resolved)
            )
            self.assertEqual(dumped.returncode, 0, dumped.stdout + dumped.stderr)
            self.assertNotIn(b"\r\n", resolved.read_bytes())

            via_resolved = run_tool(
                "yaml_to_kconfig.py", str(resolved), "--from-resolved", "-o", str(two_step)
            )
            direct = run_tool("yaml_to_kconfig.py", str(BOARDS_YAML), "-o", str(one_step))
            self.assertEqual(via_resolved.returncode, 0, via_resolved.stdout + via_resolved.stderr)
            self.assertEqual(direct.returncode, 0, direct.stdout + direct.stderr)
            self.assertIn(str(one_step.resolve()), direct.stdout)

            self.assertEqual({p.name for p in two_step.iterdir()}, {p.name for p in one_step.iterdir()})
            for path in sorted(one_step.iterdir()):
                with self.subTest(file=path.name):
                    self.assertEqual((two_step / path.name).read_bytes(), path.read_bytes())
                    self.assertNotIn(b"\r\n", path.read_bytes())
            symbols = json.loads((one_step / "hw_kconfig_map.json").read_text(encoding="utf-8"))
            self.assertIn("BOARD_GPS_UART_BAUD_RATE", symbols)
            self.assertNotIn("BOARD_GPS_MODULE_UART_BAUD_RATE", symbols)


class TestSymbolMapConsistency(GeneratedOutputTest):
    """hw_kconfig_map.json is the only contract between the generator and
    config_validator.py, so its own shape has to hold regardless of how
    individual field types are rendered into Kconfig."""

    REQUIRED_KEYS = {"type", "default", "field_path", "file"}

    def test_every_entry_has_the_required_shape(self) -> None:
        bad = {
            symbol: sorted(self.REQUIRED_KEYS - set(entry))
            for symbol, entry in self.a.map.items()
            if not isinstance(entry, dict) or self.REQUIRED_KEYS - set(entry)
        }
        self.assertFalse(bad, f"map entries missing keys: {list(bad.items())[:5]}")

    def test_every_entry_points_at_an_emitted_file(self) -> None:
        emitted = {p.name for p in self.a.kconfig_dir.iterdir()}
        bad = sorted(
            {
                entry["file"]
                for entry in self.a.map.values()
                if entry["file"] not in emitted
            }
        )
        self.assertFalse(bad, f"map references files never generated: {bad}")

    def test_every_field_path_resolves_in_the_resolved_tree(self) -> None:
        import config_validator

        def resolve(path: str) -> bool:
            node: object = self.a.merged
            for part in path.strip("/").split("/"):
                if not isinstance(node, dict) or part not in node:
                    return False
                node = node[part]
            return True

        unresolved = []
        for symbol, entry in self.a.map.items():
            path = entry["field_path"]
            if not isinstance(path, str) or resolve(path):
                continue
            # `pin_part` symbols address one component of a pin dict, so the
            # final segment is virtual; config_validator maps it back to the
            # parent pin node the same way.
            if entry["type"] == "pin_part" and resolve(config_validator.parent_pin_path(path)):
                continue
            unresolved.append((symbol, path))
        self.assertFalse(
            unresolved,
            f"map symbols whose field_path is not in the resolved tree: {unresolved[:5]}",
        )

    def test_map_symbol_names_are_legal_kconfig(self) -> None:
        legal = re.compile(r"^[A-Z][A-Z0-9_]*$")
        bad = sorted(s for s in self.a.map if not legal.match(s))
        self.assertFalse(bad, f"map keys that are not legal Kconfig symbols: {bad[:10]}")


if __name__ == "__main__":
    unittest.main()
