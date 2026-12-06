"""Cortex-M hardware metadata and embedded Arm toolchain options."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CortexMProfile:
    architecture: str
    fpu_types: tuple[str, ...] = ()
    mpu: bool = False
    icache: bool = False
    dcache: bool = False
    dsp: bool | None = False  # None means the chip designer can choose.
    gcc_cpu: str = ""


# Arm Cortex-M Processor Comparison Table, with per-core implementation options.
CORTEX_M_PROFILES = {
    "Cortex-M0": CortexMProfile("armv6-m"),
    "Cortex-M0+": CortexMProfile("armv6-m", mpu=True, gcc_cpu="cortex-m0plus"),
    "Cortex-M1": CortexMProfile("armv6-m"),
    "Cortex-M3": CortexMProfile("armv7-m", mpu=True),
    "Cortex-M4": CortexMProfile("armv7e-m", ("single",), mpu=True, dsp=True),
    "Cortex-M7": CortexMProfile("armv7e-m", ("single", "double"), mpu=True, icache=True, dcache=True, dsp=True),
    "Cortex-M23": CortexMProfile("armv8-m.base", mpu=True),
    "Cortex-M33": CortexMProfile("armv8-m.main", ("single",), mpu=True, dsp=None),
    "Cortex-M35P": CortexMProfile("armv8-m.main", ("single",), mpu=True, icache=True, dsp=None, gcc_cpu="cortex-m35p"),
    "Cortex-M55": CortexMProfile("armv8.1-m.main", ("double",), mpu=True, icache=True, dcache=True, dsp=True),
}


class CpuConfigError(ValueError):
    def __init__(self, message: str, field: str = "") -> None:
        super().__init__(message)
        self.yaml_path = f"/meta/cpu/{field}" if field else "/meta/cpu"


@dataclass(frozen=True)
class CpuConfig:
    core: str
    fpu: str
    float_abi: str
    mpu: bool
    icache: bool
    dcache: bool
    dsp: bool
    mve: str

    def _gcc_style_options(self) -> list[str]:
        profile = CORTEX_M_PROFILES[self.core]
        cpu = profile.gcc_cpu or self.core.lower()
        if profile.dsp is None and not self.dsp:
            cpu += "+nodsp"
        if profile.fpu_types and self.fpu == "none":
            cpu += "+nofp"
        if self.core == "Cortex-M55":
            if self.mve == "none":
                cpu += "+nomve"
            elif self.mve == "integer" and self.fpu != "none":
                cpu += "+nomve.fp"

        options = [f"-mcpu={cpu}", "-mthumb"]
        if self.fpu != "none" and self.core != "Cortex-M55":
            if self.core == "Cortex-M4":
                options.append("-mfpu=fpv4-sp-d16")
            elif self.fpu == "single":
                options.append("-mfpu=fpv5-sp-d16")
            else:
                options.append("-mfpu=fpv5-d16")
        options.append(f"-mfloat-abi={self.float_abi}")
        return options

    def _armlink_options(self) -> list[str]:
        # armlink takes processor variants, and reads the calling convention from ELF attributes.
        hardware_fp = self.fpu != "none" and self.float_abi != "soft"
        cpu = "Cortex-M0plus" if self.core == "Cortex-M0+" else self.core
        if CORTEX_M_PROFILES[self.core].dsp is None and not self.dsp:
            cpu += ".no_dsp"
        if self.core in ("Cortex-M4", "Cortex-M7"):
            if not hardware_fp:
                cpu += ".no_fp"
            elif self.core == "Cortex-M7" and self.fpu == "single":
                cpu += ".fp.sp"
        if self.core == "Cortex-M55":
            mve = self.mve if self.float_abi != "soft" else "none"
            cpu += {
                (False, "none"): ".no_mve.no_fp",
                (False, "integer"): ".no_fp",
                (True, "none"): ".no_mve",
                (True, "integer"): ".no_mvefp",
                (True, "float"): "",
            }[hardware_fp, mve]
        options = [f"--cpu={cpu}"]
        if CORTEX_M_PROFILES[self.core].dsp is None and not hardware_fp:
            options.append("--fpu=SoftVFP")
        return options

    def _iar_options(self) -> tuple[list[str], list[str], str]:
        if self.mve == "integer" and self.float_abi != "soft":
            return [], [], "Kyte has no verified IAR target variant for integer-only Cortex-M55 MVE."

        cpu = self.core
        if CORTEX_M_PROFILES[self.core].dsp is None and not self.dsp:
            # IAR documents the Armv8-M Mainline no-DSP target under Cortex-M33.
            cpu = "Cortex-M33.no_dsp"
        if self.core == "Cortex-M55" and (self.mve != "float" or self.float_abi == "soft"):
            cpu += ".no_mve"
        if self.float_abi == "soft":
            fpu = "none"
        elif self.core == "Cortex-M4":
            fpu = "VFPv4_sp"
        else:
            fpu = "FPv5_SP" if self.fpu == "single" else "FPv5_D16"
        target = [f"--cpu={cpu}", f"--fpu={fpu}"]
        aapcs = "vfp" if self.float_abi == "hard" else "std"
        return [*target, f"--aapcs={aapcs}"], target, ""

    def cmake_variables(self) -> dict[str, str | bool]:
        profile = CORTEX_M_PROFILES[self.core]
        gnu_options = self._gcc_style_options()
        armclang_options = ["--target=arm-arm-none-eabi", *gnu_options]
        iar_compile, iar_link, iar_unsupported_reason = self._iar_options()
        return {
            "CPU_CORE": self.core,
            "CPU_ARCH": profile.architecture,
            "CPU_FPU": self.fpu,
            "CPU_FLOAT_ABI": self.float_abi,
            "CPU_MPU": self.mpu,
            "CPU_ICACHE": self.icache,
            "CPU_DCACHE": self.dcache,
            "CPU_DSP": self.dsp,
            "CPU_MVE": self.mve,
            "CPU_GNU_COMPILE_OPTIONS": ";".join(gnu_options),
            "CPU_GNU_LINK_OPTIONS": ";".join(gnu_options),
            "CPU_ARMCLANG_COMPILE_OPTIONS": ";".join(armclang_options),
            "CPU_ARMCLANG_LINK_OPTIONS": ";".join(self._armlink_options()),
            "CPU_IAR_COMPILE_OPTIONS": ";".join(iar_compile),
            "CPU_IAR_LINK_OPTIONS": ";".join(iar_link),
            "CPU_IAR_UNSUPPORTED_REASON": iar_unsupported_reason,
        }


def parse_cpu(meta: object) -> CpuConfig | None:
    if not isinstance(meta, dict) or "cpu" not in meta:
        return None
    cpu = meta["cpu"]
    if not isinstance(cpu, dict):
        raise CpuConfigError("meta.cpu must be a mapping.")
    unknown = cpu.keys() - {"core", "fpu", "float_abi", "mpu", "icache", "dcache", "dsp", "mve"}
    if unknown:
        raise CpuConfigError(f"Unknown CPU field(s): {', '.join(sorted(map(str, unknown)))}.")

    core = cpu.get("core")
    if not isinstance(core, str) or core not in CORTEX_M_PROFILES:
        raise CpuConfigError(f"CPU core must be one of: {', '.join(CORTEX_M_PROFILES)}.", "core")
    profile = CORTEX_M_PROFILES[core]
    fpu = cpu.get("fpu", "none")
    allowed_fpus = ("none", *profile.fpu_types)
    if fpu not in allowed_fpus:
        raise CpuConfigError(f"{core} FPU must be one of: {', '.join(allowed_fpus)}.", "fpu")

    mve = cpu.get("mve", "none")
    if mve not in ("none", "integer", "float"):
        raise CpuConfigError("CPU MVE must be none, integer, or float.", "mve")
    if mve != "none" and core != "Cortex-M55":
        raise CpuConfigError(f"{core} does not support MVE.", "mve")
    if mve == "float" and fpu == "none":
        raise CpuConfigError("Floating-point MVE requires a scalar FPU.", "mve")

    has_fp_registers = fpu != "none" or mve != "none"
    float_abi = cpu.get("float_abi", "softfp" if has_fp_registers else "soft")
    if float_abi not in ("soft", "softfp", "hard"):
        raise CpuConfigError("CPU float_abi must be soft, softfp, or hard.", "float_abi")
    if float_abi != "soft" and not has_fp_registers:
        raise CpuConfigError("softfp and hard require an FPU or integer MVE.", "float_abi")

    for feature in ("mpu", "icache", "dcache", "dsp"):
        if feature in cpu and not isinstance(cpu[feature], bool):
            raise CpuConfigError(f"CPU {feature} must be a boolean.", feature)
    for feature in ("mpu", "icache", "dcache"):
        if cpu.get(feature, False) and not getattr(profile, feature):
            raise CpuConfigError(f"{core} does not support {feature}.", feature)
    dsp = cpu.get("dsp", profile.dsp is True)
    if profile.dsp is not None and dsp != profile.dsp:
        required = "true" if profile.dsp else "false"
        raise CpuConfigError(f"{core} requires dsp: {required}.", "dsp")

    return CpuConfig(
        core=core,
        fpu=fpu,
        float_abi=float_abi,
        mpu=cpu.get("mpu", False),
        icache=cpu.get("icache", False),
        dcache=cpu.get("dcache", False),
        dsp=dsp,
        mve=mve,
    )
