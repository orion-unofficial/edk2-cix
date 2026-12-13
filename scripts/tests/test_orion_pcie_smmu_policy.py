#!/usr/bin/env python3
"""Check Orion's experimental IORT selection and saved-value reset policy."""
import unittest

from tests.test_firmware_acpi_runtime import PREAMBLE, execute, repo_source

EXPERIMENTAL = "custom/overlay-experimental-uefi-settings/"
CIX = EXPERIMENTAL + "edk2-platforms/Platform/CIX/Sky1/"
FRONT_PAGE = EXPERIMENTAL + "edk2/MdeModulePkg/Application/UiApp/FrontPage.c"
PRIMARY_REFS = (
    "source/unofficial/1.2.4/edk2-stable202208",
    "source/unofficial/1.2.4/edk2-stable202611",
    "source/unofficial/1.3.3/edk2-stable202208",
    "source/unofficial/1.3.3/edk2-stable202611",
)

SELECTOR_STUB = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
typedef unsigned UINT32;
typedef unsigned char UINT8;
typedef size_t UINTN;
typedef int EFI_STATUS;
typedef bool BOOLEAN;
#define VOID void
#define EFIAPI
#define STATIC static
#define IN
#define CONST const
#define FALSE false
#define TRUE true
#define EFI_SUCCESS 0
#define EFI_NOT_FOUND 1
#define EFI_OUT_OF_RESOURCES 2
#define EFI_NOT_READY 3
#define EFI_COMPROMISED_DATA 4
#define EFI_ABORTED 5
#define EFI_ERROR(s) ((s) != EFI_SUCCESS)
#define EFI_ACPI_6_2_IO_REMAPPING_TABLE_SIGNATURE 6
#define CIX_ACPI_SIMPLE_IO_REMAPPING_TABLE_SIGNATURE 7
#define ORION_PCIE_IORT_SIGNATURE 8
#define SIGNATURE_32(a,b,c,d) 7
#define FreePool free
#define FixedPcdGetBool(value) FIXES
#define OrionPcieSmmuEnabled() PCIE_ENABLED

typedef struct {
  UINT32 Signature;
  UINT32 Length;
  UINT8 Checksum;
  UINT8 Content;
} EFI_ACPI_DESCRIPTION_HEADER;
#ifdef ORION_IORT_HAS_GLOBAL_CONTROL
typedef struct Config {
  struct { BOOLEAN SmmuEnable; } Misc;
} Config;
static Config cfg = {{GLOBAL_ENABLED}};
typedef struct { Config *Data; } CIX_CONFIG_PARAMS_MANAGE_PROTOCOL;
static CIX_CONFIG_PARAMS_MANAGE_PROTOCOL config = {&cfg};
static unsigned char gCixConfigParamsManageProtocolGuid;
static EFI_STATUS locate(void *g, void *context, void **out) {
  assert(g && !context);
  *out = &config;
  return EFI_SUCCESS;
}
static struct { EFI_STATUS (*LocateProtocol)(void *,void *,void **); } bsvc = {locate}, *gBS = &bsvc;
#endif

typedef struct TableServer EFI_ACPI_TABLE_PROTOCOL;
typedef struct Platform {
  EFI_ACPI_TABLE_PROTOCOL *pAcpiTableProtocol;
  EFI_STATUS (*GetAcpiTableBySignature)(struct Platform *,UINT32,EFI_ACPI_DESCRIPTION_HEADER **,UINTN *);
} Platform;
typedef struct TableServer {
  EFI_STATUS (*UninstallAcpiTable)(struct TableServer *,UINTN);
  EFI_STATUS (*InstallAcpiTable)(struct TableServer *,EFI_ACPI_DESCRIPTION_HEADER *,UINTN,UINTN *);
} TableServer;
static EFI_ACPI_DESCRIPTION_HEADER tables[] = {
  {6, sizeof(EFI_ACPI_DESCRIPTION_HEADER), 0, 51},
  {7, sizeof(EFI_ACPI_DESCRIPTION_HEADER), 0, 52},
  {8, sizeof(EFI_ACPI_DESCRIPTION_HEADER), 0, 53},
  {99, sizeof(EFI_ACPI_DESCRIPTION_HEADER), 0, 54},
  {0, 0, 0, 0},
};

