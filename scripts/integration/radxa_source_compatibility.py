#!/usr/bin/env python3
"""Narrow Sky1 source adaptations for selected EDK2 interfaces."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess

from reconstruction_common import ReconstructionError, git, ref_exists, temp_dir
from integration.validate_radxa13_source import GitTree
from source_lifecycle import mirror_symlink_target

LEGACY_EXCEPTION = "ArmPkg/Library/ArmExceptionLib/ArmExceptionLib.inf"
DXE_EXCEPTION = "UefiCpuPkg/Library/CpuExceptionHandlerLib/DxeCpuExceptionHandlerLib.inf"
SKY1_DESCRIPTOR = "edk2-platforms/Platform/CIX/Sky1/Sky1Common.dsc.inc"
DESCRIPTORS = ("src/" + SKY1_DESCRIPTOR, "custom/overlay/" + SKY1_DESCRIPTOR)
ARM_LIB_OLD = "ArmPkg/Library/ArmLib/ArmBaseLib.inf"
ARM_LIB_NEW = "MdePkg/Library/ArmLib/ArmBaseLib.inf"
GCC_TOOL_DEFINITIONS = "src/edk2/BaseTools/Conf/tools_def.template"
STMM_GCC_PREFIX_FALLBACK = b"$(GCC_AARCH64_REAL_PREFIX)$(GCC5_AARCH64_REAL_PREFIX)"
GCC_BUILD_MAKEFILES = {
    # Radxa vendor recipe and the maintained recipe from the 202602 lineage.
    # Fingerprint only the affected lines, allowing unrelated recipe edits.
    "src/Makefile": {
        "334b5fe8d78b89974f61b6c44b9815f8c6ed499e8aec5f3d136b233bb7e8269e",
        "40bbc23d3404b94502485e47a6e365d11c6586f23f6e92d65f1947425ad095c4",
    },
    ".github/local/Makefile.local": {
        "60dcce273c27e0e3cda4ef7aaf72e34875e85500ec46bb1cff727ac8cc06afc7",
    },
}
TRANSFER_LIST_OLD = "ArmPkg/Library/ArmTransferListLib/ArmTransferListLib.inf"
TRANSFER_LIST_NEW = "MdePkg/Library/ArmTransferListLib/ArmTransferListLib.inf"
TRANSFER_LIST_INPUTS = (
    "MdePkg/Library/ArmTransferListLib/libtl/src/generic/transfer_list.c",
    "MdePkg/Library/ArmTransferListLib/libtl/include/transfer_list.h",
)
DEPENDENCY_BINDINGS = (
    ("GptLib", "MdeModulePkg/Universal/Disk/PartitionDxe/PartitionDxe.inf",
     "MdeModulePkg/Library/GptLib/GptLib.inf", "NetLib"),
    ("ArmSmcccSocIdLib", "ArmPkg/Universal/Smbios/ProcessorSubClassDxe/ProcessorSubClassDxe.inf",
     "ArmPkg/Library/ArmSmcccSocIdLib/ArmSmcccSocIdLib.inf", "ArmSmcLib"),
)


SECURE_BOOT_OVERLAY = (
    "custom/overlay/edk2/SecurityPkg/Library/SecureBootVariableProvisionLib/"
    "SecureBootVariableProvisionLib.c"
)

# A source port can reuse a reviewed result only with all three preimages.
PORT_RESOLUTIONS = {
    ("src/edk2/MdeModulePkg/Library/BootMaintenanceManagerUiLib/BootMaintenanceManagerCustomizedUiSupport.c", (
        "30f6b40fd31bc14ed961b6b3b4ebbcf3f6edee3f",
        "7b51523e8a275c8701b0dce2c26cff0e3cc0beb2",
        "62c99f9064603553e0285494a21f550cd74ee86c",
    )): (
        "source/unofficial/edk2-stable202611",
        "fec6b59c337fb47bed261966f181d55927ae3766",
    ),
    (SECURE_BOOT_OVERLAY, (
        "7f9fdd22d7fe2c12a0c31ed4c71fc42e6a049be4",
        "a3fb50051c9ff3ddf57544ffc4370a031df95bb0",
        "d136e1c5edd5721fbc0a06a5ce3094ac4687416f",
    )): (
        "source/unofficial/edk2-stable202611",
        "6541c6426d11ced26a8097b5f1703ce1c8a85b61",
    ),
    ("src/" + SKY1_DESCRIPTOR, (
        "92c7cd05a3154f4a4f4da55ae1c5082e60a3e15d",
        "53e563a8138b37a61c5f62ae8a44b1dd3dd4425e",
        "fddad352e57f18fca47c55a3cdfbbc08ed8faf75",
    )): (
        "source/unofficial/1.2.1/edk2-stable202611",
        "51e4872f286df8788f22716f6a35e55c464ede9f",
    ),
    ("custom/overlay/edk2/BaseTools/Source/Python/Workspace/DscBuildData.py", (
        "73c6ee40061b941ae078df34750efbb3f9737897",
        "8fd949dc50b640ef9257672068abe5a070cafdc1",
        "517994d007d2b9fe050cddc75027a99d8a7d19af",
    )): (
        "source/unofficial/1.3.1/edk2-stable202305",
        "c2ef0d999e3cf16ae85e01335d4a98f167c2ee56",
    ),
    (SECURE_BOOT_OVERLAY, (
        "bed1fe86205d8d70c2e9392d6dd065b97e31a20a",
        "d6046c85d24792b614cb43f9c4f5317971d58e45",
        "d136e1c5edd5721fbc0a06a5ce3094ac4687416f",
    )): (
        "source/unofficial/1.3.1/edk2-stable202305",
        "26a9cee68910254914fc2ccc7940c6c374169f67",
    ),
}


def reviewed_port_resolution(repo: Path, path: str, inputs: tuple[str, ...]) -> str | None:
    expected = PORT_RESOLUTIONS.get((path, inputs))
    if not expected:
        return None
    ref, postimage = expected
    if not ref_exists(repo, ref):
        return None
    entry = git(repo, "ls-tree", ref, "--", path).stdout
    if entry != f"100644 blob {postimage}\t{path}\n":
        return None
    return ref


def inf_library_classes(data: bytes) -> set[str]:
    """Read common/AArch64 INF dependencies, excluding other architectures."""
    result = set()
    selected = False
    for raw in data.splitlines():
        line = raw.split(b"#", 1)[0].strip()
        if line.startswith(b"["):
            selected = line.lower() in (b"[libraryclasses]", b"[libraryclasses.common]",
                                        b"[libraryclasses.aarch64]")
        elif selected and re.fullmatch(rb"\w+", line):
            result.add(line.decode("ascii"))
    return result


def add_library_binding(data: bytes, name: str, provider: str, anchor: str) -> bytes:
    """Insert a reviewed binding in its common scope and matching runtime scope."""
    scopes = {b"[libraryclasses]", b"[libraryclasses.common]"}
    if name == "ArmSmcccSocIdLib":
        scopes.add(b"[libraryclasses.common.dxe_runtime_driver]")
    lines = data.splitlines(keepends=True)
    section = b""
    sections: dict[bytes, list[int]] = {}
    for index, raw in enumerate(lines):
        line = raw.split(b"#", 1)[0].strip()
        if line.startswith(b"["):
            section = line.lower()
        if section in scopes:
            sections.setdefault(section, []).append(index)
    if not (set(sections) & {b"[libraryclasses]", b"[libraryclasses.common]"}):
        raise ReconstructionError("missing common Sky1 library scope")
    insertions = {}
    for scope, indexes in sections.items():
        existing = [index for index in indexes
                    if re.match(rb"\s*" + name.encode() + rb"\s*\|", lines[index])]
        if existing:
            continue
        anchors = [index for index in indexes
                   if re.match(rb"\s*" + anchor.encode() + rb"\s*\|", lines[index])]
        if len(anchors) != 1:
            raise ReconstructionError(f"unexpected {anchor} anchor for {name} in {scope.decode()}")
        index = anchors[0]
        newline = b"\r\n" if lines[index].endswith(b"\r\n") else b"\n"
        indent = re.match(rb"[ \t]*", lines[index])[0]
        insertions[index] = indent + name.encode() + b"|" + provider.encode() + newline
    return b"".join(line + insertions.get(index, b"") for index, line in enumerate(lines))


def update_transfer_list_binding(tree: GitTree, path: str, data: bytes) -> bytes:
    """Use the MdePkg provider when the ArmPkg implementation was removed."""
    if "src/edk2/" + TRANSFER_LIST_OLD in tree.entries or TRANSFER_LIST_OLD.encode() not in data:
        return data

    for required in (TRANSFER_LIST_NEW, *TRANSFER_LIST_INPUTS):
        if "src/edk2/" + required not in tree.entries:
            raise ReconstructionError(f"{path}: missing relocated Transfer List input: {required}")
    provider = tree.blob(tree.resolve("src/edk2/" + TRANSFER_LIST_NEW))
    if not re.search(rb"(?m)^[ \t]*LIBRARY_CLASS[ \t]*=[ \t]*ArmTransferListLib[ \t]*\r?$", provider):
        raise ReconstructionError(f"{path}: relocated Transfer List provider does not declare ArmTransferListLib")

    binding = rb"(?m)^([ \t]*ArmTransferListLib[ \t]*\|[ \t]*)"
    if re.search(binding + re.escape(TRANSFER_LIST_NEW.encode()), data):
        raise ReconstructionError(f"{path}: both Transfer List providers are selected")
    rewritten, count = re.subn(
        binding + re.escape(TRANSFER_LIST_OLD.encode()) + rb"([ \t]*(?:#[^\r\n]*)?\r?$)",
        lambda match: match[1] + TRANSFER_LIST_NEW.encode() + match[2],
        data,
    )
    if count != 1 or TRANSFER_LIST_OLD.encode() in rewritten:
        raise ReconstructionError(f"{path}: unexpected old Transfer List binding")
    return rewritten


def update_arm_lib_binding(tree: GitTree, path: str, data: bytes) -> bytes:
    """Retarget a single Sky1 ArmLib binding after the provider moves."""
    if "src/edk2/" + ARM_LIB_OLD in tree.entries or ARM_LIB_OLD.encode() not in data:
        return data
    replacement = "src/edk2/" + ARM_LIB_NEW
    inf = tree.blob(tree.resolve(replacement)) if replacement in tree.entries else b""
    if not (re.search(rb"(?m)^[ \t]*LIBRARY_CLASS[ \t]*=[ \t]*ArmLib[ \t]*\r?$", inf)
            and re.search(rb"(?m)^\[Sources\.AARCH64\]\r?$", inf)):
        raise ReconstructionError(f"{path}: missing relocated AArch64 ArmLib provider")
    binding = rb"(?m)^([ \t]*ArmLib[ \t]*\|[ \t]*)"
    if re.search(binding + re.escape(ARM_LIB_NEW.encode()), data):
        raise ReconstructionError(f"{path}: both ArmBaseLib providers are selected")
    result, count = re.subn(
        binding + re.escape(ARM_LIB_OLD.encode()) + rb"([ \t]*(?:#[^\r\n]*)?\r?$)",
        lambda match: match[1] + ARM_LIB_NEW.encode() + match[2],
        data,
    )
    if count != 1 or ARM_LIB_OLD.encode() in result:
        raise ReconstructionError(f"{path}: unexpected obsolete ArmBaseLib binding")
    return result


def gcc_toolchain_updates(tree: GitTree, updates: dict[str, bytes]) -> dict[str, bytes]:
    """Migrate reviewed firmware recipes when the selected EDK2 drops GCC5."""
    if GCC_TOOL_DEFINITIONS not in tree.entries:
        return {}
    tools = tree.blob(GCC_TOOL_DEFINITIONS)
    if re.search(rb"(?m)^\*_GCC5_AARCH64_CC_PATH[ \t]*=", tools):
        return {}
    result = {}
    for path, preimages in GCC_BUILD_MAKEFILES.items():
        if path not in tree.entries:
            continue
        original = tree.blob(path)
        if b"GCC5" not in original:
            continue
        if (path == LTO_MAKEFILE and original.count(b"GCC5") == 1
                and STMM_GCC_PREFIX_FALLBACK in original
                and re.search(rb"(?m)^\t[^\r\n]*\bbuild -a AARCH64 -t GCC(?:[ \t]|\r?$)", original)):
            # The independently pinned StandaloneMM build accepts either
            # prefix variable even when the main firmware selects GCC.
            continue
        if not re.search(rb"(?m)^\*_GCC_AARCH64_CC_PATH[ \t]*=[ \t]*ENV\(GCC_AARCH64_PREFIX\)gcc[ \t]*\r?$", tools):
            raise ReconstructionError(f"{path}: missing replacement AArch64 GCC toolchain")
        rows = [line for line in original.splitlines() if b"GCC5" in line]
        fingerprint = hashlib.sha256(b"\n".join(rows)).hexdigest()
        if fingerprint not in preimages or tree.entries[path].mode != "100644":
            raise ReconstructionError(f"{path}: unexpected GCC5 recipe preimage")
        result[path] = updates.get(path, original).replace(b"GCC5", b"GCC")
    return result


RADXA_LOGO_INF = "src/edk2-platforms/Platform/Radxa/Drivers/Logo/LogoDxe.inf"


def logo_module_updates(tree: GitTree) -> dict[str, bytes]:
    """Pair Radxa's embedded bitmap with the selected upstream LogoDxe code."""
    if RADXA_LOGO_INF not in tree.entries:
        return {}
    path = tree.resolve(RADXA_LOGO_INF)
    data = tree.blob(path)
    if b"MdeModulePkg/Logo/Logo.c" not in data:
        return {}
    logo = "src/edk2/MdeModulePkg/Logo/"
    if b"PcdGetPtr (PcdLogoFileGuid)" not in tree.blob(logo + "Logo.c"):
        return {}
    for name in ("Logo.h", "LogoImageId.c"):
        if logo + name not in tree.entries:
            raise ReconstructionError(f"missing selected upstream logo input: {name}")
    if b"gEfiMdeModulePkgTokenSpaceGuid.PcdLogoFileGuid" in data:
        return {}
    anchors = (
        (b"  MdeModulePkg/Logo/Logo.c", (
            b"  MdeModulePkg/Logo/Logo.c",
            b"  MdeModulePkg/Logo/Logo.h",
            b"  MdeModulePkg/Logo/LogoImageId.c",
        )),
        (b"  DebugLib", (
            b"  DebugLib", b"  BmpSupportLib", b"  DxeServicesLib",
            b"  MemoryAllocationLib", b"  PcdLib", b"", b"[Pcd]",
            b"  gEfiMdeModulePkgTokenSpaceGuid.PcdLogoFileGuid ## CONSUMES",
        )),
    )
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    for line, replacement in anchors:
        before = newline + line + newline
        if data.count(before) != 1:
            raise ReconstructionError(f"{path}: unexpected logo descriptor anchor {line!r}")
        data = data.replace(before, newline + newline.join(replacement) + newline, 1)
    return {path: data}


