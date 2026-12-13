#!/usr/bin/env python3
"""Exercise the offline WoL model and both generations of unchanged EFI shutdown."""

from dataclasses import replace
import hashlib
from pathlib import Path
import re
import struct
import subprocess
import unittest

from diagnostics.orion_efi_wol import ShutdownEvidence, blockers
from reconstruction_common import ref_manifest_records
from integration.source_porting import git_blob_bytes_batch
from tests.test_firmware_acpi_runtime import execute


ROOT = Path(__file__).resolve().parents[2]
RADXA = "custom/overlay/edk2-platforms/Platform/Radxa/Orion/"
CIX = "custom/overlay/edk2-platforms/Platform/CIX/Sky1/"
RESET = "src/edk2-platforms/Platform/Radxa/Library/ArmPsciResetSystemLib/"
GPIO = "src/edk2-non-osi/Silicon/CIX/Sky1/Library/GpioLib/GpioRuntimeLib.lib"


class EligibilityTests(unittest.TestCase):
    # Synthetic observations only. No running platform currently supplies them.
    sample = ShutdownEvidence(
        firmware="1.2.4", board="O6", pcb="1.20", enrolled=True, setup_enabled=True,
        reset_type="EfiResetShutdown", handoff_verified=True, linux_magic_only_armed=True,
        jack_mapping_verified=True, lan_power_enabled=True,
        bdf="0000:01:00.0", pci_id="10ec:8126", pci_command=2, pmcsr=0x103,
        gpio0={0: 0, 4: 0x80000, 8: 0x220, 12: 0x220, 16: 0x80000, 20: 0, 32: 0,
               36: 0x80000, 40: 0, 44: 0},
        iomux={0x14: 0x24, 0x24: 0x44, 0xbc: 0x44},
        pdc_route_verified=True, preserves_other_wakes=True, s5_retention_verified=True)

    def test_every_observation_is_required(self):
        self.assertTrue(blockers(ShutdownEvidence()))
        for line in ("1.2.4", "1.3.3"):
            evidence = replace(self.sample, firmware=line)
            self.assertFalse(blockers(evidence))
            for key, default in vars(ShutdownEvidence()).items():
                with self.subTest(line=line, key=key):
                    self.assertTrue(blockers(replace(evidence, **{key: default})))

    def test_wrong_target_stale_or_partial_arm(self):
        for key, bad in {
            "board": ["O6N"], "firmware": ["1.3.2"], "pcb": ["1.0", "Rev C"],
            "bdf": ["0000:31:00.0"], "pci_id": ["10ec:8125"],
            "reset_type": ["EfiResetCold", "EfiResetPlatformSpecific", "PSCI_SYSTEM_OFF"],
            "pci_command": [4, 0xffff, False], "pmcsr": [3, 0x100, 0x8103, 0xffff, 0x10103],
            "handoff_verified": ["true"], "setup_enabled": [1],
        }.items():
            for value in bad:
                with self.subTest(key=key, value=value):
                    self.assertTrue(blockers(replace(self.sample, **{key: value})))

    def test_idle_pin_and_clear_pme_do_not_establish_gpio_status(self):
        for firmware in ("1.2.4", "1.3.3"):
            sample = replace(self.sample, firmware=firmware)
            bank = sample.gpio0.copy()
            del bank[0x20]
            for status in (None, False, -1, 1 << 32, 0xffffffff, 1 << 19, (1 << 19) | 1):
                with self.subTest(firmware=firmware, status=status):
                    observed = bank if status is None else bank | {0x20: status}
                    self.assertEqual(blockers(replace(sample, gpio0=observed)),
                                     ("no pending GPI4.19 wake",))
            # Other sources retain their own policy and pending state.
            observed = bank | {0x20: 1}
            self.assertFalse(blockers(replace(sample, gpio0=observed)))
            self.assertEqual(observed[0x20], 1)

    def test_pad_and_wake_state(self):
        for key, masks in (
            ("gpio0", {0: 0x80220, 4: 0x80220, 8: 0x80220, 12: 0x220, 16: 0x80000,
                       20: 0x80000, 36: 0x80000, 40: 0x80000, 44: 0x80000}),
            ("iomux", {0x14: 0x180, 0x24: 0x180, 0xbc: 0x180}),
        ):
            for offset, mask in masks.items():
                bank = getattr(self.sample, key)
                flips = [bank[offset] ^ (1 << n) for n in range(32) if mask & (1 << n)]
                for value in [None, 0xffffffff, *flips]:
                    with self.subTest(key=key, offset=offset, value=value):
                        self.assertTrue(blockers(replace(self.sample, **{key: bank | {offset: value}})))


