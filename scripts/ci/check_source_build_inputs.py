#!/usr/bin/env python3
"""Check module overlays in retained Unofficial sources and selected corrections."""

from __future__ import annotations

import posixpath
import hashlib
import re
from pathlib import Path

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import (
    active_unofficial_source_ref, unofficial_firmware_refs, main_wrapper, ReconstructionError,
    ref_manifest_records, rev_parse, show_file, tree_id, unofficial_checkpoints_by_edk2, unofficial_source_ref,
    unofficial_line_policies, unofficial_source_policy,
    UNOFFICIAL_CHECKPOINT_RE, UNOFFICIAL_CORRECTION_RE, UNOFFICIAL_LINE_CURRENT_RE,
    UNOFFICIAL_LINE_HISTORY_RE, UNOFFICIAL_RELEASE_RE,
)
from source_lifecycle import tree_entries
from integration.source_porting import git_blob_bytes_batch
from stmm_integration import secure_world_profile
from validate_firmware_chain import CIX_KEY_SHA256, CIX_SIGNING_KEYS, PACKAGE
from ci.firmware_trust_audit import (
    PACKAGE_INPUTS, compatible_reference, parse_catalogue, require_provenance,
)
from build.validate_build_variables import (
    CIX_STMM_HELPER_PROFILES, stmm_helper_problems,
)


ROOT = Path(__file__).resolve().parents[2]
OVERLAYS = ("custom/overlay", "custom/overlay-experimental-uefi-settings")
PACKAGE_ROOTS = ("src/edk2", "src/edk2-platforms", "src/edk2-non-osi", "src/edk2-platforms/Silicon/Intel")
SMBIOS_OVERLAY = "custom/overlay/edk2-platforms/Platform/CIX/Sky1/Library/SmbiosMiscLib/SmbiosMiscLib.c"
SMBIOS_HEADER = "src/edk2/MdePkg/Include/IndustryStandard/SmBios.h"
CONFIG_MANAGER = "src/edk2-platforms/Platform/CIX/Sky1/Drivers/ConfigurationManagerDxe/ConfigurationManager.c"
CPU_GENERATOR = "custom/overlay/edk2-platforms/Platform/CIX/Sky1/Library/Acpi/CIX/AcpiSsdtCpuTopologyLibCIX/SsdtCpuTopologyGenerator.c"
ACPI_NAMESPACE = "src/edk2-platforms/Platform/CIX/Sky1/Include/Library/AcpiNameSpaceObjects.h"
MPAM_MODULE = "Platform/CIX/Sky1/Drivers/AcpiSocTables/AcpiMpamTables.inf"
MPAM_INF = "src/edk2-platforms/" + MPAM_MODULE
COMMON_NAMESPACE = "src/edk2/DynamicTablesPkg/Include/ArchCommonNameSpaceObjects.h"
# Regression contracts for focused fixes missed by vendor-line checkpoints.
# The audit in docs/src/source-checkpoint-maintenance.md records applicability.
BUILD_FIXES = (
    ("bl33-layout-fail-closed", "src/Makefile",
     b'--allow-large "$(or $(DEBUG_ALLOW_LARGE_IMAGE),0)" || exit $$?;', False),
    ("partial-buildbox-preflight", "scripts/validate_make_inputs.py",
     b'args.debug_allow_large_image == "1" and artefact_mode is not None and artefact_mode != "custom"', False),
    ("5f36bab487", "scripts/run_in_buildbox.sh", b'runtime pull --platform "$container_platform" "$container_image"', False),
    ("65f3abc664", "scripts/run_in_buildbox.sh", b'${git_objects}/info/alternates', False),
    ("24ef31676a", "scripts/run_in_buildbox.sh", b'"${git_common_dir_real}/"*)', False),
    ("57c8f42fe3", "scripts/firmware_metadata_audit.py", b'[A-Za-z0-9_][A-Za-z0-9_.-]*', False),
    ("052459dd2b/strict-bison", "scripts/ensure_iasl.sh", b"'YFLAGS=-y -Werror -Wno-yacc' NOWERROR=FALSE >&2", True),
    ("stored-version-header", "custom/overlay/edk2-platforms/Platform/CIX/Sky1/Drivers/FwVersionDxe/FwVersionDxe.c", b"STR (UEFI_FW_VERSION),", False),
    ("release-logging-only", "custom/release-logging/Library/DebugLib.h", b"#error Custom RELEASE logging requires MDEPKG_NDEBUG and NDEBUG", False),
    ("autogen-warnings-fatal", "src/Makefile", b"build_extra_defines+=(-w)", False),
    ("release-logging-include", "src/Makefile", b'export PACKAGES_PATH="$$WORKSPACE/logging-overlay:$$PACKAGES_PATH"', False),
    ("custom-asl-without-fixes", "src/Makefile", b'ASLPP_FLAGS   = DEF(GCC_ASLPP_FLAGS) -I$(CUSTOM_OVERLAY_ROOT)', False),
)