def source_library_updates(tree: GitTree) -> dict[str, bytes]:
    """Adapt known dependencies together, gated on the selected consumer INFs."""
    updates = exception_library_updates(tree)
    updates.update(acpi_helper_updates(tree))
    updates.update(aml_library_updates(tree))
    updates.update(logo_module_updates(tree))
    updates.update(lto_linker_updates(tree))
    updates.update(gcc_toolchain_updates(tree, updates))
    updates.update(console_fdt_updates(tree))
    for path in DESCRIPTORS:
        if path not in tree.entries:
            continue
        resolved = tree.resolve(path)
        data = update_transfer_list_binding(tree, resolved, updates.get(resolved, tree.blob(resolved)))
        data = update_arm_lib_binding(tree, resolved, data)
        for name, consumer, provider, anchor in DEPENDENCY_BINDINGS:
            if not re.search(rb"(?m)^[ \t]*" + re.escape(consumer.encode()) + rb"(?:[ \t{\r]|$)", data):
                continue
            consumer_path = "src/edk2/" + consumer
            if consumer_path not in tree.entries:
                raise ReconstructionError(f"missing selected library consumer: {consumer}")
            if name not in inf_library_classes(tree.blob(tree.resolve(consumer_path))):
                continue
            provider_path = "src/edk2/" + provider
            if provider_path not in tree.entries:
                raise ReconstructionError(f"missing selected dependency provider: {provider}")
            declaration = rb"(?m)^[ \t]*LIBRARY_CLASS[ \t]*=[ \t]*" + name.encode() + rb"(?:[ \t|\r]|$)"
            if not re.search(declaration, tree.blob(tree.resolve(provider_path))):
                raise ReconstructionError(f"selected provider does not declare {name}: {provider}")
            data = add_library_binding(data, name, provider, anchor)
        if data != tree.blob(resolved):
            if tree.entries[resolved].mode != "100644":
                raise ReconstructionError(f"unexpected Sky1 descriptor mode: {resolved}")
            updates[resolved] = data
    return updates


