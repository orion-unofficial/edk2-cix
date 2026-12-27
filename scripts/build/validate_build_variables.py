#!/usr/bin/env python3
"""Validate user-facing firmware build variables before rendering a release."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import (
    NATIVE_STMM_CHECKPOINT_REF, NATIVE_STMM_CHECKPOINT_TARGET, ReconstructionError,
    main_wrapper, release_entry, repo_root, show_file,
)
from debug_build_policy import preflight
from build.validate_release_inputs import source_fdf, validate_inputs
from validate_firmware_chain import CIX_KEY_SHA256, CIX_SIGNING_KEYS


VALID_ARTEFACT_MODES = {"custom", "upstream"}
VALID_FIRMWARE_TARGETS = {"RELEASE", "DEBUG"}
VALID_BOARDS = {"O6", "O6N"}
VALID_FIRMWARE_DISTROS = {"bookworm", "trixie"}
VALID_BUILDBOX_PLATFORMS = {"linux/amd64", "linux/arm64"}
VALID_CORE_ORDERS = {"cix", "performance"}
CIX_SIGNING_HELPER_SHA256 = "454540806a67021042160f38b02f1007d4f19f2e6a2e45563a68e62d4766e2d9"
CIX_HYBRID_SIGNING_HELPER_SHA256 = "5c848a037636b060e215bf81019814fe2b98b8840f087b935b5c51c7c7d88afb"
CIX_HYBRID_STMM_HELPER_SHA256 = "350c252fbf662e5d2bc31403f6e5726e034328c66f29d56ea0347fdb4265f7af"
CIX_VENDOR_STMM_HELPER_SHA256 = "487175ff2b9b995240e0f8819540bc1d3e3a3e7d69c7b61b1ae8961149afa22f"
CIX_NATIVE_SIGNING_HELPER_SHA256 = "7347d87ceb46905bd4e6aa0f0580793bb1c378581859438cd0a071eef47214ac"
CIX_STMM_VENDOR_PATH = "src/scripts/stage_vendor_stmm.py"
CIX_STMM_HYBRID_PATH = "src/scripts/build_hybrid_stmm.py"
CIX_SHARED_SIGNING_HELPER_SHA256 = 'c55363750102735968dd993fb7ba9c3e1ed8356a1aae63094c6b06eb59f7c288'
CIX_PREPARED_SIGNING_HELPER_SHA256 = 'e7e9b1da2ebbbf32208035e6c6934e71e36322f330689761e02b3801189c309a'
CIX_202611_STMM_HELPER_SHA256 = '321b4d6829fa2e793adfda592a588fb7b48b591fbca2c297fec1ff49cfe1ba76'
CIX_202611_SOURCE_SERVICES_SIGNER_SHA256 = '0af84be3d91089935eadfca1d7b5479d60e3cd280dd6c11685fec8af45cc791c'
CIX_202611_SOURCE_SERVICES_HELPER_SHA256 = 'baa6af6935579a826f802ca0b59c483efe7e71df4e179303372e65e2fc74c988'
CIX_STMM_HELPER_PROFILES = {
    CIX_202611_SOURCE_SERVICES_SIGNER_SHA256: {
        CIX_STMM_HYBRID_PATH: CIX_202611_SOURCE_SERVICES_HELPER_SHA256,
        CIX_STMM_VENDOR_PATH: CIX_VENDOR_STMM_HELPER_SHA256,
    },
    CIX_PREPARED_SIGNING_HELPER_SHA256: {'src/scripts/build_hybrid_stmm.py': '837518348f1beaf2f6115dea6ef89f61cbaeab40e35e28e332c60290a3815294', 'src/scripts/stage_vendor_stmm.py': '487175ff2b9b995240e0f8819540bc1d3e3a3e7d69c7b61b1ae8961149afa22f'},
    CIX_SHARED_SIGNING_HELPER_SHA256: {
        'src/scripts/stmm_release_port.py': '0a0a4ae7a2a25716313dfd0472262e47a8159556be78a0602462f77176ca7e54',
        'src/scripts/stmm_release_platform.py': 'f718bf83f545c9dfbd8804d67495736425f4468e59feb3722758460ab36c2f6a',
        'src/scripts/build_hybrid_stmm.py': '1146b29856f23740df445336690cbcc5586f8881932550ae00cf2254fc0d3156',
        'src/scripts/stage_vendor_stmm.py': '487175ff2b9b995240e0f8819540bc1d3e3a3e7d69c7b61b1ae8961149afa22f',
    },
    CIX_SIGNING_HELPER_SHA256: {CIX_STMM_VENDOR_PATH: CIX_VENDOR_STMM_HELPER_SHA256},
    CIX_HYBRID_SIGNING_HELPER_SHA256: {
        CIX_STMM_VENDOR_PATH: CIX_VENDOR_STMM_HELPER_SHA256,
        CIX_STMM_HYBRID_PATH: CIX_HYBRID_STMM_HELPER_SHA256,
    },
    CIX_NATIVE_SIGNING_HELPER_SHA256: {
        CIX_STMM_VENDOR_PATH: CIX_VENDOR_STMM_HELPER_SHA256,
        CIX_STMM_HYBRID_PATH: "77f6974d3cc4e27caf50c6f7f1ae5695f0d15a7ccd24b58309b3f164446bdb5e",
        "src/scripts/stmm_release_platform.py": "f718bf83f545c9dfbd8804d67495736425f4468e59feb3722758460ab36c2f6a",
        "src/scripts/stmm_release_port.py": "0a0a4ae7a2a25716313dfd0472262e47a8159556be78a0602462f77176ca7e54",
    },
}
TRUE_TOKENS = {"1", "true", "on", "yes"}
FALSE_TOKENS = {"0", "false", "off", "no"}
SIGNING_CERT_NAMES = ("trusted_key_no.crt", "nt_fw_cert.crt", "nt_fw_key.crt")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--target", default=os.environ.get("MAKE_TARGET", ""))
    p.add_argument("--repo-root", type=Path)
    return p


def env(name: str) -> str:
    return os.environ.get(name, "").strip()


def require_choice(name: str, value: str, allowed: set[str], problems: list[str]) -> None:
    if value and value not in allowed:
        allowed_text = ", ".join(sorted(allowed))
        problems.append(f"{name} must be one of: {allowed_text}; got: {value}")


def require_boolean(name: str, value: str, problems: list[str]) -> None:
    if not value:
        return
    lowered = value.lower()
    if lowered not in TRUE_TOKENS | FALSE_TOKENS:
        problems.append(f"{name} must be one of: true, false, 1, 0, on, off, yes, no; got: {value}")


def require_uint32(name: str, value: str, problems: list[str]) -> None:
    if not value:
        return
    try:
        parsed = int(value, 0)
    except ValueError:
        problems.append(f"{name} must be a decimal or 0x-prefixed 32-bit integer; got: {value}")
        return
    if not 0 <= parsed <= 0xFFFFFFFF:
        problems.append(f"{name} must fit in an unsigned 32-bit value; got: {value}")


def validate_sfh_selection(repo: Path, entry: dict, target: str, problems: list[str]) -> None:
    if env("SFH") != "source":
        return
    if (env("ARTEFACT_MODE") or "custom") != "custom" or (env("FIRMWARE_BOARD") or "O6") != "O6":
        problems.append("SFH=source requires ARTEFACT_MODE=custom and FIRMWARE_BOARD=O6")
    if (env("FIRMWARE_TARGET") or "RELEASE") != "RELEASE" or env("CIX_RELEASE"):
        problems.append("SFH=source requires a RELEASE image with the vendor early boot")
    if target not in {"build", "buildbox-firmware-build"}:
        problems.append("SFH=source supports the full-image build target only")
    if not entry.get("unofficial_delta") or (entry.get("edk2_release"), entry.get("radxa_release")) not in {
        ("edk2-stable202611", "1.2.4"), ("edk2-stable202611", "1.3.3")
    }:
        problems.append("SFH=source requires maintained Radxa 1.2.4 or 1.3.3 with EDK2 202611")
    elif b"SFH_PAYLOAD_SHA256" not in show_file(repo, entry["source_ref"], "src/Makefile"):
        problems.append("SFH=source requires the reviewed packaging hook in the selected checkpoint")


def validate_release(repo: Path, problems: list[str], target: str = "") -> None:
    selected = env("RELEASE")
    try:
        _branch, entry = release_entry(repo, selected or None)
        validate_sfh_selection(repo, entry, target, problems)
        if env("TF_A") not in ("", "auto"):
            if target.endswith("build-all") or not entry.get("unofficial_delta"):
                problems.append("TF_A requires one maintained Unofficial composition")
            elif show_file(repo, entry["source_ref"], "scripts/orion-options.mk", check=False) != (
                    repo / "scripts/orion-options.mk").read_bytes():
                problems.append("Selected checkpoint lacks the TF_A selector")
            elif env("TF_A") == "unofficial":
                from independent_tf_a import DEVELOPMENT_KEY
                from stmm_integration import independent_tf_a
                component_ref = independent_tf_a(repo)["ref"]
                ref = entry["source_ref"]
                components = [s["component"] for s in entry["render"]["steps"]
                              if s.get("component", {}).get("ref") == component_ref]
                selector = show_file(repo, ref, "src/scripts/independent_tf_a.py", check=False)
                if len(components) != 1 or selector != (repo / "scripts/independent_tf_a.py").read_bytes():
                    problems.append("Missing maintained TF-A component or mismatched integration")
                key = show_file(repo, ref, CIX_SIGNING_KEYS + "/cix_privatekey.pem", check=False)
                if hashlib.sha256(key).hexdigest() != DEVELOPMENT_KEY:
                    problems.append("Missing or unexpected TF-A signer")
        if any(env(k) not in ("", "auto") for k in ("RTL8126_DRIVER", "ENABLE_INLINE_ECC")):
            if target.endswith("build-all") or not entry.get("unofficial_delta"):
                problems.append("Driver and ECC selections require one maintained custom Unofficial target")
            elif show_file(repo, entry["source_ref"], "scripts/orion-options.mk", check=False) != (
                    repo / "scripts/orion-options.mk").read_bytes():
                problems.append("Selected checkpoint lacks the current driver and ECC controls")
        if env("ENABLE_DEVICETREE") == "false":
            if target.endswith("build-all") or not entry.get("unofficial_delta"):
                problems.append("ENABLE_DEVICETREE=false requires one maintained custom Unofficial target")
            elif show_file(repo, entry["source_ref"], "scripts/orion-options.mk", check=False) != (
                    repo / "scripts/orion-options.mk").read_bytes():
                problems.append("Selected checkpoint lacks ACPI-only support")
        if env("ENABLE_EXT4").lower() in TRUE_TOKENS:
            if target.endswith("build-all") or not entry.get("unofficial_delta"):
                problems.append("ENABLE_EXT4=true requires one maintained custom Unofficial target")
            elif show_file(repo, entry["source_ref"], "scripts/orion-options.mk", check=False) != (
                    repo / "scripts/orion-options.mk").read_bytes():
                problems.append("Selected checkpoint lacks ENABLE_EXT4 support")
        if any(env(key) not in ("", "auto") for key in ("FIRMWARE_NETWORK", "RTL8126_UNDI", "X86_OPROM_EMULATOR")):
            if target.endswith("build-all"):
                problems.append("Use a single custom target for explicit network or Option ROM selections")
            elif (env("ARTEFACT_MODE") or "custom") != "custom" or not entry.get("source_ref"):
                problems.append("Network and Option ROM selections require a maintained custom source")
            elif show_file(repo, entry["source_ref"], "scripts/orion-options.mk", check=False) != (
                    repo / "scripts/orion-options.mk").read_bytes():
                problems.append("Selected checkpoint lacks the current network and Option ROM selector contract")
        if (env("ARTEFACT_MODE") or "custom") == "custom":
            validate_inputs(repo, entry)
            if env("CIX_RELEASE"):
                validate_cix_source(repo, entry, problems)
            preflight(lambda path: show_file(repo, entry["source_ref"], path).decode(),
                      board=env("FIRMWARE_BOARD") or "O6", target=env("FIRMWARE_TARGET") or "RELEASE",
                      verbose=env("DEBUG_VERBOSE"), mask=env("DEBUG_PRINT_ERROR_LEVEL"),
                      force=env("FORCE_DEBUG_BUILD"),
                      allow_large=env("DEBUG_ALLOW_LARGE_IMAGE"),
                      fdf_override=source_fdf(repo, entry["source_ref"], env("FIRMWARE_BOARD") or "O6",
                                              env("ENABLE_EXPERIMENTAL_UEFI_SETTINGS").lower() in TRUE_TOKENS))
    except (ReconstructionError, ValueError) as exc:
        problems.append(str(exc))


def stmm_helper_problems(helper: bytes, contents: dict[str, bytes], *, secure_world_202611: bool = False) -> list[str]:
    """Check the exact dependencies of the selected signing helper."""
    helper_hash = hashlib.sha256(helper).hexdigest()
    required = CIX_STMM_HELPER_PROFILES.get(helper_hash, {})
    if secure_world_202611 and helper_hash == CIX_PREPARED_SIGNING_HELPER_SHA256:
        required = {**required, CIX_STMM_HYBRID_PATH: CIX_202611_STMM_HELPER_SHA256}
    return [f"StandaloneMM helper differs from the reviewed source: {path}"
            for path, expected in required.items()
            if hashlib.sha256(contents.get(path, b"")).hexdigest() != expected]


def validate_cix_source(repo: Path, entry: dict, problems: list[str]) -> None:
    """Advertise CIX_RELEASE only for checkpoints with the reviewed helper and keys."""
    ref = entry["source_ref"]
    from stmm_integration import selected, feature_files, native_rules, materialized_shared_rules
    from stmm_integration import FEATURE_REF, SECURE_WORLD_PATHS, SECURE_WORLD_SELECTION
    native = native_rules(repo, ref)
    available = selected(repo, ref)
    feature_selected = any(step.get("stmm_integration", {}).get("ref") == FEATURE_REF
                           for step in entry.get("render", {}).get("steps", []))
    shared = native or materialized_shared_rules(repo, ref) or (available and feature_selected)
    files = feature_files(repo, ref) if available and feature_selected else {}

    def content(path):
        return files[path][1] if path in files else show_file(repo, ref, path)
    try:
        if env("STMM") == "unofficial" and env("CIX_RELEASE").lower() != "unofficial":
            raise ReconstructionError("STMM=unofficial requires CIX_RELEASE=unofficial")
        helper = content("src/scripts/build_cix_release_bootloader2.sh")
        makefile = content("src/Makefile")
        if native:
            # Inspect the executable contract, without pinning unrelated recipes.
            for path in ("src/stmm-integration-v1/selection.mk", "src/stmm-integration-v1/payload.mk"):
                fragment = content(path)
                if not fragment:
                    raise ReconstructionError("native StandaloneMM rule fragment is absent: " + path)
                makefile += b"\n" + fragment
        if available and not feature_selected and env("CIX_RELEASE").lower() == "unofficial":
            raise ReconstructionError("shared StandaloneMM component is not selected by this source target")
        if env("CIX_RELEASE").lower() == "unofficial":
            components = [step.get("component", {}) for step in entry.get("render", {}).get("steps", [])]
            if b"tee-unofficial" not in makefile or not any(
                component.get("path") == "src/cix-v1.2/tee-unofficial" for component in components
            ):
                raise ReconstructionError("maintained OP-TEE component is not selected by this source target")
        helper_hash = hashlib.sha256(helper).hexdigest()
        profile = CIX_STMM_HELPER_PROFILES.get(helper_hash)
        if profile is None or b"CIX_RELEASE_SIGNING_KEYS_DIR" not in makefile:
            raise ReconstructionError("source-built CIX signing helper is absent or differs from the reviewed version")
        selection = SECURE_WORLD_SELECTION.search(makefile)
        if selection:
            if selection[1] != b"202611" or helper_hash not in {
                CIX_PREPARED_SIGNING_HELPER_SHA256, CIX_202611_SOURCE_SERVICES_SIGNER_SHA256,
            }:
                raise ReconstructionError("secure-world profile requires the reviewed 202611 signing helper")
            if env("CIX_RELEASE").lower() == "unofficial":
                expected_paths = set(SECURE_WORLD_PATHS.values())
                actual_paths = [item.get("path") for item in components if item.get("path") in expected_paths]
                if set(actual_paths) != expected_paths or len(actual_paths) != len(expected_paths):
                    raise ReconstructionError("required 202611 secure-world components are not selected")
        if env("STMM_SERVICES") == "source":
            if not selection or helper_hash != CIX_202611_SOURCE_SERVICES_SIGNER_SHA256:
                raise ReconstructionError("source services require the reviewed shared EDK2 202611 profile")
            for item in components:
                if item.get('path') == SECURE_WORLD_PATHS['standalone-mm']:
                    if not show_file(repo, item['ref'],
                                     'CixStandaloneMmPkg/SourceServices/Sky1StandaloneMm.dec', check=False):
                        raise ReconstructionError("selected StandaloneMM component lacks source services")
                    break
        helper_problems = stmm_helper_problems(
            helper, {path: content(path) for path in profile}, secure_world_202611=bool(selection),
        )
        if helper_problems:
            raise ReconstructionError("; ".join(helper_problems))
        if env("STMM") == "unofficial":
            if CIX_STMM_HYBRID_PATH not in profile:
                raise ReconstructionError("hybrid StandaloneMM build integration is absent")
            radxa = entry.get("radxa_release") or show_file(repo, ref, "VERSION").decode().strip()
            if radxa == "1.3.3" and not selection:
                raise ReconstructionError("Radxa 1.3.3 hybrid StandaloneMM requires the reviewed 202611 secure-world profile")
            if radxa not in {"1.2.4", "1.3.1", "1.3.2", "1.3.3"}:
                raise ReconstructionError("hybrid StandaloneMM supports Radxa 1.2.4 and 1.3.1–1.3.3 only")
            stmm_components = [component for component in components
                               if component.get("path") == "src/cix-v1.2/stmm-unofficial"]
            if helper_hash == CIX_NATIVE_SIGNING_HELPER_SHA256 and (
                ref != NATIVE_STMM_CHECKPOINT_REF
                or entry.get("edk2_release") != "edk2-stable202608"
                or radxa != "1.3.1"
                or (env("FIRMWARE_BOARD") or "O6") != "O6"
                or (env("FIRMWARE_TARGET") or "RELEASE") != "RELEASE"
            ):
                raise ReconstructionError(
                    "native StandaloneMM requires EDK2 202608, Radxa 1.3.1 and O6 RELEASE "
                    f"with RELEASE={NATIVE_STMM_CHECKPOINT_TARGET}"
                )
            if shared:
                if (env("FIRMWARE_BOARD") or "O6") != "O6" or (env("FIRMWARE_TARGET") or "RELEASE") != "RELEASE":
                    raise ReconstructionError("shared StandaloneMM supports O6 RELEASE only")
                from stmm_integration import capability_problems
                if len(stmm_components) != 1 or not stmm_components[0].get("ref"):
                    raise ReconstructionError("exact hybrid StandaloneMM component is not selected")
                missing = capability_problems(repo, ref, stmm_ref=stmm_components[0]["ref"])
                if missing:
                    raise ReconstructionError("; ".join(missing))
            if not shared and not show_file(repo, ref, "src/edk2/MdePkg/Include/IndustryStandard/ArmFfaBootInfo.h", check=False):
                raise ReconstructionError("hybrid StandaloneMM requires EDK2 202502 or newer; pre-2025 bases are not qualified")
            if len(stmm_components) != 1:
                raise ReconstructionError("hybrid StandaloneMM component is not selected")
        for name, expected in CIX_KEY_SHA256.items():
            data = show_file(repo, ref, f"{CIX_SIGNING_KEYS}/{name}")
            if hashlib.sha256(data).hexdigest() != expected:
                raise ReconstructionError(f"pinned CIX signing key differs: {name}")
    except ReconstructionError as exc:
        problems.append(f"CIX_RELEASE is unavailable for {entry['source_ref']}: {exc}")


def validate_signing_cert_source(repo: Path, problems: list[str]) -> None:
    source_text = env("SIGNING_CERT_SOURCE_DIR")
    if not source_text:
        return
    source = Path(source_text).expanduser()
    if not source.is_absolute():
        source = repo / source
    if not source.is_dir():
        problems.append(f"SIGNING_CERT_SOURCE_DIR does not exist or is not a directory: {source}")
        return
    missing = [name for name in SIGNING_CERT_NAMES if not (source / name).is_file()]
    if missing:
        problems.append("SIGNING_CERT_SOURCE_DIR is missing required certificate file(s): " + ", ".join(missing))


def validate_feature_relationships(repo: Path, problems: list[str]) -> None:
    artefact_mode = env("ARTEFACT_MODE") or "custom"
    firmware_fixes = env("ENABLE_FIRMWARE_FIXES").lower()
    core_order = env("ENABLE_CORE_ORDER").lower()

    require_choice("TF_A", env("TF_A"), {"auto", "vendor", "unofficial"}, problems)
    if env("TF_A") not in ("", "auto") and (env("CIX_RELEASE") or artefact_mode != "custom"):
        problems.append("Explicit TF_A requires a custom build without CIX_RELEASE")
    require_choice("RTL8126_DRIVER", env("RTL8126_DRIVER"), {"auto", "undi", "off", "snp"}, problems)
    require_choice("ENABLE_INLINE_ECC", env("ENABLE_INLINE_ECC"), {"auto", "true", "false"}, problems)
    if env("ENABLE_INLINE_ECC") not in ("", "auto") and (env("CIX_RELEASE") or env("TF_A") == "unofficial"):
        problems.append("Explicit Inline ECC requires vendor early and trusted firmware")
    if artefact_mode != "custom" and any(env(k) not in ("", "auto") for k in ("RTL8126_DRIVER", "ENABLE_INLINE_ECC")):
        problems.append("Driver and ECC selections require ARTEFACT_MODE=custom")
    require_choice("ENABLE_DEVICETREE", env("ENABLE_DEVICETREE"), {"true", "false"}, problems)
    if artefact_mode != "custom" and env("ENABLE_DEVICETREE") == "false":
        problems.append("ENABLE_DEVICETREE=false requires ARTEFACT_MODE=custom")

    custom_only_booleans = (
        "DEBUG_ON_UART3",
        "UART3_ENABLE",
        "DEBUG_VERBOSE",
        "ENABLE_TF_A_FIXES",
        "ENABLE_FIRMWARE_FIXES",
        "ENABLE_EXT4",
        "ENABLE_EXPERIMENTAL_UEFI_SETTINGS",
    )
    if artefact_mode != "custom":
        if env("DEBUG_ALLOW_LARGE_IMAGE") == "1":
            problems.append("DEBUG_ALLOW_LARGE_IMAGE is only supported with ARTEFACT_MODE=custom")
        for name in custom_only_booleans:
            if env(name).lower() in TRUE_TOKENS:
                problems.append(f"{name} is only supported with ARTEFACT_MODE=custom")
        for name in ("DEBUG_PRINT_ERROR_LEVEL", "ENABLE_CORE_ORDER", "CIX_RELEASE"):
            if env(name):
                problems.append(f"{name} is only supported with ARTEFACT_MODE=custom")

    if core_order and core_order != "cix" and firmware_fixes not in TRUE_TOKENS:
        problems.append(f"ENABLE_CORE_ORDER={core_order} requires ENABLE_FIRMWARE_FIXES=true")
    if env("ENABLE_TF_A_FIXES").lower() in TRUE_TOKENS and env("TF_A") != "unofficial" and env("CIX_RELEASE").lower().removeprefix("v") not in {"1.2", "unofficial"}:
        problems.append("ENABLE_TF_A_FIXES=true requires CIX_RELEASE=1.2 or unofficial, or TF_A=unofficial")
    if env("CIX_RELEASE") and (env("FIRMWARE_BOARD") or "O6") != "O6":
        problems.append("CIX_RELEASE currently supports only FIRMWARE_BOARD=O6")


def validate() -> None:
    args = parser().parse_args()
    repo = args.repo_root.resolve() if args.repo_root else repo_root(Path(__file__).resolve())
    problems: list[str] = []
    cix_release_raw = env("CIX_RELEASE").strip().lower()
    if cix_release_raw and cix_release_raw.removeprefix("v") not in {"1.2", "unofficial"}:
        problems.append("CIX_RELEASE supports only 1.2 (or v1.2) or unofficial")

    require_choice("SFH", env("SFH") or "vendor", {"vendor", "source"}, problems)
    require_choice("STMM", env("STMM"), {"vendor", "unofficial"}, problems)
    require_choice("STMM_SERVICES", env("STMM_SERVICES"), {"vendor", "source"}, problems)
    if env("STMM_SERVICES") == "source" and env("STMM") != "unofficial":
        problems.append("STMM_SERVICES=source requires STMM=unofficial")
    if env("STMM") == "unofficial" and cix_release_raw != "unofficial":
        problems.append("STMM=unofficial requires CIX_RELEASE=unofficial")

    require_choice("V", env("V") or "0", {"0", "1"}, problems)
    require_boolean("DEBUG", env("DEBUG") or "0", problems)
    require_choice("FORCE_DEBUG_BUILD", env("FORCE_DEBUG_BUILD"), {"0", "1"}, problems)
    require_choice("DEBUG_ALLOW_LARGE_IMAGE", env("DEBUG_ALLOW_LARGE_IMAGE"), {"0", "1"}, problems)
    require_choice("ARTEFACT_MODE", env("ARTEFACT_MODE") or "custom", VALID_ARTEFACT_MODES, problems)
    require_choice("FIRMWARE_TARGET", env("FIRMWARE_TARGET") or "RELEASE", VALID_FIRMWARE_TARGETS, problems)
    require_choice("FIRMWARE_BOARD", env("FIRMWARE_BOARD") or "O6", VALID_BOARDS, problems)
    require_choice("FIRMWARE_DISTRO", env("FIRMWARE_DISTRO"), VALID_FIRMWARE_DISTROS, problems)
    require_choice("BUILDBOX_PLATFORM", env("BUILDBOX_PLATFORM"), VALID_BUILDBOX_PLATFORMS, problems)
    require_choice("ENABLE_CORE_ORDER", env("ENABLE_CORE_ORDER").lower(), VALID_CORE_ORDERS, problems)

    for name in (
        "FIRMWARE_VALIDATE_ON_BUILD",
        "ENABLE_FIRMWARE_FIXES",
        "ENABLE_EXT4",
        "ENABLE_EXPERIMENTAL_UEFI_SETTINGS",
        "DEBUG_ON_UART3",
        "UART3_ENABLE",
        "DEBUG_VERBOSE",
        "ENABLE_TF_A_FIXES",
        "FORCE",
    ):
        require_boolean(name, env(name), problems)

    require_uint32("DEBUG_PRINT_ERROR_LEVEL", env("DEBUG_PRINT_ERROR_LEVEL"), problems)

    # Source-target resolution can be noticeably slower than checking simple
    # environment values, so report obvious user input errors before doing it.
    if not problems:
        validate_release(repo, problems, args.target)
        validate_signing_cert_source(repo, problems)
        validate_feature_relationships(repo, problems)

    if problems:
        detail = "\n".join(f"  - {problem}" for problem in problems)
        raise ReconstructionError(
            f"build variable validation failed before starting {args.target or 'the build'}:\n{detail}"
        )


if __name__ == "__main__":
    main_wrapper(validate)