# Older source checkpoints deliberately reject CIX_RELEASE at Make parse time.
# Preserve their exact stock-only verifier; CIX-enabled checkpoints must carry
# the current verifier and the complete pinned signing-key snapshot instead.
# Previously pinned helpers are mandatory only for unselected archives.
# They cannot qualify a maintained checkpoint or a selected line tip.
ARCHIVED_SIZING = {
    "src/scripts/bl33_layout.py": "7e221e1a790affeb17b300b7e120e0b81891bdc44ff3154d86953a81b31eb955",
    "src/scripts/build_bl33.py": "fdd6b29b40ccc2b8d709baa14d714c5ac581995eb9e37a02188d127be0b01ce5",
}
ARCHIVED_CURRENT_CHAIN = "a77c3197930cba497df7591a6b7d7da2ecd4f78858061916a3016d02d626c3fe"
ARCHIVED_STOCK_CHAIN = "834a922d27be1e5fa4111244628e9a99adeeae1b4755fb3767d594d441562387"
# Frozen and unselected source checkpoints retain their previously reviewed
# signing helper. Active CIX build selection requires the new helper separately.
LEGACY_CIX_SIGNING_HELPER_SHA256 = "1c5d06f76422759f2bcd1067c504337b5fd9791c190417a6652629af9933c2c7"
# This verifier differs only by rejecting the later `unofficial` selector.
# Accept it solely with the corresponding historical signing helper, which
# cannot build maintained OP-TEE or the hybrid StandaloneMM payload.
ARCHIVED_LEGACY_CHAIN = "c8f638865e21f212903a3a396f7101318aa6507b473169304068aa1f4bd4ec14"


STOCK_CHAIN_VALIDATOR_SHA256 = "6d939b5dd745b96d3d79a330768226932f7b579d86f983766cca0e71dd4f978e"
LEGACY_CIX_CHAIN_VALIDATOR_SHA256 = "ee73d27fc0a613df2398a6f0828be669327c48c56ec848b8de766cf2301f5cff"


def chain_validator_problems(validator: bytes, signing_keys: dict[str, bytes],
                             helper: bytes, current_validator: bytes, *, archived: bool = False) -> list[str]:
    digest = hashlib.sha256(validator).hexdigest()
    if not signing_keys:
        if digest != (ARCHIVED_STOCK_CHAIN if archived else STOCK_CHAIN_VALIDATOR_SHA256):
            return ["stock-only firmware-chain validator differs from the pinned historical version"]
        return []
    problems = []
    helper_hash = hashlib.sha256(helper).hexdigest()
    legacy_pair = (helper_hash == LEGACY_CIX_SIGNING_HELPER_SHA256 and
                   digest == (ARCHIVED_LEGACY_CHAIN if archived else LEGACY_CIX_CHAIN_VALIDATOR_SHA256))
    current = digest == ARCHIVED_CURRENT_CHAIN if archived else validator == current_validator
    if not current and not legacy_pair:
        problems.append("CIX-enabled firmware-chain validator differs from build branch")
    if helper_hash not in CIX_STMM_HELPER_PROFILES and helper_hash != LEGACY_CIX_SIGNING_HELPER_SHA256:
        problems.append("CIX-enabled signing helper differs from the reviewed source")
    for name, expected in CIX_KEY_SHA256.items():
        if hashlib.sha256(signing_keys.get(name, b"")).hexdigest() != expected:
            problems.append(f"CIX-enabled source lacks pinned signing key: {name}")
    return problems


BUILDBOX_DELEGATOR_SHA256 = "f101574caf5f2cac7006d6afe7cd13d77598d74da4b372bbaae8477383fcff41"


def missing_build_fixes(contents: dict[str, bytes], *, owning_runner: bytes | None = None) -> list[str]:
    path = "scripts/run_in_buildbox.sh"
    if hashlib.sha256(contents.get(path, b"")).hexdigest() == BUILDBOX_DELEGATOR_SHA256:
        if owning_runner is None:
            return ["reviewed buildbox delegator requires its owning build runner"]
        # The reviewed small source delegator executes these rules on build.
        # Keep every pull, object-mount and path-ownership check mandatory there.
        contents = {**contents, path: owning_runner}
    problems = []
    for commit, path, marker, optional in BUILD_FIXES:
        if optional and path not in contents:
            continue
        data = contents.get(path, b"")
        if commit == "autogen-warnings-fatal":
            # The switch can stand alone or precede the custom driver defines.
            if re.search(rb"build_extra_defines\+=\(-w(?:\)| -D ORION_FIRMWARE_NETWORK=)", data):
                continue
        if marker not in data:
            problems.append(f"missing build fix {commit} in {path}")
    return problems


def autogen_library_problems(imported: bytes, custom: bytes, descriptor: bytes) -> list[str]:
    expected = re.sub(rb"(LIBRARY_CLASS\s*=\s*)NULL\b", rb"\1LzmaDecompressLib",
                      imported.replace(b"\r\n", b"\n"))
    problems = []
    if custom.replace(b"\r\n", b"\n").strip() != expected.strip():
        problems.append("custom LZMA INF must change only the selected source library class")
    if not re.search(rb"CONSTRUCTOR\s*=\s*LzmaDecompressLibConstructor", custom):
        problems.append("custom LZMA INF must retain its decompressor constructor")
    if re.search(rb"(?m)^\s*DpuDxe\s*\|", descriptor):
        problems.append("DpuDxe is a driver, not a library-class implementation")
    return problems