LTO_MAKEFILE = "src/Makefile"
LTO_OLD_PATH = "ArmPkg/Library/GccLto"
LTO_NEW_PATH = "BaseTools/Bin/GccLto"


def lto_linker_updates(tree: GitTree) -> dict[str, bytes]:
    """Carry the two custom linker flags across the EDK2 archive relocation."""
    if LTO_MAKEFILE not in tree.entries or f"src/edk2/{LTO_OLD_PATH}/liblto-aarch64.a" in tree.entries:
        return {}
    data = tree.blob(LTO_MAKEFILE)
    old = b"-L\\$$(WORKSPACE)/" + LTO_OLD_PATH.encode() + b" -llto-aarch64"
    if old not in data:
        return {}
    archive = f"src/edk2/{LTO_NEW_PATH}/liblto-aarch64.a"
    library = tree.blob(archive) if archive in tree.entries else b""
    if not library.startswith(b"\x7fELF\x02\x01") or library[16:20] != b"\x01\x00\xb7\x00":
        raise ReconstructionError("missing replacement AArch64 LTO library")
    start = re.search(rb'\tif \[\[ "\$\(ARTEFACT_MODE\)" == "custom" \]\]; then \\\r?\n\t\tlto_flag=', data)
    end = data.find(b'\tif [[ "$${#tool_def_overrides[@]}"', start.end()) if start else -1
    if not start or end < 0 or tree.entries[LTO_MAKEFILE].mode != "100644" or data.count(old) != 2:
        raise ReconstructionError("unexpected custom AArch64 LTO recipe preimage")
    recipe = data[start.start():end]
    flags = re.findall(rb'(?m)^\t\t\t" *(DEBUG|RELEASE)_GCC5_AARCH64_DLINK_FLAGS = [^\r\n]*'
                       + re.escape(old), recipe)
    if sorted(flags) != [b"DEBUG", b"RELEASE"]:
        raise ReconstructionError("expected one DEBUG and one RELEASE custom AArch64 LTO binding")
    return {LTO_MAKEFILE: data.replace(old, old.replace(LTO_OLD_PATH.encode(), LTO_NEW_PATH.encode()))}


