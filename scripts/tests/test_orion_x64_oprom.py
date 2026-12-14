#!/usr/bin/env python3
"""Exercise the Orion Setup buffer and PCI per-image dispatch with mock EFI services."""
import re
import unittest

from tests.test_firmware_acpi_runtime import preprocess, repo_source
from tests.test_firmware_update_safety import PRELUDE, function, run_c

ROOT = 'custom/overlay/edk2-platforms/Platform/'
PCI = ROOT + 'CIX/Sky1/Drivers/Pci/PciBusDxe/'
HII = ROOT + 'Radxa/Platforms/CIX/Sky1/Drivers/PlatformConfigDxe/'
EXPERIMENTAL = HII.replace('overlay/', 'overlay-experimental-uefi-settings/')
CIX = 'src/edk2-platforms/Silicon/CIX/Sky1/'
HEADERS = 'src/edk2/MdePkg/Include/IndustryStandard/'
PCD = 'gCixTokenSpaceGuid.PcdOrionX86OpRomSetupEnable'

VARIABLES = r'''
#include <wchar.h>
#define CONST const
#define OPTIONAL
#define EFI_COMPROMISED_DATA 0x8000000000000021ULL
#define EFI_BUFFER_TOO_SMALL 0x8000000000000005ULL
#define EFI_VARIABLE_NON_VOLATILE 1
#define EFI_VARIABLE_BOOTSERVICE_ACCESS 2
#define FixedPcdGetBool(token) token
#define ASSERT assert
static int PcdCustomFirmwareFixesEnable=1,PcdOrionX86OpRomSetupEnable=1;
typedef struct { UINT32 a; UINT16 b,c; UINT8 d[8]; } EFI_GUID;
static EFI_STATUS read_status=EFI_NOT_FOUND,write_status;
static unsigned reads,writes;
static UINT8 saved;
static UINTN stored_size=1;
static UINT32 attrs=3;
static int lose_write;
static EFI_STATUS get(wchar_t *name,EFI_GUID *id,UINT32 *a,UINTN *size,void *p) {
  assert(!wcscmp(name,L"OrionX86OpRomV1") && id->a==0x915e6b9f && *size==1);
  ++reads; *a=attrs; *size=stored_size; *(UINT8*)p=saved;
  return read_status;
}
static EFI_STATUS set(wchar_t *name,EFI_GUID *id,UINT32 a,UINTN size,void *p) {
  assert(!wcscmp(name,L"OrionX86OpRomV1") && id->a==0x915e6b9f && a==3 && size==1);
  ++writes;
  if (!write_status && !lose_write) { saved=*(UINT8*)p; read_status=0; }
  return write_status;
}
static struct { __typeof__(&get) GetVariable; __typeof__(&set) SetVariable; } rt={get,set};
#define gRT (&rt)
'''

BROWSER = r'''
typedef wchar_t *EFI_STRING;
typedef int EFI_HII_CONFIG_ACCESS_PROTOCOL;
static EFI_GUID gPlatformSetupVariableGuid,gPlatformConfigFormSetGuid,gEfiHiiConfigRoutingProtocolGuid;
#define PLATFORM_SETUP_VAR L"platform"
#define COMPLIANCE_VAR L"compliance"
#define StrStr wcsstr
#define StrLen wcslen
#define StrSize(s) ((wcslen(s)+1)*sizeof(wchar_t))
#define UnicodeSPrint(dst,n,fmt,c,size) swprintf(dst,(n)/sizeof(wchar_t),L"%ls&OFFSET=0000&WIDTH=%04x",c,size)
#define HiiIsConfigHdrMatch(s,g,n) ((g)->a==0x915e6b9f && !wcsncmp(s,n,wcslen(n)))
#define ExtractOrionSetup(a,b,c) EFI_UNSUPPORTED
#define RouteOrionSetup(a,b) EFI_UNSUPPORTED
static UINT8 edit;
static EFI_STATUS encode(void *r,wchar_t *config,UINT8 *p,UINTN n,wchar_t **results,wchar_t **progress) {
  assert(n==1 && wcsstr(config,L"&OFFSET=")); edit=*p; *progress=config+wcslen(config);
  return EFI_SUCCESS;
}
static EFI_STATUS decode(void *r,wchar_t *config,UINT8 *p,UINTN *n,wchar_t **progress) {
  assert(*n==1); *progress=config+wcslen(config); *p=edit; *n=0;
  return edit==254?EFI_INVALID_PARAMETER:EFI_SUCCESS;
}
typedef struct { __typeof__(&encode) BlockToConfig; __typeof__(&decode) ConfigToBlock; } EFI_HII_CONFIG_ROUTING_PROTOCOL;
static EFI_HII_CONFIG_ROUTING_PROTOCOL router={encode,decode};
static EFI_STATUS locate(void *id,void *key,void **out) { *out=&router; return 0; }
static struct { __typeof__(&locate) LocateProtocol; } bs={locate};
#define gBS (&bs)
'''