# Record every output, including the second NIC. Abort on any unexpected write.
SHUTDOWN_STUB = r'''
#include <assert.h>
#include <stddef.h>
#include <wchar.h>
// Legacy platform-specific reset intentionally falls through to warm reset.
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic ignored "-Wimplicit-fallthrough"
#endif
#define EFIAPI
#define IN __attribute__((unused))
#define OPTIONAL
#define VOID void
#define DEBUG(x)
#define ASSERT(x) assert(x)
#define FALSE 0
#define EFI_UNSUPPORTED 3
#define FixedPcdGet8(x) x
#define FixedPcdGetPtr(x) (board == 1 ? L"Radxa Orion O6" : L"Radxa Orion O6N")
#define StrCmp wcscmp
typedef unsigned char UINT8;
typedef unsigned EFI_STATUS, EFI_RESET_TYPE, UINTN;
typedef wchar_t CHAR16;
typedef struct { unsigned Arg0; } ARM_SMC_ARGS;
typedef struct { unsigned Reserved; } EC_PARAMS_FORCE_EC_RESET;
enum { TypeRadxaOrionO6 = 1, TypeRadxaOrionO6N };
enum { EfiResetCold, EfiResetWarm, EfiResetShutdown, EfiResetPlatformSpecific };
enum { ARM_SMC_ID_PSCI_SYSTEM_OFF, ARM_SMC_ID_PSCI_SYSTEM_RESET };
enum { OUTPUT, INOUT_LOW = 0, INOUT_HIGH, INTERRUPT_DISABLE, INTERRUPT_TYPE_DEFAULT };
static unsigned board, index_gpio, off;
#define PcdBoardId board
#define ForceEcReset(p) do { (void)(p); assert(0); } while (0)
#define CpuDeadLoop() assert(off == 1)
#define ArmCallSmc(args) IssuePsciReset((args)->Arg0)
static void GpioConfig(unsigned pin, unsigned dir, unsigned val, unsigned irq, unsigned type) {
  const unsigned o6[]  = {2, 4, 5, 3, 6, 10, 12, 13, 17, 21, 22, 40, 41, 42, 81};
  const unsigned o6n[] = {2, 4, 5, 3, 6, 1, 7, 13, 14, 23, 40, 41, 42, 73, 81};
  assert(!off && index_gpio < 15 && pin == (board == 1 ? o6 : o6n)[index_gpio++]);
  assert(dir == OUTPUT && val == (board == 2 && pin == 7));
  assert(irq == INTERRUPT_DISABLE && type == INTERRUPT_TYPE_DEFAULT);
}
static void IssuePsciReset(unsigned command) {
  assert(command == ARM_SMC_ID_PSCI_SYSTEM_OFF && index_gpio == 15);
  ++off;
}
'''


