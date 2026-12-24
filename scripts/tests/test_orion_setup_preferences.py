#!/usr/bin/env python3
"""Exercise first-save routing of Orion experimental preferences with mock EFI services."""
import re
import unittest

from tests.test_firmware_acpi_runtime import preprocess, repo_source
from tests.test_firmware_update_safety import PRELUDE, function, run_c
from tests.test_orion_x64_oprom import EXPERIMENTAL, HII

SKY = EXPERIMENTAL.split('Radxa/')[0] + 'CIX/Sky1/'
INC = EXPERIMENTAL.split('Drivers/')[0] + 'Include/'
ROUTER = 'src/edk2/MdeModulePkg/Universal/HiiDatabaseDxe/ConfigRouting.c'

MOCK = r'''
#include <stdio.h>
#include <wchar.h>
#define ORION_SETUP_PREFERENCES
#define CONST const
#define OPTIONAL
#define ASSERT assert
#define EFI_VARIABLE_NON_VOLATILE 1
#define EFI_VARIABLE_BOOTSERVICE_ACCESS 2
#define ORION_SETUP_ATTRIBUTES 3
#undef EFI_NOT_FOUND
#define EFI_NOT_FOUND 0x800000000000000eULL
#define EFI_ALREADY_STARTED 0x8000000000000014ULL
#define EFI_MEDIA_CHANGED 0x800000000000000dULL
#define EFI_COMPROMISED_DATA 0x8000000000000021ULL
#define EFI_BUFFER_TOO_SMALL 0x8000000000000005ULL
#define StrStr wcsstr
#define StrLen wcslen
#define StrSize(s) ((wcslen(s)+1)*sizeof(wchar_t))
#define ZeroMem(p,n) memset(p,0,n)
#define AsciiStrSize(s) (strlen(s)+1)
#define AsciiStrToUnicodeStrS(s,d,n) mbstowcs(d,s,n)
#define UnicodeSPrint(dst,n,fmt,c,size) swprintf(dst,(n)/sizeof(wchar_t),L"%ls&OFFSET=0000&WIDTH=%04x",c,size)
#define FixedPcdGetBool(token) token
static int PcdOrionX86OpRomSetupEnable;
#define PLATFORM_SETUP_VAR L"PlatformSetupVar"
#define COMPLIANCE_VAR L"ComplianceVar"
#define ExtractOrionSetup(a,b,c) EFI_UNSUPPORTED
typedef wchar_t CHAR16, *EFI_STRING;
typedef struct { UINT32 a; UINT16 b,c; UINT8 d[8]; } EFI_GUID;
typedef int EFI_HII_CONFIG_ACCESS_PROTOCOL;
typedef struct { EFI_GUID Guid; UINT32 Attributes; CHAR8 *Name; } EFI_IFR_VARSTORE_EFI;
static EFI_GUID gEfiHiiConfigRoutingProtocolGuid, gOrionDdrSetupProtocolGuid, gPlatformConfigFormSetGuid,
  gPlatformSetupVariableGuid;
static int PcdCustomFirmwareFixesEnable=1, signals, writes, reads, stores, lose, malformed, reserved;
static EFI_STATUS read_failure, write_failure, ddr_failure;
static UINT32 attributes=3;
static UINTN stored_size;
static UINT8 saved[4], edit;
static EFI_STRING active;
static UINT32 expected_guid;
typedef struct { UINT8 pad[0xe1], rtc, tail[8]; } PLATFORM_SETUP_DATA;
static PLATFORM_SETUP_DATA platform;
typedef int ORION_DDR_SNAPSHOT, ORION_DDR_WRITE_STATE;
static EFI_STATUS load(PLATFORM_SETUP_DATA *p,UINTN n,int *snap) {
  assert(n==sizeof(*p)); *snap=77; return 0;
}
static EFI_STATUS store(PLATFORM_SETUP_DATA *p,UINTN n,int *snap,int *state) {
  assert(n==sizeof(*p) && *snap==77); ++stores; *state=0; return ddr_failure;
}
static struct ddr { __typeof__(&load) Load; __typeof__(&store) Store; } ddr={load,store};
typedef struct ddr ORION_DDR_SETUP_PROTOCOL;
#define EfiEventGroupSignal(g) (++signals)
static int HiiIsConfigHdrMatch(EFI_STRING req,EFI_GUID *guid,EFI_STRING name) {
  return !wcsncmp(req,name,wcslen(name)) && (!req[wcslen(name)] || req[wcslen(name)]=='&');
}
static EFI_STATUS get(CHAR16 *name,EFI_GUID *id,UINT32 *attrs,UINTN *n,void *p) {
  if (id==&gPlatformSetupVariableGuid) {
    assert(*n==sizeof(platform)); *attrs=3; memcpy(p,&platform,*n); return 0;
  }
  if (id->a!=expected_guid) return EFI_NOT_FOUND;
  ++reads; assert(!wcscmp(active,name) && id->a==expected_guid);
  if (read_failure) return read_failure;
  if (!stored_size) return EFI_NOT_FOUND;
  if (*n<stored_size) { *n=stored_size; return EFI_BUFFER_TOO_SMALL; }
  *n=stored_size; *attrs=attributes; memcpy(p,saved,*n); return 0;
}
static EFI_STATUS set(CHAR16 *name,EFI_GUID *id,UINT32 attrs,UINTN n,void *p) {
  assert(attrs==3);
  if (id==&gPlatformSetupVariableGuid) {
    assert(n==sizeof(platform)); memcpy(&platform,p,n); return 0;
  }
  assert(!wcscmp(active,name) && id->a==expected_guid && n<=sizeof(saved));
  if (write_failure) return write_failure;
  if (!lose) { stored_size=n; memcpy(saved,p,n); ++writes; }
  return 0;
}
static struct { __typeof__(&get) GetVariable; __typeof__(&set) SetVariable; } rt={get,set};
#define gRT (&rt)
static EFI_STATUS encode(void *r,CHAR16 *req,UINT8 *p,UINTN n,CHAR16 **out,CHAR16 **progress) {
  assert(wcsstr(req,L"&OFFSET=")); edit=*p; *progress=req+wcslen(req); return 0;
}
static EFI_STATUS decode(const void *r,CHAR16 *req,UINT8 *p,UINTN *n,CHAR16 **progress) {
  *progress=req+wcslen(req);
  if (*n==sizeof(platform)) { ((PLATFORM_SETUP_DATA *)p)->rtc=edit; return 0; }
  if (malformed==1) return EFI_INVALID_PARAMETER;
  if (!malformed) *p=edit;
  if (reserved) { assert(*n==4); p[3]^=1; }
  *n=0; return 0;
}
#define HiiConfigToBlock decode
typedef struct { __typeof__(&encode) BlockToConfig; __typeof__(&decode) ConfigToBlock; } EFI_HII_CONFIG_ROUTING_PROTOCOL;
static EFI_HII_CONFIG_ROUTING_PROTOCOL routing={encode,decode};
static EFI_STATUS locate(void *id,void *key,void **out) {
  *out=id==&gOrionDdrSetupProtocolGuid?(void *)&ddr:(void *)&routing; return 0;
}
static struct { __typeof__(&locate) LocateProtocol; } bs={locate};
#define gBS (&bs)
'''