CONSOLE_PREF_MODULE = (
    "custom/overlay-experimental-uefi-settings/edk2/EmbeddedPkg/Drivers/ConsolePrefDxe/ConsolePrefDxe"
)
CONSOLE_PREF_SOURCE = CONSOLE_PREF_MODULE + ".c"
CONSOLE_PREF_LEGACY_BLOB = "fc5f56e0c8224c6108685a3a1f7d57668a411227"


def console_fdt_updates(tree: GitTree) -> dict[str, bytes]:
    """Port the reviewed experimental console overlay to public FDT wrappers."""
    if (CONSOLE_PREF_SOURCE not in tree.entries
            or "src/edk2/EmbeddedPkg/Include/libfdt.h" in tree.entries):
        return {}
    data = tree.blob(CONSOLE_PREF_SOURCE)
    if b"#include <libfdt.h>" not in data:
        return {}
    entry = tree.entries[CONSOLE_PREF_SOURCE]
    if entry.mode != "100644" or entry.oid != CONSOLE_PREF_LEGACY_BLOB:
        raise ReconstructionError("unexpected legacy console FDT source")
    header = "src/edk2/MdePkg/Include/Library/FdtLib.h"
    descriptor = CONSOLE_PREF_MODULE + ".inf"
    if (header not in tree.entries or descriptor not in tree.entries
            or "FdtLib" not in inf_library_classes(tree.blob(descriptor))):
        raise ReconstructionError("missing public FDT header or console FdtLib binding")
    declarations = tree.blob(header)
    for old, wrapper in ((b"fdt_path_offset", b"FdtPathOffset"),
                         (b"fdt_delprop", b"FdtDelProp"), (b"fdt_strerror", b"FdtStrerror")):
        if not re.search(rb"(?m)^" + wrapper + rb"\s*\(", declarations) or data.count(old) != 1:
            raise ReconstructionError(f"missing reviewed console FDT interface: {wrapper.decode()}")
        data = data.replace(old, wrapper, 1)
    return {CONSOLE_PREF_SOURCE: data.replace(b"#include <libfdt.h>", b"#include <Library/FdtLib.h>", 1)}


