#!/usr/bin/env python3
"""Exercise the corrected variable initializers with their actual packed layouts."""
import os
from pathlib import Path
import unittest

from reconstruction_common import show_file
from tests.test_firmware_update_safety import function, run_c
from tests.test_setup_migration import SOURCE

ROOT = Path(__file__).resolve().parents[2]
RADXA = "edk2-platforms/Platform/Radxa/Platforms/CIX/Sky1/"


def source(ref, path):
    if local := os.environ.get("SOURCE_TEST_ROOT"):
        return (Path(local) / path).read_text()
    return show_file(ROOT, ref, path).decode()


class SetupLayoutTests(unittest.TestCase):
    def test_only_identified_layouts_are_consumed(self):
        ref = os.environ.get("SOURCE_TEST_REF")
        if ref or os.environ.get("SOURCE_TEST_ROOT"):
            self.check_layout(ref)
            return
        cases = (("1.2.1", "202208", 8), ("1.2.4", "202608", 9),
                 ("1.3.2", "202608", 9), ("1.3.3", "202608", 9))
        for release, edk2, size in cases:
            with self.subTest(release=release, edk2=edk2):
                self.check_layout(f"source/unofficial/{release}/edk2-stable{edk2}", size)

    def check_layout(self, ref, expected_board_size=None):
        code = r"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <wchar.h>
#define STATIC static
#define IN
#define OUT
#define EFIAPI
#define TRUE 1
#define FALSE 0
#define VOID void
#define EFI_SUCCESS 0
#define EFI_NOT_FOUND 1
#define EFI_BUFFER_TOO_SMALL 2
#define EFI_DEVICE_ERROR 3
#define EFI_COMPROMISED_DATA 4
#define EFI_ERROR(x) ((x)!=0)
#define EFI_VARIABLE_NON_VOLATILE 1
#define EFI_VARIABLE_BOOTSERVICE_ACCESS 2
#define OFFSET_OF(t,m) offsetof(t,m)
#define ZeroMem(p,n) memset(p,0,n)
#define DEBUG(x) ((void)0)
#define DebugPrint(...) ((void)0)
#define FixedPcdGet8(x) 1
#define FixedPcdGetPtr(x) product
#define StrCmp wcscmp
typedef unsigned EFI_STATUS, EFI_GUID;
typedef void *EFI_HANDLE;
typedef void EFI_SYSTEM_TABLE;
typedef size_t UINTN;
typedef wchar_t CHAR16;
typedef uint8_t UINT8;
typedef uint16_t UINT16;
typedef uint32_t UINT32;
typedef uint64_t UINT64;
typedef uint8_t BOOLEAN;
"""
        code += source(ref, "src/edk2-platforms/Platform/CIX/Sky1/Include/PlatformSetupVar.h")
        code += source(ref, "src/edk2/NetworkPkg/Include/Guid/NetworkStackSetup.h")
        code += source(ref, "custom/overlay/" + RADXA + "Include/RadxaSetupVar.h")
        if expected_board_size is not None:
            code += f'\n_Static_assert(sizeof(RADXA_SETUP_DATA)=={expected_board_size}, "selected board schema");\n'
        code += r"""
_Static_assert(offsetof(RADXA_SETUP_DATA,UFSPowerMode)==0 &&
               offsetof(RADXA_SETUP_DATA,EnableAcpiScmi)==1 &&
               offsetof(RADXA_SETUP_DATA,PcieDeviceModel)==2 &&
               offsetof(RADXA_SETUP_DATA,UsbDeviceModel)==3 &&
               offsetof(RADXA_SETUP_DATA,UsbGenericXhciVisible)==4 &&
               sizeof(((RADXA_SETUP_DATA*)0)->UsbGenericXhciVisible)==4, "board field layout");
#ifdef RADXA_SETUP_THERMAL_POWER_MODEL_VENDOR_ACPI
_Static_assert(sizeof(RADXA_SETUP_DATA)==9 && offsetof(RADXA_SETUP_DATA,ThermalPowerModel)==8,
               "thermal board layout");