BROWSER_TEST = r'''
int main(void) {
  wchar_t *request=L"OrionX86OpRomV1&OFFSET=0000&WIDTH=0001",*progress,*results;
  #define open_form() PlatformConfigExtractConfig(NULL,request,&progress,&results)
  #define save_form() PlatformConfigRouteConfig(NULL,request,&progress)
  PcdOrionX86OpRomSetupEnable=0;
  assert(open_form()==EFI_NOT_FOUND && save_form()==EFI_NOT_FOUND && !reads && !writes);
  PcdOrionX86OpRomSetupEnable=1; PcdCustomFirmwareFixesEnable=0;
  assert(open_form()==EFI_NOT_FOUND && save_form()==EFI_NOT_FOUND && !reads && !writes);
  PcdCustomFirmwareFixesEnable=1;
  assert(!PlatformConfigExtractConfig(NULL,ORION_X86_OPROM_VAR,&progress,&results) && !*progress && edit==1);
  edit=0; /* Discard edits. Reopening must not create or alter an EFI variable. */
  assert(!open_form() && edit==1 && !writes);
  assert(!save_form() && !writes);
  edit=0; assert(!save_form() && !*progress && writes==1 && saved==0);
  edit=1; assert(!open_form() && edit==0 && writes==1);
  edit=2; assert(save_form()==EFI_INVALID_PARAMETER && progress==request && writes==1);
  edit=254; assert(save_form()==EFI_INVALID_PARAMETER && writes==1);
  edit=1; write_status=EFI_DEVICE_ERROR;
  assert(save_form()==EFI_DEVICE_ERROR && progress==request && !saved);
  write_status=0; lose_write=1;
  assert(save_form()==EFI_DEVICE_ERROR && progress==request && !saved);
  lose_write=0; assert(!save_form() && saved==1 && !*progress);
  attrs=7; assert(save_form()==EFI_COMPROMISED_DATA);
  attrs=3; stored_size=0; assert(open_form()==EFI_COMPROMISED_DATA);
  stored_size=1; saved=2; assert(open_form()==EFI_COMPROMISED_DATA);
  assert(!outstanding);
  return 0;
}
'''