def missing_toolchain(makefile: bytes, tools_definition: bytes) -> list[str]:
    selected = set(re.findall(rb"build\s+-a\s+AARCH64\s+-t\s+(\w+)", makefile))
    return [f"selected toolchain {tag.decode()} has no AARCH64 compiler path in tools_def.template"
            for tag in sorted(selected)
            if not re.search(rb"(?m)^\s*\*_" + re.escape(tag) + rb"_AARCH64_CC_PATH\s*=", tools_definition)]


def missing_tool_definitions(makefile: bytes, tools_definition: bytes) -> list[str]:
    """Check generated overrides, including generic macros shared by GCC tags."""
    required = set(re.findall(rb"\bDEF\((\w+)\)", makefile))
    defined = set(re.findall(rb"(?m)^\s*DEFINE\s+(\w+)\s*=", tools_definition))
    return [f"generated tools_def override references undefined macro {name.decode()}"
            for name in sorted(required - defined)]


def missing_acpi_headers(paths: set[str], tables: dict[str, str]) -> list[str]:
    """Custom tables must not silently assume headers from a newer EDK2."""
    headers = {path.split('/Include/', 1)[1] for path in paths if '/Include/' in path}
    # Vendor package DEC files also expose their root for Include/Foo.h forms.
    headers.update('Include/' + header for header in tuple(headers))
    return [f"{path}: missing ACPI table header {header}"
            for path, source in sorted(tables.items())
            for header in sorted(set(re.findall(r'^\s*#include\s+<([^>]+)>', source, re.M)) - headers)
            if posixpath.normpath(posixpath.join(posixpath.dirname(path), header)) not in paths]


def flattened_overlay_mirrors(contents: dict[str, bytes]) -> list[str]:
    """A Git symlink blob must never become a regular source file."""
    return [f"regular overlay contains symlink target text instead of source: {path}"
            for path, content in sorted(contents.items())
            if re.fullmatch(rb'(?:\.\./)+[A-Za-z0-9_./-]+', content.strip())]


def missing_smbios_cache_types(overlay: bytes, header: bytes) -> list[str]:
    """The Type 7 cache fields changed from integers to structs in 202511."""
    required = set(re.findall(rb"\bSMBIOS_CACHE_SIZE(?:_2)?\b", overlay))
    declared = set(re.findall(rb"}\s*(SMBIOS_CACHE_SIZE(?:_2)?)\s*;", header))
    return [f"SmbiosMiscLib uses {name.decode()} absent from this EDK2 SmBios.h"
            for name in sorted(required - declared)]


def missing_package_declarations(paths: set[str], infs: dict[str, str]) -> list[str]:
    roots = PACKAGE_ROOTS + tuple(f"{overlay}/{component}" for overlay in OVERLAYS
                                  for component in ("edk2", "edk2-platforms"))
    problems = []
    for path, text in infs.items():
        in_packages = False
        for number, line in enumerate(text.splitlines(), 1):
            line = line.split("#", 1)[0].strip()
            if line.startswith("["):
                in_packages = line.lower().startswith("[packages")
            elif in_packages and re.fullmatch(r"[\w/.-]+\.dec", line):
                if not any(f"{root}/{line}" in paths for root in roots):
                    problems.append(f"{path}:{number}: missing package declaration: {line}")
    return problems


def missing_wrapper_dependencies(infs: dict[str, str], sources: dict[str, str]) -> list[str]:
    """A wrapper including a maintained C file also needs its INF dependencies."""
    sections = {"packages", "libraryclasses", "guids", "protocols", "ppis"}

    def entries(text: str) -> set[tuple[str, str]]:
        result = set()
        section = ""
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if line.startswith("["):
                section = line.strip("[]").split(".", 1)[0].lower()
            elif line and section in sections:
                result.add((section, line))
        return result

    problems = []
    # PlatformConfigDxe keeps the imported C implementation and vendor forms.
    # Dynamic-vs-fixed access can intentionally differ, but each PCD must exist.

    def pcds(text: str) -> set[str]:
        return set(re.findall(r"(?m)^\s*(g\w+\.Pcd\w+)\s*(?:#.*)?$", text))

    for path, descriptor in infs.items():
        if path.startswith("custom/overlay-experimental-uefi-settings/") and path.endswith("/PlatformConfigDxe/PlatformConfigDxe.inf"):
            imported = "src/" + path.split("/", 2)[2]
            for entry in sorted(pcds(infs.get(imported, "")) - pcds(descriptor)):
                problems.append(f"{path}: imported configuration UI requires {entry}")
    for wrapper, text in sources.items():
        for included in re.findall(r'^\s*#include "([^"]+\.c)"', text, re.M):
            target = posixpath.normpath(posixpath.join(posixpath.dirname(wrapper), included))
            for inf, descriptor in infs.items():
                if posixpath.dirname(inf) != posixpath.dirname(wrapper):
                    continue
                original = posixpath.join(posixpath.dirname(target), posixpath.basename(inf))
                if original not in infs:
                    continue
                for section, entry in sorted(entries(infs[original]) - entries(descriptor)):
                    problems.append(f"{inf}: included source {target} requires [{section}] {entry}")
    return problems