class FirmwareSourceTests(unittest.TestCase):
    def test_existing_shutdown_and_routing(self):
        records = [row for row in ref_manifest_records(ROOT, "refs-unofficial.json")
                   if re.fullmatch(r"source/unofficial/(1\.2\.4|1\.3\.3)/edk2-stable[\d.]+", row["ref"])]
        self.assertEqual({row["ref"].split("/")[2] for row in records}, {"1.2.4", "1.3.3"})
        requests = []
        for row in records:
            legacy = row["ref"].split("stable")[1] < "202408"
            paths = [
                RADXA + "O6/O6.dsc", RADXA + "O6N/O6N.dsc", CIX + "Sky1Common.fdf.inc",
                RESET + ("ArmPsciResetSystemLib.c" if legacy else "ResetSystemLib.c"),
                ("src/edk2/EmbeddedPkg/ResetRuntimeDxe/reset.c" if legacy else
                 "src/edk2/MdeModulePkg/Universal/ResetSystemRuntimeDxe/ResetSystem.c"),
                RADXA + "O6/Drivers/LinuxAcpiConfig.h", RADXA + "O6/Drivers/AcpiPlatfomTables/GpioInt.asl",
                RADXA + "O6/Library/PlatformEnvHookLib/PlatformEnvHookLib.c",
                "src/edk2-platforms/Silicon/CIX/Sky1/Library/PciSegmentLib/PciSegmentLib.c", GPIO,
            ]
            requests.extend(f"{row['object_id']}:{path}\n" for path in paths)
        ids = subprocess.run(["git", "-C", str(ROOT), "cat-file", "--batch-check=%(objectname)",
                              "--follow-symlinks"], text=True, input="".join(requests),
                             capture_output=True, check=True).stdout.splitlines()
        self.assertEqual(len(ids), len(requests))
        blobs = git_blob_bytes_batch(ROOT, ids)
        cases = set()
        for i, row in enumerate(records):
            with self.subTest(ref=row["ref"]):
                data = [blobs[oid] for oid in ids[i * len(paths):(i + 1) * len(paths)]]
                o6, o6n, fdf, lib, runtime, acpi, aei, env, pci = [
                    blob.decode().replace("\r\n", "\n") for blob in data[:-1]]
                legacy = "EmbeddedPkg/ResetRuntimeDxe/ResetRuntimeDxe.inf" in fdf
                if legacy:
                    self.assertIn("LibResetSystem (ResetType, ResetStatus, DataSize, ResetData)", runtime)
                    start = lib.index("EFI_STATUS\nEFIAPI\nLibResetSystem (")
                    call = "(void)LibResetSystem(EfiResetShutdown, 0, 0, NULL);"
                else:
                    self.assertIn("MdeModulePkg/Universal/ResetSystemRuntimeDxe/ResetSystemRuntimeDxe.inf", fdf)
                    self.assertRegex(runtime, r"case EfiResetShutdown:\s+ResetShutdown \(\);")
                    start = lib.index("VOID\nEFIAPI\nResetShutdown (")
                    call = "ResetShutdown();"
                shutdown = lib[start:lib.index("\n}", start) + 2]
                self.assertNotIn("ResetData", shutdown.split("{", 1)[1])
                for board, dsc in enumerate((o6, o6n), 1):
                    self.assertIn("Platform/Radxa/Library/ArmPsciResetSystemLib/" +
                                  ("ArmPsciResetSystemLib.inf" if legacy else "ResetSystemLib.inf"), dsc)
                    if "PcdBoardId" in shutdown:
                        self.assertIn(f"PcdBoardId|{board}", dsc)
                    else:
                        self.assertIn('PcdSystemProductName|L"Radxa Orion O6' + ('N"' if board == 2 else '"'), dsc)
                    pins = re.findall(r"\.(PcdPcieRootPort\dPeResetPin)\|(\d+)", dsc)
                    self.assertEqual(len(pins), 5)
                    defines = "".join(f"#define {name} {pin}\n" for name, pin in pins)
                    cases.add(defines + shutdown + f"\nint main(void) {{ board={board}; {call} assert(off==1); }}")
                self.assertRegex(pci, r"PciSegmentRegisterForRuntimeAccess\s*\([^)]*\)\s*\{[^}]*return RETURN_UNSUPPORTED;")
                self.assertRegex(acpi, r"PCIE_X1_0_PERST_GPIO\s+5\b")
                self.assertRegex(acpi, r'PCIE_X1_0_PEWAKE_GPIO_CTR\s+"\\\\_SB\.GPI4"')
                self.assertRegex(acpi, r"PCIE_X1_0_PEWAKE_GPIO\s+19\b")
                self.assertEqual(re.findall(r'GpioInt\s*\(.*?\)\s*\{\s*(\d+)', aei), ["6", "10"])
                self.assertRegex(env, r"\{\s*6,\s*OUTPUT,\s*INOUT_LOW,.*LOM_RST_L")
                self.assertRegex(env, r"\{\s*10,\s*OUTPUT,\s*INOUT_HIGH,.*LOM_PWREN")
                self.assertRegex(env, r"\{\s*30,\s*INPUT,.*INTERRUPT_ENABLE_DEFAULT.*GBE1_PEWAKE_L")
                # Locate the reviewed 20-byte pin records in each actual vendor archive.
                archive = data[-1]
                self.assertIn(hashlib.sha256(archive).hexdigest(), {
                    "6821cf0f8e58b98dd7eb74fccb0ea718695e71ccab5ac928d58e1af2e5787a78",
                    "60f6e4663da034e2ed832bfb330285f6bc383e1f52875343c4434ee583f79f6d"})
                for pin, bit, mux in ((6, 5, 0x14), (10, 9, 0x24), (30, 19, 0xbc)):
                    self.assertEqual(archive.count(struct.pack("<5I", pin, 0, 1 << bit, mux, 0)), 1)
        for code in sorted(cases):
            execute(SHUTDOWN_STUB + code)


if __name__ == "__main__":
    unittest.main()