BUS = r'''
#define PCI_EXPANSION_ROM_HEADER_SIGNATURE 0xaa55
#define PCI_DATA_STRUCTURE_SIGNATURE 0x52494350
#define PCI_CODE_TYPE_EFI_IMAGE 3
#define EFI_PCI_EXPANSION_ROM_HEADER_EFISIGNATURE 0xef1
#define EFI_PCI_EXPANSION_ROM_HEADER_COMPRESSED 1
#define EFI_IMAGE_SUBSYSTEM_EFI_APPLICATION 10
#define EFI_IMAGE_SUBSYSTEM_EFI_BOOT_SERVICE_DRIVER 11
#define EFI_IMAGE_SUBSYSTEM_EFI_RUNTIME_DRIVER 12
#define IMAGE_FILE_MACHINE_X64 0x8664
#define IMAGE_FILE_MACHINE_ARM64 0xaa64
#define EFI_IMAGE_DOS_SIGNATURE 0x5a4d
#define EFI_IMAGE_NT_SIGNATURE 0x4550
#define EFI_TE_IMAGE_HEADER_SIGNATURE 0x5a56
#define MEDIA_DEVICE_PATH 4
#define MEDIA_RELATIVE_OFFSET_RANGE_DP 8
#define DevicePathType(p) ((p)->Type)
#define DevicePathSubType(p) ((p)->SubType)
#define DevicePathNodeLength(p) ((p)->Length)
#define SetDevicePathNodeLength(p,n) ((p)->Length=(n))
#define IsDevicePathEnd(p) 1
typedef void *EFI_HANDLE;
typedef struct { UINT8 Type,SubType; UINT16 Length; } EFI_DEVICE_PATH_PROTOCOL;
typedef struct { EFI_DEVICE_PATH_PROTOCOL Header; UINT64 StartingOffset,EndingOffset; } MEDIA_RELATIVE_OFFSET_RANGE_DEVICE_PATH;
typedef struct { UINTN SegmentNumber; } ROOT_BRIDGE;
typedef struct {
  struct { void *RomImage; UINTN RomSize; } PciIo;
  UINTN RomSize,BusNumber,DeviceNumber,FunctionNumber;
  ROOT_BRIDGE *PciRootBridgeIo;
} PCI_IO_DEVICE;
static struct { EFI_HANDLE DriverBindingHandle; } gPciBusDriverBinding;
static PCI_IO_DEVICE pci;
static EFI_GUID gEfiDecompressProtocolGuid;
static int attempts,starts,mapped,driver_paths,authentication_denied;
static EFI_STATUS info(void *a,void *src,UINT32 len,UINT32 *n,UINT32 *scratch) {
  *n=len; *scratch=16; return 0;
}
static EFI_STATUS decompress(void *a,void *src,UINT32 len,void *out,UINT32 n,void *temp,UINT32 size) {
  for (UINTN i=0;i<len;i++) ((UINT8*)out)[i]=((UINT8*)src)[i]^0x5a;
  return 0;
}
typedef struct { __typeof__(&info) GetInfo; __typeof__(&decompress) Decompress; } EFI_DECOMPRESS_PROTOCOL;
static EFI_DECOMPRESS_PROTOCOL codec={info,decompress};
static EFI_STATUS locate(void *id,void *key,void **out) { *out=&codec; return 0; }
static EFI_DEVICE_PATH_PROTOCOL *append(EFI_DEVICE_PATH_PROTOCOL *p) {
  void *copy=AllocatePool(p->Length); memcpy(copy,p,p->Length); return copy;
}
#define AppendDevicePathNode(d,p) append(p)
#define AddDriver(d,h,p) do { if (!(h)) ++driver_paths; } while(0)
#define PciRomAddImageMapping(...) (++mapped)
static EFI_STATUS load(int,EFI_HANDLE,EFI_DEVICE_PATH_PROTOCOL*,void*,UINTN,EFI_HANDLE*);
static EFI_STATUS start(EFI_HANDLE image,void *size,void *text) {
  starts|=(int)(uintptr_t)image; return 0;
}
static struct { __typeof__(&locate) LocateProtocol; __typeof__(&load) LoadImage; __typeof__(&start) StartImage; } bs={locate,load,start};
#define gBS (&bs)
'''