static EFI_STATUS get(Platform *p, UINT32 sig, EFI_ACPI_DESCRIPTION_HEADER **out, UINTN *key) {
  assert(p);
  for (size_t i = 0; i < sizeof(tables)/sizeof(*tables); ++i) {
    if (tables[i].Signature == sig) {
      *key = i;
      *out = malloc(sizeof(**out));
      assert(*out);
      **out = tables[i];
      return EFI_SUCCESS;
    }
  }
  return EFI_NOT_FOUND;
}

static UINT8 CalculateCheckSum8(const UINT8 *bytes, UINTN size) {
  UINT8 sum = 0;
  for (UINTN i = 0; i < size; ++i)
    sum -= bytes[i];
  return sum;
}

static EFI_STATUS install(TableServer *p, EFI_ACPI_DESCRIPTION_HEADER *new, UINTN size, UINTN *key) {
  assert(p && size == sizeof(*new) && tables[4].Signature == 0);
  assert(CalculateCheckSum8((UINT8 *)new, size) == 0);
  if (INSTALL_FAILURE)
    return EFI_ABORTED;
  *key = 4;
  tables[4] = *new;
  return EFI_SUCCESS;
}

static EFI_STATUS uninstall(TableServer *p, UINTN key) {
  assert(p && key < sizeof(tables)/sizeof(*tables) && tables[key].Signature);
  tables[key].Signature = 0;
  return EFI_SUCCESS;
}

static TableServer service = {uninstall, install};
static Platform platform = {&service, get}, *pPlatformAcpiConfigProtocol = &platform;
'''
SELECTOR_MAIN = r'''
int main(void) {
  assert(ConfigureIortForSmmu() == (INSTALL_FAILURE ? EFI_ABORTED : EFI_SUCCESS));
  unsigned valid = 0;
  for (size_t i = 0; i < sizeof(tables)/sizeof(*tables); ++i) {
    if (tables[i].Signature == 6) {
      assert(tables[i].Content == EXPECTED);
      ++valid;
    }
    if (!INSTALL_FAILURE)
      assert(tables[i].Signature != 7 && tables[i].Signature != 8);
  }
  assert(valid == 1 && tables[3].Signature == 99);
  if (!INSTALL_FAILURE)
    assert(ConfigureIortForSmmu() == EFI_SUCCESS);
}
'''

RESET_STUB = r'''
#include <setjmp.h>
#include <wchar.h>
#define TRUE 1
#define EFI_VARIABLE_NON_VOLATILE 1
#define EFI_VARIABLE_BOOTSERVICE_ACCESS 2
#define EfiResetCold 0
typedef int BOOLEAN;
typedef struct { UINT32 A; uint16_t B,C; UINT8 D[8]; } EFI_GUID;
static unsigned stored, new_value, committed, reset;
static int read_error;
static UINT32 attrs = 3;
static jmp_buf returned_from_reset;

static int get_variable(const wchar_t *name, EFI_GUID *guid, UINT32 *out_attrs, size_t *size, void *data) {
  assert(wcscmp(name, L"OrionPcieSmmuV1") == 0 && guid->A == 0x8a33d304);
  assert(*size == 1);
  *out_attrs = attrs;
  *(UINT8 *)data = (UINT8)stored;
  return read_error;
}

static void reset_system(int kind, int status, size_t size, void *data) {
  assert(kind == EfiResetCold && status == EFI_SUCCESS && !size && !data);
  ++reset;
  longjmp(returned_from_reset, 1);
}
static struct {
  int (*GetVariable)(const wchar_t*, EFI_GUID*, UINT32*, size_t*, void*);
  void (*ResetSystem)(int,int,size_t,void*);
} runtime = {get_variable, reset_system}, *gRT = &runtime;

static void CallFrontPage(void) {
  if (committed)
    stored = new_value;
}
static void FreeFrontPage(void) {}
static void CpuDeadLoop(void) { assert(0); }
'''
RESET_MAIN = r'''
}