def missing_lto_library(paths: set[str], makefile: bytes) -> list[str]:
    """EDK2 moved its AArch64 LTO archive out of ArmPkg in 202408."""
    problems = []
    for directory in ("ArmPkg/Library/GccLto", "BaseTools/Bin/GccLto"):
        if directory.encode() not in makefile:
            continue
        if f"src/edk2/{directory}/liblto-aarch64.a" not in paths:
            problems.append(f"AArch64 LTO linker path {directory} has no support archive")
    return problems


def missing_configuration_manager_types(source: bytes, common: bytes, cix: bytes) -> list[str]:
    problems = []
    for name, header in ((b"CM_ARCH_COMMON_CPC_INFO", common), (b"CIX_AML_PSD_INFO", cix)):
        if name in source and name not in header:
            problems.append(f"ConfigurationManager uses {name.decode()} absent from its namespace headers")
    if b"CIX_AML_PSD_INFO" in cix and re.search(rb"\bAML_PSD_INFO\b", source):
        problems.append("ConfigurationManager uses upstream AML_PSD_INFO for the vendor PSD initializer")
    return problems


def missing_board_table_inputs(paths: set[str]) -> list[str]:
    """Board table overlays must retain the selected release's ASL inputs."""
    missing = []
    for board in ("O6", "O6N"):
        directory = f"edk2-platforms/Platform/Radxa/Orion/{board}/Drivers/AcpiPlatfomTables/"
        overlay = "custom/overlay/" + directory
        if overlay + "AcpiPlatfomTables.inf" not in paths:
            continue
        for path in sorted(paths):
            if path.startswith("src/" + directory) and path.endswith((".asl", ".asl.template", ".h")):
                counterpart = "custom/overlay/" + path[len("src/"):]
                if counterpart not in paths:
                    missing.append(f"missing board table input: {counterpart}")
    return missing


def unbalanced_asl_conditionals(text: str) -> list[str]:
    """Catch damaged conditional blocks before compiling a rendered board."""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
    stack = []
    problems = []
    for number, line in enumerate(text.splitlines(), 1):
        match = re.match(r"\s*#\s*(if|ifdef|ifndef|else|elif|endif)\b", line)
        if not match:
            continue
        directive = match[1]
        if directive in {"if", "ifdef", "ifndef"}:
            stack.append((number, False))
        elif not stack:
            problems.append(f"line {number}: #{directive} without an opening conditional")
        elif directive == "endif":
            stack.pop()
        elif stack[-1][1]:
            problems.append(f"line {number}: #{directive} after #else")
        elif directive == "else":
            stack[-1] = (stack[-1][0], True)
    problems.extend(f"line {number}: unterminated conditional" for number, _ in stack)
    return problems


def missing_module_infs(paths: set[str], overlay: str, libraries: set[str] | None = None) -> list[str]:
    """GenMake resolves MODULE_DIR separately from the module's INF pathname.

    An overlay directory containing one INF can therefore shadow another INF
    in the same imported directory. Checking for just *any* INF misses this.
    """
    directories = set()
    for path in paths:
        if not path.startswith(overlay + "/"):
            continue
        parent = posixpath.dirname(path)
        while parent != overlay:
            directories.add(parent)
            parent = posixpath.dirname(parent)
    missing = []
    for path in sorted(paths):
        # Libraries do not generate FFS UI/version sections or their INF
        # prerequisites. Their sibling INF need not be mirrored for this check.
        if libraries and path in libraries:
            continue
        if not path.startswith("src/edk2") or not path.lower().endswith(".inf"):
            continue
        counterpart = overlay + "/" + path[len("src/"):]
        if posixpath.dirname(counterpart) in directories and counterpart not in paths:
            missing.append(counterpart)
    return missing