ACPI_TABLE_DIRECTORY = "custom/overlay/edk2-platforms/Platform/CIX/Sky1/Drivers/AcpiSocTables/"
ACPI_LIB_HEADER = "src/edk2/EmbeddedPkg/Include/Library/AcpiLib.h"
ACPI_HELPER_HEADER = "src/edk2/MdeModulePkg/Include/AcpiHelperMacros.h"
ACPI_MACRO_RENAMES = {"NULL_GAS": "ACPI_NULL_GAS", "ARM_GAS32": "ACPI_GAS32"}


def acpi_helper_updates(tree: GitTree) -> dict[str, bytes]:
    """Adapt custom table producers when the selected EDK2 removed old GAS macros.

    Imported table bytes stay intact. A mirror needing adaptation becomes a
    regular custom overlay; unaffected mirrors retain their exact symlink blob.
    """
    if ACPI_LIB_HEADER not in tree.entries:
        return {}
    library = tree.blob(tree.resolve(ACPI_LIB_HEADER))
    updates = {}
    for name in ("Fadt", "Dbg2", "Spcr"):
        path = ACPI_TABLE_DIRECTORY + name + ".aslc"
        if path not in tree.entries:
            continue
        data = tree.blob(tree.resolve(path))
        needed = [old for old in ACPI_MACRO_RENAMES
                  if re.search(rb"\b" + old.encode() + rb"\b", data)
                  and not re.search(rb"(?m)^#define[ \t]+" + old.encode() + rb"\b", library)]
        if not needed:
            continue
        if ACPI_HELPER_HEADER not in tree.entries:
            raise ReconstructionError("missing selected ACPI helper macro header")
        helper = tree.blob(tree.resolve(ACPI_HELPER_HEADER))
        for old in needed:
            new = ACPI_MACRO_RENAMES[old]
            if not re.search(rb"(?m)^#define[ \t]+" + new.encode() + rb"\b", helper):
                raise ReconstructionError(f"selected ACPI helper header lacks {new}")
            data = re.sub(rb"\b" + old.encode() + rb"\b", new.encode(), data)
        include = b"#include <AcpiHelperMacros.h>"
        if include not in data:
            anchor = rb"(?m)^#include <Library/AcpiLib.h>(\r?\n)"
            data, count = re.subn(anchor, lambda m: include + m[1] + m[0], data)
            if count != 1:
                raise ReconstructionError(f"unexpected ACPI library include in {path}")
        if tree.entries[path].mode not in ("100644", "120000"):
            raise ReconstructionError(f"unexpected ACPI table mode: {path}")
        updates[path] = data
    return updates


