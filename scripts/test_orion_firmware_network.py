#!/usr/bin/env python3
"""Compare two logical Orion source workspaces using pinned EDK2 metadata parsers."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


NETWORK_BOOT = ("UefiPxeBcDxe.inf", "HttpBootDxe.inf")
NETWORK_SHELL = "UefiShellNetwork1CommandsLib.inf"
UNDI = "RtkUndiDxe.inf"
EMULATOR = "X86EmulatorDxe.inf"
SHELL = "Shell.inf"
EMULATOR_DEPEX_PROVIDERS = {"CpuDxe.inf", "ArmPciCpuIo2Dxe.inf", "SerialDxe.inf"}
LOCAL_BOOT_AND_UPDATE = {
    SHELL, "PciBusDxe.inf", "NvmExpressDxe.inf", "UsbMassStorageDxe.inf", "Fat.inf",
    "FirmwareConfigUpdateDxe.inf", "SystemFirmwareReportDxe.inf",
}
NET_PCD = "gEfiNetworkPkgTokenSpaceGuid"
SETUP_PCD = "PcdOrionX86OpRomSetupEnable"


def parse(workspace, board, defines):
    from Common import EdkLogger, GlobalData
    from Common.DataType import TAB_ARCH_AARCH64
    from Common.Misc import PathClass
    from Common.MultipleWorkspace import MultipleWorkspace
    from CommonDataClass.DataClass import (
        MODEL_EFI_LIBRARY_CLASS,
        MODEL_META_DATA_COMPONENT,
        MODEL_PCD_DYNAMIC_DEFAULT,
        MODEL_PCD_FIXED_AT_BUILD,
    )
    from GenFds.FdfParser import FdfParser
    from GenFds.GenFdsGlobalVariable import GenFdsGlobalVariable
    from Workspace.WorkspaceDatabase import WorkspaceDatabase

    EdkLogger.Initialize()
    os.environ["WORKSPACE"] = workspace
    GlobalData.gWorkspace = workspace
    MultipleWorkspace.setWs(workspace)
    GlobalData.gGlobalDefines.update(
        WORKSPACE=workspace, ARCH="AARCH64", TARGET="RELEASE", TOOL_CHAIN_TAG="GCC",
        FAMILY="GCC",
    )
    GlobalData.gCommandLineDefines.update(
        BOARD_NAME=board, SMP_ENABLE="1", ACPI_BOOT_ENABLE="1", FASTBOOT_LOAD="",
        VARIABLE_TYPE="SPI", STANDARD_MM="TRUE", **defines,
    )
    platform = f"Platform/Radxa/Orion/{board}/{board}"
    arch = TAB_ARCH_AARCH64
    dsc = WorkspaceDatabase().BuildObject[PathClass(platform + ".dsc", workspace), arch,
                                          "RELEASE", "GCC"]
    metadata = dsc._RawData
    modules = metadata[MODEL_META_DATA_COMPONENT, arch]
    shell, = (module for module in modules if module[0].endswith("/" + SHELL))
    shell_libraries = metadata[MODEL_EFI_LIBRARY_CLASS, arch, None, shell[6]]
    pcds = {name: value.split("|")[0]
            for kind in (MODEL_PCD_DYNAMIC_DEFAULT, MODEL_PCD_FIXED_AT_BUILD)
            for package, name, value, *_ in metadata[kind, arch]
            if package == NET_PCD or name == SETUP_PCD}

    GenFdsGlobalVariable.ActivePlatform = dsc
    GenFdsGlobalVariable.WorkSpaceDir = workspace
    fdf = FdfParser(str(Path(workspace, platform + ".fdf")))
    fdf.Preprocess()
    return {
        "dsc": [module[0] for module in modules],
        "fdf": [line.strip() for line in fdf.Profile.FileLinesList
                if line.strip() and not line.strip().startswith("#")],
        "pcds": pcds,
        "shell_libraries": [entry[1] for entry in shell_libraries],
    }


def read_case(tools, workspace, board, defines, failure=None):
    env = {**os.environ, "PYTHONPATH": str(tools), "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, __file__, "--parse", str(workspace), board,
                             json.dumps(defines)], text=True, capture_output=True, env=env)
    if failure is not None:
        assert result.returncode != 0 and failure in result.stdout + result.stderr, result
        return None
    assert result.returncode == 0 and not result.stderr, result
    return json.loads(result.stdout)


def module_name(line):
    return line.rsplit("/", 1)[-1]


def is_network(line):
    return "NetworkPkg/" in line or module_name(line) == UNDI


def flags(network, rtl, emulator, fixes, experimental):
    return dict(ORION_FIRMWARE_NETWORK=network, ORION_RTL8126_UNDI=rtl,
                ORION_X86_OPROM_EMULATOR=emulator, ENABLE_FIRMWARE_FIXES=fixes,
                ENABLE_EXPERIMENTAL_UEFI_SETTINGS=experimental)


def verify_profile(actual, baseline, network, rtl, emulator, setup):
    expected_fdf = [line for line in baseline["fdf"] if module_name(line) != EMULATOR]
    actual_fdf = [line for line in actual["fdf"] if module_name(line) != EMULATOR]
    expected_dsc = baseline["dsc"]
    expected_net_pcds = {k: v for k, v in baseline["pcds"].items() if k != SETUP_PCD}
    expected_shell = baseline["shell_libraries"]
    if network in ("OFF", "NO_BOOT"):
        expected_fdf = [line for line in expected_fdf if module_name(line) not in NETWORK_BOOT]
        expected_dsc = [line for line in expected_dsc if module_name(line) not in NETWORK_BOOT]
        for pcd in ("PcdIPv4PXESupport", "PcdIPv6PXESupport",
                    "PcdIPv4HttpSupport", "PcdIPv6HttpSupport"):
            expected_net_pcds[pcd] = "0"
    if network == "OFF":
        expected_fdf = [line for line in expected_fdf if not is_network(line)]
        expected_dsc = [line for line in expected_dsc if not is_network(line)]
        expected_net_pcds.pop("PcdAllowHttpConnections")
        expected_shell = [line for line in expected_shell if module_name(line) != NETWORK_SHELL]
    if rtl == "FALSE":
        expected_fdf = [line for line in expected_fdf if module_name(line) != UNDI]
    assert actual_fdf == expected_fdf, "unexpected FDF change"
    assert actual["dsc"] == expected_dsc, "unexpected DSC component change"
    assert actual["shell_libraries"] == expected_shell, "unexpected Shell library change"
    assert sum(module_name(line) == EMULATOR for line in actual["fdf"]) == (emulator == "TRUE")
    assert actual["pcds"].get(SETUP_PCD, "0") == ("1" if setup else "0")
    assert {k: v for k, v in actual["pcds"].items() if k != SETUP_PCD} == expected_net_pcds


def verify(tools, baseline, candidate, layer):
    num_cases = 0
    for board in ("O6", "O6N"):
        default_x86 = "TRUE" if board == "O6" else "FALSE"
        experiment = "TRUE" if layer == "experimental" else "FALSE"
        for fixes in ("TRUE", "FALSE"):
            unselected = dict(ENABLE_FIRMWARE_FIXES=fixes,
                              ENABLE_EXPERIMENTAL_UEFI_SETTINGS=experiment)
            if layer == "upstream":
                unselected = {}
            ordinary = read_case(tools, baseline, board, unselected)
            assert read_case(tools, candidate, board, unselected) == ordinary
            num_cases += 1
            boot_modules = set(map(module_name, ordinary["fdf"]))
            assert LOCAL_BOOT_AND_UPDATE.issubset(boot_modules)
            assert EMULATOR_DEPEX_PROVIDERS.issubset(boot_modules)
            if layer == "upstream":
                break
            assert set((*NETWORK_BOOT, UNDI)).issubset(boot_modules)
            assert any(module_name(line) == NETWORK_SHELL for line in ordinary["shell_libraries"])
            profiles = (("AUTO", "AUTO", default_x86), ("ON", "TRUE", default_x86),
                        ("ON", "FALSE", default_x86), ("NO_BOOT", "AUTO", default_x86),
                        ("OFF", "AUTO", default_x86), ("OFF", "FALSE", default_x86),
                        ("AUTO", "AUTO", "FALSE" if default_x86 == "TRUE" else "TRUE"))
            for network, rtl, emulator in profiles:
                actual = read_case(tools, candidate, board, flags(network, rtl, emulator,
                                                                 fixes, experiment))
                setup = experiment == fixes == emulator == "TRUE"
                verify_profile(actual, ordinary, network, rtl, emulator, setup)
                num_cases += 1
            read_case(tools, candidate, board, flags("OFF", "TRUE", default_x86, fixes, experiment),
                      failure="RTL8126 UNDI requires firmware networking")
            num_cases += 1
    return num_cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-tools", required=True, type=Path, help="EDK2 BaseTools/Source/Python")
    parser.add_argument("--baseline", required=True, type=Path, help="Original package-search projection")
    parser.add_argument("--candidate", required=True, type=Path, help="Updated package-search projection")
    parser.add_argument("--layer", choices=("upstream", "custom", "experimental"), required=True)
    args = parser.parse_args()
    count = verify(args.base_tools, args.baseline, args.candidate, args.layer)
    print(f"{count} {args.layer} Orion DSC/FDF cases passed")


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--parse":
        print(json.dumps(parse(sys.argv[2], sys.argv[3], json.loads(sys.argv[4]))))
    else:
        main()