def raw_mpam_needs_no_experimental_inf(
    paths: set[str], descriptors: dict[str, str], imported_inf: bytes,
) -> bool:
    """The verified raw ACPITABLE rule generates no GenMake UI/version dependency."""
    relative = MPAM_INF.removeprefix("src/")
    if not re.search(rb"(?m)^\s*MODULE_TYPE\s*=\s*USER_DEFINED\s*$", imported_inf):
        return False
    if f"{OVERLAYS[0]}/{relative}" not in paths:
        return False

    def selected(path: str) -> str:
        return next((descriptors[f"{root}/edk2-platforms/{path}"]
                     for root in (*reversed(OVERLAYS), "src")
                     if f"{root}/edk2-platforms/{path}" in descriptors), "")

    shared = selected("Platform/CIX/Sky1/Sky1Common.fdf.inc")
    uses = [" ".join(line.split("#", 1)[0].split())
            for line in shared.splitlines() if MPAM_MODULE in line.split("#", 1)[0]]
    if uses != [f"INF RuleOverride = ACPITABLE {MPAM_MODULE}"]:
        return False
    rule_header = "[Rule.Common.USER_DEFINED.ACPITABLE]"
    expected = "FILE FREEFORM = $(NAMED_GUID) { RAW ACPI |.acpi RAW ASL Optional |.aml }"
    for board in ("O6", "O6N"):
        fdf = selected(f"Platform/Radxa/Orion/{board}/{board}.fdf")
        if MPAM_MODULE in fdf or fdf.count(rule_header) != 1:
            return False
        rule = re.split(r"(?m)^[ \t]*\[", fdf.split(rule_header, 1)[1], maxsplit=1)[0]
        rule = " ".join(line.split("#", 1)[0] for line in rule.splitlines())
        if " ".join(rule.split()) != expected:
            return False
    return True


def missing_platform_inputs(paths: set[str], descriptors: dict[str, str], overlays: tuple[str, ...]) -> list[str]:
    """Check unconditional literal dependencies reachable from supported boards.

    This deliberately does not pretend to evaluate EDK2 expressions. Conditional
    and macro-dependent inputs are exercised by the actual firmware build jobs.
    """
    roots = tuple(f"{overlay}/{component}" for overlay in reversed(overlays)
                  for component in ("edk2", "edk2-platforms")) + PACKAGE_ROOTS

    def resolve(name: str) -> str | None:
        return next((f"{root}/{name}" for root in roots if f"{root}/{name}" in paths), None)

    pending = [f"Platform/Radxa/Orion/{board}/{board}.dsc" for board in ("O6", "O6N")]
    pending.extend(f"Platform/Radxa/Orion/{board}/{board}.fdf" for board in ("O6", "O6N")
                   if resolve(f"Platform/Radxa/Orion/{board}/{board}.fdf") is not None)
    visited = set()
    problems = []
    while pending:
        name = pending.pop()
        path = resolve(name)
        if path is None:
            problems.append(f"missing platform input: {name}")
            continue
        if path in visited:
            continue
        visited.add(path)
        depth = 0
        for number, line in enumerate(descriptors.get(path, "").splitlines(), 1):
            line = line.split("#", 1)[0].strip()
            if re.match(r"!if(?:n?def)?\b", line, re.IGNORECASE):
                depth += 1
            elif re.match(r"!endif\b", line, re.IGNORECASE):
                depth -= 1
            if depth or "$" in line:
                continue
            include = re.fullmatch(r"!include\s+([\w/.-]+)", line, re.IGNORECASE)
            if include:
                pending.append(include[1])
            for target in re.findall(r"(?:^|[\s|])([\w/.-]+\.inf)\b", line):
                if resolve(target) is None:
                    problems.append(f"{path}:{number}: missing platform input: {target}")
    return sorted(set(problems))