AML_MODULE = "edk2-platforms/Platform/CIX/Sky1/Library/Acpi/CIX/AmlLib/"
AML_OVERLAY = "custom/overlay/" + AML_MODULE
AML_CODEGEN = AML_OVERLAY + "CodeGen/AmlCodeGen.c"
AML_PUBLIC_HEADER = "src/edk2/DynamicTablesPkg/Include/Library/AmlLib/AmlLib.h"
# Reviewed source evidence: the vendor's 202208/202605 private method and the
# public declaration added by upstream 95a7323e86126560e0a37b3801bc6c12a8428cda.
AML_PRIVATE_METHOD_SHA256 = "8ca9649636e27e94d53f6d2d87c7c51187f3858f59902d6ca0ae6462de3933f6"
# The retained public provider also spells these two pointer types using
# the AML_HANDLE typedefs. Its method body is identical. Only accept this
# declaration on the public path, never to export an unknown private method.
AML_HANDLE_METHOD_SHA256 = "f074603dcc646f89011dae567952a34826e12658e58b136ae7fcedb6a61814bf"
AML_PUBLIC_SIGNATURE_SHA256 = "6958de4323d7d97369eb5f257ab17e7948642b64d796380757b649445d5336c6"


def aml_library_updates(tree: GitTree) -> dict[str, bytes]:
    """Export the vendor method through a custom module when EDK2 exposes it.

    The selected CIX instance supplies AmlLib in place of the upstream instance.
    Its method already has the public API's ABI through AML_HANDLE. Preserve
    its implementation and callers; remove only the obsolete static linkage.
    """
    if AML_PUBLIC_HEADER not in tree.entries:
        return {}
    header = tree.blob(tree.resolve(AML_PUBLIC_HEADER))
    if not re.search(rb"(?m)^[ \t]*AmlCodeGenMethod[ \t]*\(", header):
        return {}
    binding = rb"(?m)^[ \t]*AmlLib[ \t]*\|[ \t]*" + re.escape(
        AML_MODULE.removeprefix("edk2-platforms/").encode() + b"AmlLib.inf") + rb"[ \t]*\r?$"
    if not any(path in tree.entries and re.search(binding, tree.blob(tree.resolve(path)))
               for path in DESCRIPTORS if path.startswith("custom/")):
        return {}
    prototype = re.search(rb"(?m)^EFI_STATUS\r?\nEFIAPI\r?\nAmlCodeGenMethod\s*\([^;]+;", header)
    if (prototype is None or hashlib.sha256(re.sub(rb"\s+", b"", prototype[0])).hexdigest()
            != AML_PUBLIC_SIGNATURE_SHA256):
        raise ReconstructionError("unreviewed public AML method signature")
    imported = "src/" + AML_MODULE
    source = AML_CODEGEN if AML_CODEGEN in tree.entries else imported + "CodeGen/AmlCodeGen.c"
    if source not in tree.entries:
        raise ReconstructionError("missing selected CIX AML method implementation")
    data = tree.blob(tree.resolve(source))
    pattern = rb"(?m)^STATIC(\r?\n)(EFI_STATUS\r?\nEFIAPI\r?\nAmlCodeGenMethod[ \t]*\()"
    private = re.search(pattern, data)
    if private:
        normalized = data.replace(b"\r\n", b"\n")
        declaration = re.search(rb"(?m)^STATIC\nEFI_STATUS\nEFIAPI\nAmlCodeGenMethod\s*\(", normalized)
        try:
            end = normalized.index(b"\n}", declaration.end()) + 2
        except (ValueError, AttributeError) as exc:
            raise ReconstructionError("invalid private CIX AML method body") from exc
        method = normalized[declaration.start():end]
        if hashlib.sha256(method).hexdigest() != AML_PRIVATE_METHOD_SHA256:
            raise ReconstructionError("unreviewed private CIX AML method implementation")
    rewritten, count = re.subn(pattern, lambda match: match[2], data)
    if count == 0:
        # Ignore comments only to detect unfamiliar private declaration layouts.
        # Never use this comparison view to rewrite imported source bytes.
        tokens = re.sub(rb"/\*.*?\*/|//[^\r\n]*", b" ", data, flags=re.S)
        if re.search(rb"\bSTATIC\s+EFI_STATUS\s+EFIAPI\s+AmlCodeGenMethod\s*\(", tokens):
            raise ReconstructionError("unreviewed private CIX AML method declaration")
        if AML_CODEGEN not in tree.entries:
            return {}
        normalized = data.replace(b"\r\n", b"\n")
        declaration = re.search(rb"(?m)^EFI_STATUS\nEFIAPI\nAmlCodeGenMethod\s*\(", normalized)
        try:
            end = normalized.index(b"\n}", declaration.end()) + 2
        except (ValueError, AttributeError) as exc:
            raise ReconstructionError("invalid custom CIX AML method body") from exc
        method = b"STATIC\n" + normalized[declaration.start():end]
        if hashlib.sha256(method).hexdigest() not in {AML_PRIVATE_METHOD_SHA256, AML_HANDLE_METHOD_SHA256}:
            raise ReconstructionError("unreviewed custom CIX AML method implementation")
    elif count != 1:
        raise ReconstructionError("unexpected private CIX AML method declarations")
    inf = imported + "AmlLib.inf"
    if inf not in tree.entries or not re.search(
            rb"(?m)^[ \t]*LIBRARY_CLASS[ \t]*=[ \t]*AmlLib[ \t]*\r?$",
            tree.blob(tree.resolve(inf))):
        raise ReconstructionError("selected CIX AML provider does not declare AmlLib")
    if not re.search(rb"(?m)^[ \t]*\*_\*_\*_CC_FLAGS[ \t]*=[ \t]*-DAML_HANDLE[ \t]*\r?$",
                     tree.blob(tree.resolve(inf))):
        raise ReconstructionError("selected CIX AML provider lacks reviewed AML_HANDLE ABI")
    updates = {AML_CODEGEN: rewritten} if rewritten != data or source != AML_CODEGEN else {}
    # EDK2 module resolution selects a directory as a unit. Complete that unit
    # with canonical imported-source mirrors rather than a partial overlay.
    for path, entry in tree.entries.items():
        if not path.startswith(imported):
            continue
        overlay = "custom/overlay/" + path.removeprefix("src/")
        if overlay in tree.entries or overlay in updates:
            continue
        if entry.mode != "100644":
            raise ReconstructionError(f"unexpected imported CIX AML module mode: {path}")
        updates[overlay] = mirror_symlink_target(overlay).encode()
    # The delegated firmware Makefile owns FV freshness even when invoked
    # directly in a rendered tree. The build-branch caller cannot observe those
    # local edits. Carry this custom-only dependency with its source overlay.
    makefile = "src/Makefile"
    if makefile not in tree.entries:
        raise ReconstructionError("missing delegated AML build dependency owner")
    data = tree.blob(makefile)
    dependency = (b"\t$(wildcard $(CUSTOM_OVERLAY_ROOT)/" + AML_MODULE.encode() +
                  b"* $(CUSTOM_OVERLAY_ROOT)/" + AML_MODULE.encode() + b"*/*) \\\n")
    if dependency not in data:
        anchor = b"CUSTOM_EDK2_OVERLAY_SOURCES := \\\n"
        if data.count(anchor) != 1:
            raise ReconstructionError("unexpected custom AML build dependency anchor")
        updates[makefile] = data.replace(anchor, anchor + dependency, 1)
    return updates