BUS_TEST = r'''
static EFI_STATUS load(int policy,EFI_HANDLE parent,EFI_DEVICE_PATH_PROTOCOL *path,void *source,UINTN len,EFI_HANDLE *image) {
  assert(!policy && !source && !len);
  UINT8 out[512]; UINTN size=0;
  int bit=1<<(((MEDIA_RELATIVE_OFFSET_RANGE_DEVICE_PATH*)path)->StartingOffset/512);
  attempts|=bit;
  EFI_STATUS status=LocalLoadFile2(&pci,path,&size,NULL);
  if(status!=EFI_BUFFER_TOO_SMALL) return status;
  assert(size<=sizeof(out));
  status=LocalLoadFile2(&pci,path,&size,out);
  if(status) return status;
  if(authentication_denied&bit) return EFI_SECURITY_VIOLATION;
  *image=(EFI_HANDLE)(uintptr_t)bit; return 0;
}
static void image(UINT8 *rom,UINT16 machine,UINT16 actual,int compressed,int last) {
  EFI_PCI_EXPANSION_ROM_HEADER *h=(void*)rom;
  *h=(EFI_PCI_EXPANSION_ROM_HEADER){.Signature=0xaa55,.EfiSignature=0xef1,.InitializationSize=1,
      .PcirOffset=32,.EfiSubsystem=11,.EfiMachineType=machine,.EfiImageHeaderOffset=65,.CompressionType=compressed};
  PCI_DATA_STRUCTURE *pcir=(void*)(rom+32);
  *pcir=(PCI_DATA_STRUCTURE){.Signature=PCI_DATA_STRUCTURE_SIGNATURE,.ImageLength=1,.CodeType=3,.Indicator=last?128:0};
  rom[65]='P'; rom[66]='E'; memcpy(rom+69,&actual,2);
  if(compressed)for(int i=65;i<512;i++)rom[i]^=0x5a;
}
int main(void) {
  UINT8 rom[4*512]={0}; ROOT_BRIDGE bridge={0};
  pci.PciIo.RomImage=rom; pci.PciIo.RomSize=pci.RomSize=sizeof(rom); pci.PciRootBridgeIo=&bridge;
  image(rom,IMAGE_FILE_MACHINE_X64,IMAGE_FILE_MACHINE_X64,0,0);
  image(rom+512,IMAGE_FILE_MACHINE_ARM64,IMAGE_FILE_MACHINE_ARM64,1,0);
  image(rom+1024,IMAGE_FILE_MACHINE_X64,IMAGE_FILE_MACHINE_X64,1,0);
  image(rom+1536,IMAGE_FILE_MACHINE_ARM64,IMAGE_FILE_MACHINE_ARM64,0,1);
  read_status=0; saved=0;
  INIT
  assert(!ProcessOpRomImage(&pci));
  assert(starts==EXPECTED && attempts==EXPECTED && mapped==(EXPECTED==15?4:2));
  assert(reads==READS && !writes && !driver_paths);
  saved=1; /* A subsequent Save must not switch dispatch during this enumeration. */
  starts=attempts=mapped=0; authentication_denied=2;
  assert(!ProcessOpRomImage(&pci) && starts==(EXPECTED&~2) && driver_paths==1 && reads==READS);
  MEDIA_RELATIVE_OFFSET_RANGE_DEVICE_PATH node={{4,8,sizeof(node)},0,511};
  UINT8 out[512]; UINTN size=sizeof(out);
  assert(LocalLoadFile2(&pci,&node.Header,&size,out)==(EXPECTED==15?0:EFI_UNSUPPORTED));
  memset(rom,0,sizeof(rom));
  image(rom,IMAGE_FILE_MACHINE_ARM64,IMAGE_FILE_MACHINE_X64,1,1);
  size=sizeof(out);
  assert(LocalLoadFile2(&pci,&node.Header,&size,out)==(EXPECTED==15?0:EFI_UNSUPPORTED));
  starts=0; authentication_denied=0;
  assert(ProcessOpRomImage(&pci)==(EXPECTED==15?0:EFI_NOT_FOUND));
  assert(starts==(EXPECTED==15?1:0) && !writes && !outstanding);
  if(PcdCustomFirmwareFixesEnable) {
    pci.PciIo.RomSize=511;
    assert(ProcessOpRomImage(&pci)==EFI_NOT_FOUND);
    assert(LocalLoadFile2(&pci,&node.Header,&size,out)==EFI_INVALID_PARAMETER);
    pci.PciIo.RomSize=512;
    node.EndingOffset=10;
    assert(LocalLoadFile2(&pci,&node.Header,&size,out)==EFI_NOT_FOUND);
    node.EndingOffset=511;
    PCI_DATA_STRUCTURE *record=(void*)(rom+32);
    for(int i=0;i<4;i++) {
      image(rom,IMAGE_FILE_MACHINE_ARM64,IMAGE_FILE_MACHINE_ARM64,0,0);
      if(i==0) record->ImageLength=0;
      if(i==1) record->ImageLength=2;
      if(i==2) record->Signature=0;
      if(i==3) ((EFI_PCI_EXPANSION_ROM_HEADER*)rom)->PcirOffset=510;
      assert(ProcessOpRomImage(&pci)==EFI_NOT_FOUND);
      assert(LocalLoadFile2(&pci,&node.Header,&size,out)==EFI_NOT_FOUND);
    }
  }
  UINT8 data[80]={'M','Z'}; UINT32 offset=65;
  memcpy(data+60,&offset,4); memcpy(data+65,"PE\0\0\x64\x86",6);
  for(UINTN n=0;n<=sizeof(data);n++) assert(IsX64OpRomPayload(data,n)==(n>=71));
  memset(data+60,255,4); assert(!IsX64OpRomPayload(data,sizeof(data)));
  assert(IsX64OpRomPayload((const UINT8*)"VZ\x64\x86",4));
  assert(!IsX64OpRomPayload((const UINT8*)"VZ\x64\x86",3));
  return 0;
}
'''