def source_input_problems(repo: Path, ref: str) -> list[str]:
    entries = tree_entries(repo, ref, ("src", "scripts", "custom/release-logging", *OVERLAYS))
    paths = set(entries)
    regular_overlays = {path: entry for path, entry in entries.items()
                        if path.startswith('custom/') and entry.mode != '120000'
                        and path.endswith(('.c', '.h', '.aslc', '.inf', '.dsc', '.dsc.inc', '.fdf', '.fdf.inc'))}
    overlay_blobs = git_blob_bytes_batch(repo, (entry.object_id for entry in regular_overlays.values()))
    infs = {path: entry for path, entry in entries.items() if path.startswith("src/edk2") and path.lower().endswith(".inf")}
    inf_blobs = git_blob_bytes_batch(repo, (entry.object_id for entry in infs.values()))
    libraries = {path for path, entry in infs.items() if re.search(rb"(?m)^\s*LIBRARY_CLASS\s*=", inf_blobs[entry.object_id])}
    problems = []
    problems.extend(flattened_overlay_mirrors({
        path: overlay_blobs[entry.object_id] for path, entry in regular_overlays.items()
    }))
    problems.extend(missing_board_table_inputs(paths))
    asl_entries = {path: entry for path, entry in entries.items()
                   if entry.mode != "120000" and path.endswith((".asl", ".asl.template"))
                   and "/edk2-platforms/" in path and ("/CIX/" in path or "/Radxa/" in path)}
    asl_blobs = git_blob_bytes_batch(repo, (entry.object_id for entry in asl_entries.values()))
    for path, entry in asl_entries.items():
        problems.extend(f"{path}: {error}" for error in unbalanced_asl_conditionals(asl_blobs[entry.object_id].decode("utf-8-sig")))
    fix_entries = {path: entries[path] for _, path, _, _ in BUILD_FIXES if path in entries}
    fix_blobs = git_blob_bytes_batch(repo, (entry.object_id for entry in fix_entries.values()))
    owning_runner = ROOT / "scripts/run_in_buildbox.sh"
    problems.extend(missing_build_fixes(
        {path: fix_blobs[entry.object_id] for path, entry in fix_entries.items()},
        owning_runner=owning_runner.read_bytes() if owning_runner.is_file() else None))
    lzma = "edk2/MdeModulePkg/Library/LzmaCustomDecompressLib/LzmaCustomDecompressLib.inf"
    contracts = ("src/" + lzma, "custom/overlay/" + lzma,
                 "custom/overlay/edk2-platforms/Platform/CIX/Sky1/Sky1Common.dsc.inc")
    if all(path in entries for path in contracts):
        values = git_blob_bytes_batch(repo, (entries[path].object_id for path in contracts))
        problems.extend(autogen_library_problems(*(values[entries[path].object_id] for path in contracts)))
    else:
        problems.append("missing custom AutoGen library repair inputs")
    tool_paths = ("src/Makefile", "src/edk2/BaseTools/Conf/tools_def.template")
    if all(path in entries for path in tool_paths):
        tool_blobs = git_blob_bytes_batch(repo, (entries[path].object_id for path in tool_paths))
        problems.extend(missing_toolchain(*(tool_blobs[entries[path].object_id] for path in tool_paths)))
        problems.extend(missing_tool_definitions(*(tool_blobs[entries[path].object_id] for path in tool_paths)))
        problems.extend(missing_lto_library(paths, tool_blobs[entries["src/Makefile"].object_id]))
    if all(path in entries for path in (SMBIOS_OVERLAY, SMBIOS_HEADER)):
        smbios_blobs = git_blob_bytes_batch(repo, (entries[path].object_id for path in (SMBIOS_OVERLAY, SMBIOS_HEADER)))
        problems.extend(missing_smbios_cache_types(*(smbios_blobs[entries[path].object_id]
                                                   for path in (SMBIOS_OVERLAY, SMBIOS_HEADER))))
    for module in (CONFIG_MANAGER, CONFIG_MANAGER.replace("src/", "custom/overlay/", 1), CPU_GENERATOR):
        if module not in entries:
            continue
        cm_paths = (module, COMMON_NAMESPACE, ACPI_NAMESPACE)
        cm_blobs = git_blob_bytes_batch(repo, (entries[path].object_id for path in cm_paths if path in entries))
        problems.extend(f"{module}: {problem}" for problem in missing_configuration_manager_types(*(
            cm_blobs[entries[path].object_id] if path in entries else b"" for path in cm_paths
        )))
    links = {path: entry for path, entry in entries.items() if entry.mode == "120000" and path.startswith("custom/")}
    blobs = git_blob_bytes_batch(repo, (entry.object_id for entry in links.values()))
    resolved_links = {}
    for path in links:
        target = path
        seen = set()
        while target in links and target not in seen:
            seen.add(target)
            text = blobs[links[target].object_id].decode("utf-8")
            target = posixpath.normpath(posixpath.join(posixpath.dirname(target), text))
        if target in seen or target.startswith(("/", "../")) or (target not in paths and not any(p.startswith(target + "/") for p in paths)):
            problems.append(f"unresolvable overlay symlink: {path} -> {target}")
        else:
            resolved_links[path] = target
    descriptor_entries = {
        path: entries[resolved_links.get(path, path)] for path in paths
        if path.endswith((".dsc", ".dsc.inc", ".fdf", ".fdf.inc"))
        and (entries[path].mode != "120000" or resolved_links.get(path) in entries)
    }
    tables = {path: entries[resolved_links.get(path, path)] for path in paths
              if path.startswith('custom/') and path.endswith('.aslc')
              and (entries[path].mode != '120000' or resolved_links.get(path) in entries)}
    table_blobs = git_blob_bytes_batch(repo, (entry.object_id for entry in tables.values()))
    problems.extend(missing_acpi_headers(paths, {
        path: table_blobs[entry.object_id].decode('utf-8-sig') for path, entry in tables.items()
    }))
    descriptor_blobs = git_blob_bytes_batch(repo, (entry.object_id for entry in descriptor_entries.values()))
    descriptors = {path: descriptor_blobs[entry.object_id].decode("utf-8-sig") for path, entry in descriptor_entries.items()}
    raw_mpam = raw_mpam_needs_no_experimental_inf(
        paths, descriptors, inf_blobs[infs[MPAM_INF].object_id] if MPAM_INF in infs else b"")
    for overlay in OVERLAYS:
        no_ffs_dependency = libraries | {MPAM_INF} if raw_mpam and overlay == OVERLAYS[1] else libraries
        problems.extend(f"missing overlay module: {path}"
                        for path in missing_module_infs(paths, overlay, no_ffs_dependency))
    for overlays in (OVERLAYS[:1], OVERLAYS):
        problems.extend(missing_platform_inputs(paths, descriptors, overlays))
    platform_infs = {
        path: entries[resolved_links.get(path, path)] for path in paths
        if path.endswith(".inf") and "/edk2-platforms/Platform/" in path
        and ("/CIX/" in path or "/Radxa/" in path)
        and (entries[path].mode != "120000" or resolved_links.get(path) in entries)
    }
    package_blobs = git_blob_bytes_batch(repo, (entry.object_id for entry in platform_infs.values()))
    inf_text = {path: package_blobs[entry.object_id].decode("utf-8-sig") for path, entry in platform_infs.items()}
    problems.extend(missing_package_declarations(paths, inf_text))
    wrappers = {path: entry for path, entry in entries.items()
                if path.startswith("custom/overlay-experimental-uefi-settings/")
                and path.endswith(".c") and entry.mode != "120000"}
    wrapper_blobs = git_blob_bytes_batch(repo, (entry.object_id for entry in wrappers.values()))
    problems.extend(missing_wrapper_dependencies(inf_text, {
        path: wrapper_blobs[entry.object_id].decode("utf-8-sig") for path, entry in wrappers.items()
    }))
    return sorted(set(problems))