#else
_Static_assert(sizeof(RADXA_SETUP_DATA)==8, "pre-thermal board layout");
#endif
EFI_GUID gPlatformSetupVariableGuid, gEfiNetworkStackSetupGuid, gRadxaSetupVariableGuid;
static CHAR16 *product;
static UINTN stored_size, capacity;
static UINT32 stored_attrs;
static EFI_STATUS read_status, write_status;
static unsigned writes, migrations, protocols;
static unsigned rtc_failure;
#define IsRtcPowerfailure() rtc_failure
static UINT8 saved[sizeof(PLATFORM_SETUP_DATA)];

static void ConstructSetupVariable(PLATFORM_SETUP_DATA *setup) { setup->StateAfterG3=1; }
static EFI_STATUS ApplyCustomFirmwareSetupMigrations(PLATFORM_SETUP_DATA *setup) {
  ++migrations; return EFI_SUCCESS;
}
static EFI_STATUS get(const CHAR16 *name, EFI_GUID *guid, void *attr, UINTN *size, void *data) {
  assert(*size==capacity);
  if (attr) *(UINT32 *)attr=stored_attrs;
  if (read_status==EFI_SUCCESS && stored_size<=*size) memcpy(data,saved,stored_size);
  // Error results do not supply a usable value.
  if (read_status==EFI_NOT_FOUND) memset(data,0xee,*size);
  *size=stored_size;
  return read_status;
}
static EFI_STATUS set(const CHAR16 *name, EFI_GUID *guid, UINT32 attrs, UINTN size, void *data) {
  assert(size==capacity && attrs==3);
  ++writes;
  if (write_status==EFI_SUCCESS) memcpy(saved,data,size);
  return write_status;
}
static EFI_STATUS install(EFI_HANDLE *handle, EFI_GUID *guid, void *interface, void *end) {
  assert(guid==&gRadxaSetupVariableGuid); ++protocols; return EFI_SUCCESS;
}
static struct { EFI_STATUS (*GetVariable)(const CHAR16*,EFI_GUID*,void*,UINTN*,void*);
                EFI_STATUS (*SetVariable)(const CHAR16*,EFI_GUID*,UINT32,UINTN,void*); } rt={get,set}, *gRT=&rt;
static struct { EFI_STATUS (*InstallMultipleProtocolInterfaces)(EFI_HANDLE*,EFI_GUID*,void*,void*); } bs={install}, *gBS=&bs;
"""
        cix = source(ref, SOURCE)
        for initializer in ("PlatformSetupVariableInit", "NetworkStackVariableInit"):
            code += function(cix, initializer)
        radxa = source(ref, "custom/overlay/" + RADXA + "Drivers/RadxaSetupVariableInitDxe/RadxaSetupVariableInitDxe.c")
        for name in ("ApplyBoardDeviceModelDefaults", "RadxaSetupVariableInitDxeEntry"):
            code += function(radxa, name)
        code += r"""