def compatibility_update_mode(path: str, data: bytes) -> str:
    """Give generated module mirrors symlink mode; source edits remain regular."""
    if path.startswith(AML_OVERLAY) and data == mirror_symlink_target(path).encode():
        return "120000"
    return "100644"


def exception_library_updates(tree: GitTree) -> dict[str, bytes]:
    """Change only an obsolete Sky1 binding when the replacement supports AArch64."""
    if "src/edk2/" + LEGACY_EXCEPTION in tree.entries:
        return {}
    updates = {}
    for path in DESCRIPTORS:
        if path not in tree.entries:
            continue
        resolved = tree.resolve(path)
        data = tree.blob(resolved)
        if LEGACY_EXCEPTION.encode() not in data:
            continue
        replacement = "src/edk2/" + DXE_EXCEPTION
        if replacement not in tree.entries:
            raise ReconstructionError("missing replacement AArch64 exception library")
        inf = tree.blob(tree.resolve(replacement))
        if not re.search(rb"(?m)^\[Sources\.AARCH64\]\r?$", inf):
            raise ReconstructionError("replacement exception library lacks AArch64 sources")
        pattern = (rb"(?m)^(\s*CpuExceptionHandlerLib\s*\|\s*)" +
                   re.escape(LEGACY_EXCEPTION.encode()) + rb"([ \t]*(?:#[^\r\n]*)?\r?$)")
        rewritten, count = re.subn(pattern, lambda m: m[1] + DXE_EXCEPTION.encode() + m[2], data)
        if count != 1 or LEGACY_EXCEPTION.encode() in rewritten:
            raise ReconstructionError(f"unexpected obsolete exception-library binding: {path}")
        if tree.entries[resolved].mode != "100644":
            raise ReconstructionError(f"unexpected Sky1 descriptor mode: {resolved}")
        updates[resolved] = rewritten
    return updates


