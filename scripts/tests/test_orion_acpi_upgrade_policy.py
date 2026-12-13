"""Exercise the firmware producer of the packaged Orion ACPI veto."""

import unittest

from tests.test_firmware_acpi_runtime import PREAMBLE, execute, repo_source


class OrionAcpiUpgradePolicyTests(unittest.TestCase):
    def test_platform_acpi_selector_is_declared_as_an_edk2_guid(self):
        inf = repo_source(
            "custom/overlay/edk2-platforms/Platform/Radxa/Drivers/"
            "AcpiPlatformDxe/AcpiPlatformDxe.inf"
        )
        dec = repo_source("src/edk2/MdeModulePkg/MdeModulePkg.dec")
        for metadata in (inf, dec):
            section = metadata.partition("[Guids]")[2].split("\n[", 1)[0]
            self.assertIn("gEdkiiPlatformHasAcpiGuid", section)
            protocols = metadata.partition("[Protocols]")[2].split("\n[", 1)[0]
            self.assertNotIn("gEdkiiPlatformHasAcpiGuid", protocols)

    def test_permanent_veto_requires_current_native_acpi_and_reports_no_veto_on_failure(self):
        source = repo_source(
            "custom/overlay/edk2-platforms/Platform/Radxa/Drivers/"
            "AcpiPlatformDxe/AcpiPlatformDxe.c"
        )
        start = source.index("STATIC EFI_GUID  mOrionAcpiUpgradePolicyGuid")
        end = source.index("\n}", source.index("PublishOrionAcpiUpgradePolicy (", start)) + 2
        execute(PREAMBLE + r'''
#include <stdlib.h>
#define DEBUG(x) do {} while (0)
#define CopyMem memcpy
#define EfiRuntimeServicesData 6
typedef int BOOLEAN;
typedef struct { UINT32 A; uint16_t B, C; UINT8 D[8]; } EFI_GUID;
static EFI_GUID gEdkiiPlatformHasAcpiGuid, gEfiAcpi20TableGuid;
static int has_protocol, has_rsdp, rsdp_error, allow_alloc, allow_install;
static int pool_calls, install_calls, free_calls;
static void *published;

static int locate(EFI_GUID *guid, void *registration, void **interface)
{
  assert(guid == &gEdkiiPlatformHasAcpiGuid && !registration && interface);
  return !has_protocol;
}

static int EfiGetSystemConfigurationTable(EFI_GUID *guid, void **table)
{
  assert(guid == &gEfiAcpi20TableGuid);
  *table = has_rsdp ? table : NULL;
  return rsdp_error;
}

static int allocate(int kind, size_t length, void **out)
{
  ++pool_calls;
  assert(kind == EfiRuntimeServicesData && length == 16);
  *out = allow_alloc ? malloc(length) : NULL;
  return !*out;
}

static int publish(EFI_GUID *guid, void *record)
{
  static const UINT8 data[16] = {1, 0, 0, 0, 16, 0, 0, 0, 1};
  static const UINT8 tail[8] = {0x9a, 0xb2, 0x64, 0xd0, 0x99, 0xec, 0x79, 0x28};
  ++install_calls;
  assert(guid->A == 0xafd4f104 && guid->B == 0xb31c && guid->C == 0x4204);
  assert(memcmp(guid->D, tail, sizeof(tail)) == 0);
  assert(memcmp(record, data, sizeof(data)) == 0);
  if (allow_install)
    published = record;
  return !allow_install;
}

static void release(void *memory)
{
  ++free_calls;
  free(memory);
}

static struct {
  int (*LocateProtocol)(EFI_GUID *, void *, void **);
  int (*AllocatePool)(int, size_t, void **);
  int (*InstallConfigurationTable)(EFI_GUID *, void *);
  void (*FreePool)(void *);
} services = {locate, allocate, publish, release}, *gBS = &services;
''' + source[start:end] + r'''
int main(void)
{
  for (int enabled = 0; enabled < 16; ++enabled) {
    fixes = enabled & 1;
    mOrionAcpiTablesInstalled = enabled & 2;
    has_protocol = enabled & 4;
    has_rsdp = enabled & 8;
    PublishOrionAcpiUpgradePolicy();
    assert(pool_calls == (enabled == 15));
    assert(install_calls == 0 && free_calls == 0 && !published);
  }
  rsdp_error = 1;
  PublishOrionAcpiUpgradePolicy();
  assert(pool_calls == 1 && install_calls == 0 && free_calls == 0 && !published);
  rsdp_error = 0;
  // A failed install must leave the GUID absent and free the unpublished record.
  allow_alloc = 1;
  PublishOrionAcpiUpgradePolicy();
  assert(pool_calls == 2 && install_calls == 1 && free_calls == 1 && !published);
  allow_install = 1;
  PublishOrionAcpiUpgradePolicy();
  assert(pool_calls == 3 && install_calls == 2 && free_calls == 1 && published);
  free(published);
  return 0;
}
''')


if __name__ == "__main__":
    unittest.main()