TEST = r'''
#define read_store(q) PlatformConfigExtractConfig(NULL,q,&progress,&results)
#define save_store(q) PlatformConfigRouteConfig(NULL,q,&progress)
static void exercise(CHAR16 *name,UINT32 id,UINTN n,UINT8 initial,UINT8 other,UINT8 invalid) {
  CHAR16 *progress,*results,req[100];
  active=name; expected_guid=id; stored_size=writes=signals=0;
  swprintf(req,100,L"%ls&OFFSET=0000&WIDTH=0001",name);
  assert(!read_store(name) && !*progress && edit==initial);
  edit=other; /* discarded */
  assert(!read_store(req) && !*progress && edit==initial);
  assert(!save_store(req) && !*progress && !writes && !signals);
  edit=other; write_failure=EFI_OUT_OF_RESOURCES;
  assert(save_store(req)==write_failure && progress==req && !signals);
  write_failure=0; lose=1;
  assert(save_store(req)==EFI_DEVICE_ERROR && !signals);
  lose=0;
  assert(!save_store(req) && !*progress && writes==1 && signals==1 && stored_size==n);
  if (n==4) {
    assert(!saved[1] && !saved[2] && !saved[3]); saved[3]=0x83;
    reserved=1; assert(save_store(req)==EFI_INVALID_PARAMETER); reserved=0;
  }
  assert(!read_store(req) && edit==other);
  assert(!save_store(req) && writes==1 && signals==1);
  edit=initial; assert(!save_store(req) && saved[0]==initial && writes==2 && signals==2);
  if (n==4) assert(saved[3]==0x83);
  edit=invalid; assert(save_store(req)==EFI_INVALID_PARAMETER && progress==req);
  edit=other;
  for (malformed=1;malformed<=2;malformed++) assert(save_store(req)==EFI_INVALID_PARAMETER);
  malformed=0;
  read_failure=EFI_DEVICE_ERROR; assert(save_store(req)==EFI_DEVICE_ERROR); read_failure=0;
  attributes=7; assert(read_store(req)==EFI_COMPROMISED_DATA); attributes=3;
  assert(!read_store(req)); edit=other;
  saved[0]=invalid; assert(save_store(req)==EFI_COMPROMISED_DATA); saved[0]=initial;
  stored_size=n+1; assert(save_store(req)==EFI_COMPROMISED_DATA);
  if (n==4) { stored_size=2; assert(read_store(req)==EFI_COMPROMISED_DATA); }
  assert(writes==2 && signals==2 && !outstanding);
}
int main(void) {
  CHAR16 *progress,*results, *rtc=L"PlatformSetupVar&OFFSET=00E1&WIDTH=0001";
  CHAR16 *smmu=L"OrionPcieSmmuV1", *sriov=L"ExperimentalPcieSrIovSetupVar";
  EFI_IFR_VARSTORE_EFI efi={ORION_PCIE_SMMU_SETUP_GUID,3,"OrionPcieSmmuV1"};
  active=smmu; expected_guid=0x8a33d304;
  PcdCustomFirmwareFixesEnable=0;
  assert(read_store(smmu)==EFI_NOT_FOUND && save_store(smmu)==EFI_NOT_FOUND && !reads);
  PcdCustomFirmwareFixesEnable=1;
  assert(save_store(L"Unrelated")==EFI_NOT_FOUND && !reads);
  /* Formset order. An earlier RTC write may succeed before EFI routing fails. */
  edit=1; assert(!save_store(rtc) && platform.rtc==1 && stores==1 && signals==1);
  assert(RouteConfigRespForEfiVarStore(&routing,&efi,smmu,&progress)==EFI_NOT_FOUND);
  assert(!writes && !outstanding && platform.rtc==1);
  assert(!read_store(smmu) && edit==1 && !save_store(smmu) && !writes && signals==1);
  edit=0; ddr_failure=EFI_DEVICE_ERROR;
  assert(save_store(rtc)==EFI_DEVICE_ERROR && platform.rtc==1 && signals==1);
  ddr_failure=0; assert(!save_store(rtc) && platform.rtc==0 && signals==2);
  /* A failed load falls back to IFR defaults in LoadStorage. A subsequent
     successful read must not silently re-enable a retained disabled option. */
  for (int oprom=0;oprom<=1;oprom++) {
    PcdOrionX86OpRomSetupEnable=oprom;
    active=oprom?ORION_X86_OPROM_VAR:smmu;
    expected_guid=oprom?0x915e6b9f:0x8a33d304;
    stored_size=1; saved[0]=0; edit=1;
    read_failure=EFI_DEVICE_ERROR;
    assert(read_store(active)==EFI_DEVICE_ERROR);
    read_failure=0;
    assert(save_store(rtc)==EFI_DEVICE_ERROR && stores==3 && platform.rtc==0);
    assert(save_store(active)==EFI_DEVICE_ERROR && !writes && saved[0]==0);
    assert(!read_store(active) && edit==0);
    attributes=7; edit=1;
    assert(save_store(rtc)==EFI_COMPROMISED_DATA && stores==3);
    attributes=3;
  }
  PcdOrionX86OpRomSetupEnable=0; active=smmu; expected_guid=0x8a33d304;
  assert(!save_store(rtc) && platform.rtc==1 && !writes);
  assert(!read_store(smmu) && edit==0 && !save_store(smmu) && !writes);
  exercise(smmu,0x8a33d304,1,1,0,2);
  exercise(L"ExperimentalConsoleModeSetupVar",0xc2db27cf,4,0,2,3);
#ifdef ORION_SETUP_SRIOV
  exercise(sriov,0x7f2657cc,4,1,0,2);
#else
  assert(read_store(sriov)==EFI_NOT_FOUND && save_store(sriov)==EFI_NOT_FOUND);
#endif
  return 0;
}
'''