def structures(filename, names):
    header = repo_source(HEADERS + filename)
    return '\n'.join(re.search(r'typedef struct \{[^{}]*\} ' + name + ';', header)[0] for name in names)


def common():
    header = repo_source(CIX + 'Include/OrionX86OpRomSetup.h')
    return PRELUDE + VARIABLES + re.sub(r'^#include .*', '', header, flags=re.M)


class OrionOpRomTests(unittest.TestCase):
    def test_setup_persistence(self):
        text = repo_source(HII + 'PlatformConfigDxe.c')
        functions = ''.join(function(text, name) for name in
                            ('OrionOpRomConfig', 'PlatformConfigExtractConfig', 'PlatformConfigRouteConfig'))
        run_c(self, common() + BROWSER + functions + BROWSER_TEST)

    def test_visibility_and_selection(self):
        self.assertIn(PCD + '|FALSE|BOOLEAN|', repo_source(CIX + 'CixPkg.dec'))
        for path in (HII, EXPERIMENTAL):
            self.assertIn(PCD, repo_source(path + 'PlatformConfigDxe.inf'))
        inf = repo_source(PCI + 'PciBusDxe.inf')
        self.assertIn(PCD, inf)
        self.assertIn('OrionPciOptionRomSupport.c', inf)
        self.assertIn('UefiRuntimeServicesTableLib', inf)
        self.assertNotIn('OrionX86OpRomV1', repo_source(HII + 'PlatformConfigHii.vfr'))
        vfr = repo_source(EXPERIMENTAL + 'PlatformConfigHii.vfr')
        for fixes in (0, 1):
            for packaged in (0, 1):
                prefix = f'#define FixedPcdGetBool(token) {packaged}\n'
                form = preprocess(prefix + vfr, fixes)
                self.assertEqual(form.count('OrionX86OpRomV1'), 2 if fixes and packaged else 0)
        self.assertIn('varstore ORION_X86_OPROM_DATA_V1,', form)
        self.assertIn('flags = NUMERIC_SIZE_1 | RESET_REQUIRED,', form)
        self.assertIn('STR_ENABLED), value = 1, flags = DEFAULT | MANUFACTURING;', form)
        self.assertIn('STR_DISABLED), value = 0, flags = 0;', form)
        self.assertIn('STR_ORION_X64_OPROM_HELP', repo_source(EXPERIMENTAL + 'ExperimentalUefiSettings.uni'))

    def test_dispatch(self):
        text = repo_source(PCI + 'OrionPciOptionRomSupport.c')
        functions = ''.join(function(text, name) for name in
                            ('OrionX64OpRomDisabled', 'IsX64OpRomPayload', 'LocalLoadFile2', 'ProcessOpRomImage'))
        types = (structures('PeImage.h', ['EFI_IMAGE_DOS_HEADER', 'EFI_IMAGE_FILE_HEADER',
                                          'EFI_IMAGE_DATA_DIRECTORY', 'EFI_TE_IMAGE_HEADER'])
                 + structures('Pci22.h', ['PCI_DATA_STRUCTURE', 'EFI_PCI_EXPANSION_ROM_HEADER']))
        harness = common() + '\n#pragma pack(1)\n' + types + '\n#pragma pack()\n' + BUS + functions
        for init, mask, reads in (('', 10, 1), ('saved=1;', 15, 1), ('read_status=EFI_NOT_FOUND;', 15, 1),
                                  ('saved=2;', 15, 1), ('attrs=7;', 15, 1), ('stored_size=0;', 15, 1),
                                  ('PcdCustomFirmwareFixesEnable=0;', 15, 0),
                                  ('PcdOrionX86OpRomSetupEnable=0;', 15, 0)):
            with self.subTest(init=init):
                run_c(self, harness + f'\n#define INIT {init}\n#define EXPECTED {mask}\n#define READS {reads}\n' + BUS_TEST)


if __name__ == '__main__':
    unittest.main()