def adapt_source_libraries(repo: Path, candidate: str) -> str:
    """Make a child commit; do not move refs or rewrite imported inputs."""
    tree = GitTree(repo, candidate)
    updates = source_library_updates(tree)
    if not updates:
        return candidate
    with temp_dir(repo, "radxa-library-index-") as scratch:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(scratch) / "index"))

        def indexed(*args: str) -> str:
            return subprocess.run(["git", "-C", str(repo), *args], env=env,
                                  check=True, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True).stdout.strip()
        indexed("read-tree", candidate)
        for path, data in updates.items():
            oid = subprocess.run(["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
                                 input=data, check=True, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE).stdout.decode().strip()
            indexed("update-index", "--add", "--cacheinfo", compatibility_update_mode(path, data), oid, path)
        result = indexed("write-tree")
    message = ("source: adapt Sky1 interfaces to selected EDK2\n\n"
               f"Source-Compatibility-Input: {candidate}\n"
               "Source-Compatibility-Upstream: d2fc49ac55eae1366d4fdf262129313d08b23d19\n"
               "Source-Compatibility-Upstream: 00a865d595591fef44dc9f23353f5c3d50152e04\n"
               "Source-Compatibility-Upstream: 5c6e9d475fe2943f2844ca879785c198588a30d0\n"
               "Source-Compatibility-Upstream: 3b61f4d266ba8e8a4c320a06295637b01f098c2b\n"
               "Source-Compatibility-Upstream: 95a7323e86126560e0a37b3801bc6c12a8428cda\n")
    if any(
        path in DESCRIPTORS and TRANSFER_LIST_OLD.encode() in tree.blob(path)
        and TRANSFER_LIST_NEW.encode() in data
        for path, data in updates.items()
    ):
        message += "Source-Compatibility-Upstream: 4a3d7ecc88d (ArmTransferListLib moved to MdePkg)\n"
    if RADXA_LOGO_INF in updates:
        message += "Source-Compatibility-Upstream: d1c50b3609e (LogoDxe FV fallback dependencies)\n"
    if (LTO_MAKEFILE in updates and LTO_OLD_PATH.encode() in tree.blob(LTO_MAKEFILE)
            and LTO_NEW_PATH.encode() in updates[LTO_MAKEFILE]):
        message += "Source-Compatibility-Upstream: 990bc4e5627 (GccLto archive relocation to BaseTools)\n"
    if any(path in DESCRIPTORS and ARM_LIB_OLD.encode() in tree.blob(path)
           and ARM_LIB_NEW.encode() in data for path, data in updates.items()):
        message += "Source-Compatibility-Upstream: 87148bcc25b (ArmLib moved to MdePkg)\n"
    if any(path in updates and b"GCC5" in tree.blob(path) and b"GCC5" not in updates[path]
           for path in GCC_BUILD_MAKEFILES):
        message += "Source-Compatibility-Upstream: bdadb269e37 (AArch64 GCC5 removed)\n"
    if CONSOLE_PREF_SOURCE in updates:
        message += "Source-Compatibility-Upstream: 030d01f8004 (EmbeddedPkg libfdt removed)\n"
    if any(path.startswith(AML_OVERLAY) for path in updates):
        source = "src/" + AML_MODULE + "CodeGen/AmlCodeGen.c"
        message += (f"Source-Compatibility-AML-Header: {AML_PUBLIC_HEADER}={tree.entries[tree.resolve(AML_PUBLIC_HEADER)].oid}\n"
                    f"Source-Compatibility-AML-Vendor: {source}={tree.entries[tree.resolve(source)].oid}\n"
                    "Source-Compatibility-AML-Precedent: 82651824536e2c742b326c140417441735805706\n"
                    "Source-Compatibility-AML-Precedent: 9916f3e32fadf9119836fcf3c308e2322e6f16be\n")
    return git(repo, "commit-tree", result, "-p", candidate, "-m", message).stdout.strip()


def validate_source_libraries(repo: Path, candidate: str) -> None:
    """Existing checkpoints need explicit correction rather than silent ref movement."""
    if source_library_updates(GitTree(repo, candidate)):
        raise ReconstructionError("obsolete Sky1 interfaces; prepare a new candidate")