class SetupPreferenceTests(unittest.TestCase):
    def test_first_save(self):
        driver = repo_source(HII + 'PlatformConfigDxe.c')
        router = repo_source(ROUTER).replace('\r\n', '\n')
        prefs = ''.join(re.sub(r'^#include .*', '', repo_source(path), flags=re.M) + '\n' for path in (
            'src/edk2-platforms/Silicon/CIX/Sky1/Include/OrionX86OpRomSetup.h',
            SKY + 'Include/OrionPcieSmmuSetup.h', INC + 'ExperimentalConsoleModeSetupVar.h',
            INC + 'ExperimentalPcieSrIovSetupVar.h', EXPERIMENTAL + 'OrionSetupPreferences.h'))
        functions = function(router, 'RouteConfigRespForEfiVarStore') + ''.join(
            function(driver, name) for name in ('OrionOpRomConfig', 'LoadOrionSetup', 'CommitOrionSetup', 'RouteOrionSetup',
                                                'PlatformConfigExtractConfig', 'PlatformConfigRouteConfig'))
        for o6 in (False, True):
            with self.subTest(o6=o6):
                run_c(self, PRELUDE + MOCK + ('#define ORION_SETUP_SRIOV\n' if o6 else '') + prefs + functions + TEST)

    def test_vfr_routing(self):
        text = repo_source(EXPERIMENTAL + 'PlatformConfigHii.vfr')
        text += repo_source(SKY + 'Drivers/SetupManagerDxe/PcieMenu/PcieConfig.hfr')
        for fixes in (False, True):
            for o6 in (False, True):
                prefix = '#define FixedPcdGetBool(x) 1\n' + ('#define ORION_SETUP_SRIOV\n' if o6 else '')
                form = preprocess(prefix + text, fixes)
                self.assertIn('PlatformSetupVar.RtcWakeup', form)
                self.assertEqual('varstore ORION_PCIE_SMMU_DATA_V1,' in form, fixes)
                self.assertEqual('OrionPcieSmmuV1.Enable' in form, fixes)
                self.assertNotIn('efivarstore ORION_PCIE_SMMU_DATA_V1', form)
                if fixes:
                    self.assertEqual('varstore EXPERIMENTAL_PCIE_SRIOV_SETUP_DATA,' in form, o6)
                    self.assertEqual('ExperimentalPcieSrIovSetupVar.SrIovSupport' in form, o6)
                    self.assertIn('varstore EXPERIMENTAL_CONSOLE_MODE_SETUP_DATA,', form)
                    self.assertNotIn('efivarstore EXPERIMENTAL_', form)
                else:
                    self.assertIn('efivarstore EXPERIMENTAL_CONSOLE_MODE_SETUP_DATA,', form)