static EFI_STATUS board(void) { return RadxaSetupVariableInitDxeEntry(NULL,NULL); }
static void reset(UINTN n, EFI_STATUS status) {
  stored_attrs=3; stored_size=n; read_status=status; write_status=EFI_SUCCESS; writes=migrations=protocols=0;
  for (UINTN i=0;i<sizeof(saved);i++) saved[i]=(UINT8)(i+1);
}
int main(void) {
  EFI_STATUS (*init[])(void)={PlatformSetupVariableInit,NetworkStackVariableInit,board};
  UINTN sizes[]={sizeof(PLATFORM_SETUP_DATA),sizeof(NETWORK_STACK),sizeof(RADXA_SETUP_DATA)};
  assert((sizes[0]==0xea || sizes[0]==0xee) && sizes[1]==5);
  for (unsigned k=0;k<3;k++) {
    product=L"Radxa Orion O6"; capacity=sizes[k];
    for (UINTN n=0;n<=capacity+1;n++) {
      reset(n,EFI_SUCCESS);
      if (n==capacity) {
        assert(init[k]()==EFI_SUCCESS);
        assert(writes==0 && migrations==(k==0) && protocols==(k==2));
#ifdef RADXA_SETUP_THERMAL_POWER_MODEL_VENDOR_ACPI
      } else if (k==2 && n==8) {
        assert(init[k]()==EFI_SUCCESS && writes==1 && protocols==1);
        for (UINTN i=0;i<n;i++) assert(saved[i]==i+1);
        assert(saved[n]==RADXA_SETUP_THERMAL_POWER_MODEL_VENDOR_ACPI);
        reset(n,EFI_SUCCESS);write_status=EFI_DEVICE_ERROR;
        assert(init[k]()==EFI_DEVICE_ERROR && writes==1 && protocols==0);
#endif
      } else {
        assert(init[k]()==EFI_COMPROMISED_DATA && !writes && !migrations && !protocols);
        rtc_failure=1;
        reset(n,EFI_SUCCESS);
        assert(init[k]()==EFI_COMPROMISED_DATA && !writes && !migrations && !protocols);
        rtc_failure=0;
      }
    }
    if (k==2) {
      reset(capacity,EFI_SUCCESS);
      stored_attrs=7;
      assert(init[k]()==EFI_COMPROMISED_DATA && !writes && !protocols);
#ifdef RADXA_SETUP_THERMAL_POWER_MODEL_VENDOR_ACPI
      reset(8,EFI_SUCCESS);
      stored_attrs=2;
      assert(init[k]()==EFI_COMPROMISED_DATA && !writes && !protocols);
#endif
    }
    rtc_failure=1;
    reset(capacity,EFI_SUCCESS);
    assert(init[k]()==EFI_SUCCESS && writes==(sizes[0]==0xea && k<2));
    if (writes && k==0) assert(saved[0]==0 && saved[offsetof(PLATFORM_SETUP_DATA,StateAfterG3)]==1);
    if (writes && k==1) for (UINTN i=0;i<capacity;i++) assert(saved[i]==1);
    for (EFI_STATUS status=EFI_BUFFER_TOO_SMALL;status<=EFI_DEVICE_ERROR;status++) {
      reset(capacity+100,status);
      assert(init[k]()==status && !writes && !migrations && !protocols);
    }
    rtc_failure=0;
    reset(capacity+100,EFI_NOT_FOUND);
    assert(init[k]()==EFI_SUCCESS && writes==1 && migrations==(k==0) && protocols==(k==2));
    if (k==0) assert(saved[offsetof(PLATFORM_SETUP_DATA,StateAfterG3)]==1 && saved[0]==0);
    if (k==1) for (UINTN i=0;i<capacity;i++) assert(saved[i]==1);
    if (k==2) {
      RADXA_SETUP_DATA expected = {
        .PcieDeviceModel=RADXA_SETUP_PCIE_DEVICE_MODEL_LINUX,
        .UsbDeviceModel=RADXA_SETUP_USB_DEVICE_MODEL_LINUX,
        .UsbGenericXhciVisible={1,0,1,0},
#ifdef RADXA_SETUP_THERMAL_POWER_MODEL_VENDOR_ACPI
        .ThermalPowerModel=RADXA_SETUP_THERMAL_POWER_MODEL_VENDOR_ACPI,
#endif
      };
      assert(memcmp(saved,&expected,sizeof(expected))==0);
      product=L"Radxa Orion O6N";
      reset(0,EFI_NOT_FOUND);
      expected.UsbGenericXhciVisible[2]=0;
      assert(board()==EFI_SUCCESS && memcmp(saved,&expected,sizeof(expected))==0);
      reset(capacity+1,EFI_NOT_FOUND);write_status=EFI_DEVICE_ERROR;
      assert(board()==EFI_DEVICE_ERROR && writes==1 && protocols==0);
    }
  }
  return 0;
}
"""
        run_c(self, code)


if __name__ == "__main__":
    unittest.main()