def effective_source_refs(repo: Path) -> list[str]:
    """Replace immutable checkpoint preimages with their selected corrections.

    An explicit correction supersedes the checkpoint's build contract without
    rewriting its provenance. All other retained refs remain in the audit.
    Manifest and lifecycle checks validate the immutable preimages separately.
    """
    refs = set(unofficial_firmware_refs(repo))
    for edk2, checkpoints in unofficial_checkpoints_by_edk2(repo).items():
        for radxa in checkpoints:
            source = f"source/unofficial/{radxa}/{edk2}"
            correction = (active_unofficial_source_ref(repo, radxa, edk2)
                          or unofficial_source_ref(repo, radxa, edk2))
            if correction != source:
                refs.discard(source)
                refs.add(correction)
    return sorted(refs)


def source_catalogue_provenance(repo: Path, ref: str, lines: dict) -> tuple[str, str] | None:
    checkpoint = (UNOFFICIAL_CHECKPOINT_RE.fullmatch(ref) or UNOFFICIAL_CORRECTION_RE.fullmatch(ref)
                  or UNOFFICIAL_LINE_HISTORY_RE.fullmatch(ref))
    line = UNOFFICIAL_LINE_CURRENT_RE.fullmatch(ref)
    if checkpoint:
        release = checkpoint["radxa"]
    elif line and line["line"] in lines:
        release = lines[line["line"]]["current_radxa_release"]
    else:
        # Legacy EDK2-only refs and retained, unconfigured line tips still
        # require their package identity and layout, but have no release pin.
        return None
    vendor_ref = f"source/vendor/radxa/{release}/edk2-stable202208"
    return vendor_ref, rev_parse(repo, vendor_ref)