static unsigned run(unsigned enable, unsigned previous, unsigned next, unsigned save) {
  fixes=enable; stored=previous; new_value=next; committed=save; reset=0; read_error=0; attrs=3;
  if (!setjmp(returned_from_reset))
    UiTest();
  return reset;
}

int main(void) {
  assert(run(1, 1, 0, 1) == 1);
  assert(run(1, 0, 1, 1) == 1);
  assert(run(1, 1, 0, 0) == 0);
  assert(run(1, 0, 0, 1) == 0);
  assert(run(0, 1, 0, 1) == 0);
  stored=0; attrs=7;
  assert(OrionPcieSmmuEnabled());
  attrs=3; read_error=1;
  assert(OrionPcieSmmuEnabled());
  attrs=3; read_error=0; stored=2;
  assert(OrionPcieSmmuEnabled());
}
'''


class OrionPcieSmmuTests(unittest.TestCase):
    def test_iort_sources_keep_native_validation_output_paths(self):
        tables = CIX + "Drivers/AcpiSocTables/"
        for ref in PRIMARY_REFS:
            with self.subTest(ref=ref):
                metadata = repo_source(tables + "AcpiSocTables.inf", ref=ref)
                sources = metadata.partition("[Sources]")[2].split("\n[", 1)[0]
                entries = [line.strip() for line in sources.splitlines()]
                iort = [entry for entry in entries if "Iort" in entry]
                self.assertIn("Iort.aslc", iort)
                self.assertIn("Iort-NoPcieSmmu.aslc", iort)
                self.assertTrue(all("/" not in entry for entry in iort))
                self.assertIn("ORION_IORT_TABLE_SIGNATURE", repo_source(tables + "Iort.aslc", ref=ref))

    def test_selection_preserves_one_effective_iort(self):
        cases = (
            (1, 1, 1, 0, 51), (1, 1, 0, 0, 53), (0, 1, 0, 0, 51),
            (1, 1, 0, 1, 51),
        )
        global_off = ((1, 0, 1, 0, 52), (1, 0, 0, 0, 52))
        for ref in PRIMARY_REFS:
            source = repo_source(CIX + "Drivers/AcpiSocDxe/AcpiSocDxe.c", ref=ref)
            start = source.index("STATIC\nEFI_STATUS\nRemoveIortVariant (")
            end = source.index("\n}", source.index("\nConfigureIortForSmmu (", start)) + 2
            has_global = "#define ORION_IORT_HAS_GLOBAL_CONTROL" in source
            for fixes, global_enabled, pcie_enabled, failure, expected in cases + (global_off if has_global else ()):
                with self.subTest(ref=ref, fixes=fixes, global_enabled=global_enabled,
                                  pcie_enabled=pcie_enabled, failure=failure):
                    flags = {
                        "FIXES": fixes, "GLOBAL_ENABLED": global_enabled, "PCIE_ENABLED": pcie_enabled,
                        "INSTALL_FAILURE": failure, "EXPECTED": expected,
                    }
                    if has_global:
                        flags["ORION_IORT_HAS_GLOBAL_CONTROL"] = 1
                    definitions = "".join(f"#define {key} {value}\n" for key, value in flags.items())
                    execute(definitions + SELECTOR_STUB + source[start:end] + SELECTOR_MAIN)

    def test_only_a_changed_saved_setting_requests_cold_reset(self):
        for ref in PRIMARY_REFS:
            with self.subTest(ref=ref):
                source = repo_source(FRONT_PAGE, ref=ref)
                start = source.index("\nUiEntry (")
                start = source.index("  if (FixedPcdGetBool (PcdCustomFirmwareFixesEnable)) {", start)
                end = source.index("\n  }", source.index("CpuDeadLoop ();", start)) + 4
                reader = repo_source(CIX + "Include/OrionPcieSmmuSetup.h", ref=ref).replace(
                    "#include <Library/UefiRuntimeServicesTableLib.h>", ""
                )
                execute(PREAMBLE + RESET_STUB + reader + "void UiTest(void) { BOOLEAN PcieSmmuEnabled = TRUE;\n" +
                        source[start:end] + RESET_MAIN)