def main() -> None:
    refs = effective_source_refs(ROOT)
    _, lines = unofficial_line_policies(unofficial_source_policy(ROOT))
    current_catalogue = parse_catalogue((ROOT / "config/firmware-trust.json").read_bytes())
    components = ref_manifest_records(ROOT, "refs-cix.json")
    selected_refs = {active_unofficial_source_ref(ROOT, release, base)
                     or unofficial_source_ref(ROOT, release, base)
                     for base, releases in unofficial_checkpoints_by_edk2(ROOT).items() for release in releases}
    checked = {}
    catalogue_provenance = {}
    catalogue_path = "src/scripts/firmware-trust.json"
    problems = []
    for ref in refs:
        archived = ref not in selected_refs and bool(
            UNOFFICIAL_RELEASE_RE.fullmatch(ref) or UNOFFICIAL_LINE_HISTORY_RE.fullmatch(ref)
            or (ref == "source/unofficial/1.2/current" and "1.2" not in lines))
        tree = (tree_id(ROOT, ref), archived)
        if tree not in checked:
            checked[tree] = source_input_problems(ROOT, ref)
            entries = tree_entries(ROOT, ref, ("src/scripts", "scripts/debug_build_policy.py", CIX_SIGNING_KEYS))
            # Packaging executes inside rendered trees as well as from build.
            # Every retained checkpoint must carry the same mandatory verifier.
            for source, caller in (("scripts/debug_build_policy.py", "scripts/debug_build_policy.py"),
                                   ("src/scripts/debug_build_policy.py", "scripts/debug_build_policy.py"),
                                   ("src/scripts/bl33_layout.py", "scripts/bl33_layout.py"),
                                   ("src/scripts/build_bl33.py", "scripts/build_bl33.py"),
                                   ("src/scripts/warn_debug_categories.py", "scripts/warn_debug_categories.py"),
                                   ("src/scripts/firmware_chain.py", "scripts/firmware_chain.py"),
                                   ("src/scripts/check_release_debug.py", "scripts/check_release_debug.py"),
                                   ("src/scripts/prepare_release_logging.py", "scripts/prepare_release_logging.py")):
                entry = entries.get(source)
                if entry is None:
                    checked[tree].append(f"missing mandatory build validation input: {source}")
                else:
                    content = git_blob_bytes_batch(ROOT, [entry.object_id])[entry.object_id]
                    if archived and source in ARCHIVED_SIZING:
                        matches = hashlib.sha256(content).hexdigest() == ARCHIVED_SIZING[source]
                    else:
                        matches = content == (ROOT / caller).read_bytes()
                    if not matches:
                        checked[tree].append(f"build validation input differs from build branch: {source}")
            try:
                embedded = parse_catalogue(show_file(ROOT, ref, catalogue_path))
                package_fingerprints = tuple(
                    hashlib.sha256(show_file(ROOT, ref, f"{PACKAGE}/{name}")).hexdigest()
                    for name in PACKAGE_INPUTS
                )
                catalogue_provenance[tree] = compatible_reference(embedded, current_catalogue, package_fingerprints)
            except ReconstructionError as exc:
                checked[tree].append(f"{catalogue_path}: {exc}")
            validator_path = "src/scripts/validate_firmware_chain.py"
            validator_entry = entries.get(validator_path)
            if validator_entry is None:
                checked[tree].append(f"missing mandatory build validation input: {validator_path}")
            else:
                key_entries = {name: entries[f"{CIX_SIGNING_KEYS}/{name}"] for name in CIX_KEY_SHA256
                               if f"{CIX_SIGNING_KEYS}/{name}" in entries}
                helper_entry = entries.get("src/scripts/build_cix_release_bootloader2.sh")
                blobs = git_blob_bytes_batch(ROOT, [validator_entry.object_id, *(item.object_id for item in key_entries.values()),
                                                    *([helper_entry.object_id] if helper_entry else [])])
                validator = blobs[validator_entry.object_id]
                signing_keys = {name: blobs[item.object_id] for name, item in key_entries.items()}
                helper = blobs[helper_entry.object_id] if helper_entry else b""
                makefile = show_file(ROOT, ref, "src/Makefile", check=not archived)
                if not archived:
                    # Independent TF-A uses the published SoC signer even on
                    # lines without a bundled OP-TEE builder. Such lines must
                    # still carry the exact historical stock chain validator.
                    if (show_file(ROOT, ref, "src/scripts/independent_tf_a.py", check=False)
                            != (ROOT / "scripts/independent_tf_a.py").read_bytes()
                            or hashlib.sha256(signing_keys.get("cix_privatekey.pem", b"")).hexdigest()
                            != CIX_KEY_SHA256["cix_privatekey.pem"]):
                        checked[tree].append("independent TF-A helper or signing input differs")
                    if (set(signing_keys) == {"cix_privatekey.pem"}
                            and b"$(error CIX_RELEASE must be empty:" in makefile
                            and b"CIX_RELEASE_SIGNING_KEYS_DIR" not in makefile):
                        signing_keys = {}
                    if show_file(ROOT, ref, "scripts/orion-options.mk", check=False) != (
                            ROOT / "scripts/orion-options.mk").read_bytes():
                        checked[tree].append("driver selector rules differ from build")
                    for name in (b"ORION_FIRMWARE_NETWORK", b"ORION_RTL8126_UNDI", b"ORION_X86_OPROM_EMULATOR"):
                        if makefile.count(b"-D " + name + b"=") != 1:
                            checked[tree].append(f"missing or duplicated EDK2 selector {name.decode()}")
                    for command, expected in ((b"/build_bl33.py", 1), (b"/bl33_layout.py", 2)):
                        calls = [line for line in makefile.splitlines() if command in line and b"python3 " in line]
                        selector = b'--cix-release "$(CIX_RELEASE_NORMALIZED)"'
                        if len(calls) != expected or any(selector not in line for line in calls):
                            checked[tree].append(f"missing BL33 loader selection in {command.decode()}")
                checked[tree].extend(chain_validator_problems(
                    validator, signing_keys, helper,
                    (ROOT / "scripts/validate_firmware_chain.py").read_bytes(), archived=archived))
                profile = CIX_STMM_HELPER_PROFILES.get(hashlib.sha256(helper).hexdigest(), {})
                stmm_entries = {path: entries[path] for path in profile if path in entries}
                stmm_blobs = git_blob_bytes_batch(ROOT, [item.object_id for item in stmm_entries.values()])
                selected = secure_world_profile(ROOT, ref, components)
                checked[tree].extend(stmm_helper_problems(
                    helper, {path: stmm_blobs[item.object_id] for path, item in stmm_entries.items()},
                    secure_world_202611=bool(selected) and b"CIX_SECURE_WORLD := 202611" in makefile.splitlines()))
        problems.extend(f"{ref}: {problem}" for problem in checked[tree])
        if tree in catalogue_provenance:
            try:
                provenance = source_catalogue_provenance(ROOT, ref, lines)
                if provenance is not None:
                    require_provenance(catalogue_provenance[tree], *provenance)
            except ReconstructionError as exc:
                problems.append(f"{ref}: {catalogue_path}: {exc}")
    if problems:
        raise ReconstructionError("source build-input checks failed:\n" + "\n".join(problems))
    print(f"Source build inputs passed for {len(refs)} refs / {len(checked)} distinct trees")


if __name__ == "__main__":
    main_wrapper(main)
