#!/usr/bin/env python3
"""Execute CPPC production through MADT dispatch and CIX _CPC package assembly."""
import os
import re
import subprocess
import unittest

from tests.test_firmware_acpi_runtime import ROOT, PREFIX, execute, repo_source
from tests.test_firmware_core_order import HARNESS as MADT_HARNESS, PATH as MADT, function as madt
from reconstruction_common import (
    active_unofficial_source_ref, unofficial_checkpoints_by_edk2,
    unofficial_source_ref, resolve_ref,
)

CM = PREFIX + 'Drivers/ConfigurationManagerDxe/ConfigurationManager.c'
BASE = PREFIX.replace('custom/overlay/', 'src/')
PLATFORM = BASE + 'Include/AcpiPlatform.h'
SSDT = PREFIX + 'Library/Acpi/CIX/AcpiSsdtCpuTopologyLibCIX/SsdtCpuTopologyGenerator.c'
AML = PREFIX + 'Library/Acpi/CIX/AmlLib/CodeGen/AmlCodeGen.c'
INCLUDE = 'src/edk2/DynamicTablesPkg/Include/'


def function(text, name):
    start = text.index('\n' + name + ' (')
    return 'STATIC\nEFI_STATUS\nEFIAPI' + text[start:text.index('\n}', start) + 2]


TYPES = MADT_HARNESS + r'''
#define EFIAPI
#define OUT
#define OPTIONAL
#define MAX_UINT32 UINT32_MAX
#define MAX_UINT16 UINT16_MAX
#define BIT0 1
#define EFI_NOT_FOUND 2
#define EFI_ACPI_6_4_SYSTEM_MEMORY 0
#define EFI_ACPI_6_4_FUNCTIONAL_FIXED_HARDWARE 127
#define OFFSET_OF offsetof
#define CPUInterfaceNumber Cookie
#define GICC_ENTRY(n,m,p,v,e) {.MPIDR=m,.Flags=1}
#define EfiBootServicesData 4
#define DEBUG(x) do {} while(0)
#define ASSERT_EFI_ERROR(s) assert(!EFI_ERROR(s))
#define ZeroMem(p,n) memset(p,0,n)
#define CopyMem(d,s,n) memcpy(d,s,n)
#define CM_NULL_TOKEN NULL
#define EVT_NOTIFY_SIGNAL 3
#define TPL_CALLBACK 4
typedef struct {UINT8 AddressSpaceId,RegisterBitWidth,RegisterBitOffset,AccessSize;UINT64 Address;} GAS;
typedef GAS EFI_ACPI_6_4_GENERIC_ADDRESS_STRUCTURE;
typedef struct {UINT32 Num,Rev,Domain,Coord,Members;} AML_PSD_INFO,CIX_AML_PSD_INFO;
'''

SERVICES = r'''
typedef AML_CPC_INFO CM_ARCH_COMMON_CPC_INFO,CM_ARM_CPC_INFO;
typedef struct {UINT32 SustainedFreq,SustainedPerfLevel;} SCMI_PERFORMANCE_DOMAIN_ATTRIBUTES;
typedef struct {UINT32 Level;} SCMI_PERFORMANCE_LEVEL;
typedef struct {EFI_STATUS (*GetDomainAttributes)(void*,UINT32,SCMI_PERFORMANCE_DOMAIN_ATTRIBUTES*);} SCMI_PERFORMANCE_PROTOCOL;
// O6 1.2.4 stock FFH control. Use the five observed (nominal kHz, level)
// pairs as injected SCMI scales. The SSDT does not report raw SCMI replies.
static const SCMI_PERFORMANCE_DOMAIN_ATTRIBUTES stock[]={
  [2]={1800000,2232},[3]={2500000,7876},[4]={2600000,8192},[5]={2300000,7246},[6]={2200000,6931}};
static UINT32 queries[7];
static UINT32 domain[]={2,2,2,2,5,5,6,6,3,3,4,4};
enum {STOCK, FRACTION, WIDE, ONE, MASK, BAD_FREQ, BAD_PERF, BAD_ATTR, EMPTY, NONE,
      BAD_LEVELS, ZERO, REVERSED, OVERSIZE, TOO_SMALL, TOO_BIG, NO_PROTOCOL, NO_TIMER, END};
static unsigned scenario;
static UINTN ArmGenericTimerGetTimerFreq(void) {
  return scenario==NO_TIMER ? 0 : scenario==FRACTION ? 500000000 : 1000000000;
}
static void GetCpuCoreMask(UINT32 *mask,UINT32 *max) {
  *mask=scenario==MASK ? (1u<<7)|(1u<<8)|(1u<<9) : 0;
  *max=12;
}
static EFI_STATUS attrs(void *s,UINT32 d,SCMI_PERFORMANCE_DOMAIN_ATTRIBUTES *a) {
  assert(s && d>=2 && d<=6); queries[d]++;
  *a=stock[d];
  if(d==2)switch(scenario) {
    case FRACTION: *a=(SCMI_PERFORMANCE_DOMAIN_ATTRIBUTES){1000500,2000};break;
    case WIDE: *a=(SCMI_PERFORMANCE_DOMAIN_ATTRIBUTES){5000000,10000};break;
    case BAD_FREQ: a->SustainedFreq=0;break;
    case BAD_PERF: a->SustainedPerfLevel=0;break;
    case BAD_ATTR: return EFI_NOT_FOUND;
    case TOO_SMALL: *a=(SCMI_PERFORMANCE_DOMAIN_ATTRIBUTES){MAX_UINT32,1};break;
    case TOO_BIG: *a=(SCMI_PERFORMANCE_DOMAIN_ATTRIBUTES){1,MAX_UINT32};break;
  }
  return 0;
}
static EFI_STATUS GetPerfDomainLevelArra(UINT32 d,SCMI_PERFORMANCE_LEVEL **l,UINT32 *n) {
  static SCMI_PERFORMANCE_LEVEL levels[2];
  assert(d>=2 && d<=6);
  levels[0].Level=d==2 ? 992 : 2520;
  levels[1].Level=stock[d].SustainedPerfLevel;
  *l=levels;*n=2;
  if(d==2)switch(scenario) {
    case FRACTION: levels[0].Level=1000;levels[1].Level=2000;break;
    case WIDE: levels[0].Level=1800;levels[1].Level=12000;break;
    case ONE: *n=1;break;
    case EMPTY: *n=0;break;
    case NONE: *l=NULL;break;
    case BAD_LEVELS: return EFI_NOT_FOUND;
    case ZERO: levels[0].Level=0;break;
    case REVERSED: levels[0].Level=3000;break;
    case OVERSIZE: *n=65536;break;
  }
  return 0;
}
static SCMI_PERFORMANCE_PROTOCOL perf={attrs};
static int gArmScmiPerformanceProtocolGuid;
typedef void *EFI_EVENT;
typedef int CpuTopology;
typedef struct {struct {UINT32 CpuCppcType;} Misc;} CONFIG_PARAMS_DATA_BLOCK;
typedef struct {CONFIG_PARAMS_DATA_BLOCK *Data;} CIX_CONFIG_PARAMS_MANAGE_PROTOCOL;
typedef void *CM_OBJECT_TOKEN;
typedef struct {UINT32 Uid,Coreid,Enable;} CIX_CPU_CORE;
typedef struct {UINT32 CoreNumber;CIX_CPU_CORE *Core;} CIX_CLUSTER_TOPO;
typedef struct {UINT32 ClusterNumber;CIX_CLUSTER_TOPO *ClusterTopo;} CM_CIX_CPU_TOPO_INFO;
typedef struct {CM_CIX_CPU_TOPO_INFO *CpuTopoInfo;CM_ARM_GICC_INFO *GicCInfo;UINT32 CpuUidtoCoreNumberMap[12];CM_ARCH_COMMON_CPC_INFO CpuCpcInfo[12];} SKY1_PLATFORM_REPOSITORY_INFO;
typedef struct {SKY1_PLATFORM_REPOSITORY_INFO *PlatRepoInfo;} EDKII_CONFIGURATION_MANAGER_PROTOCOL;
static CONFIG_PARAMS_DATA_BLOCK config;
static CIX_CONFIG_PARAMS_MANAGE_PROTOCOL config_manage={&config};
static int gCixConfigParamsManageProtocolGuid, gEfiEventExitBootServicesGuid;
static int event_count;
static void SetCpuMaxFreqOnExitBootService(void) {}
static void GetValidCpuCoreNum(UINT8 *out) {*out=12;}
static EFI_STATUS GetCpuTopology(CpuTopology **out) {*out=NULL;return 0;}
static EFI_STATUS InitializeCmCixCpuTopoInfo(const EDKII_CONFIGURATION_MANAGER_PROTOCOL *p, CONFIG_PARAMS_DATA_BLOCK *c) {(void)p;assert(c==&config);return 0;}
static EFI_STATUS allocate(int kind,size_t size,void **out) {assert(kind==4);*out=malloc(size);assert(*out);return 0;}
static EFI_STATUS event(int type,int tpl,void (*callback)(void),void *context,void *guid,EFI_EVENT *out) {assert(type==EVT_NOTIFY_SIGNAL && tpl==TPL_CALLBACK);assert(callback==SetCpuMaxFreqOnExitBootService);assert(!context && guid==&gEfiEventExitBootServicesGuid);*out=NULL;event_count++;return 0;}
static EFI_STATUS locate(void *guid,void *registration,void **out) {
  assert(!registration);
  if(guid==&gArmScmiPerformanceProtocolGuid) {
    if(scenario==NO_PROTOCOL)return EFI_NOT_FOUND;
    *out=&perf;
  } else { assert(guid==&gCixConfigParamsManageProtocolGuid);*out=&config_manage; }
  return 0;
}
static struct {EFI_STATUS (*AllocatePool)(int,size_t,void **);EFI_STATUS (*LocateProtocol)(void*,void*,void**);EFI_STATUS (*CreateEventEx)(int,int,void(*)(void),void*,void*,EFI_EVENT*);} services={allocate,locate,event}, *gBS=&services;
'''

# Capture integer/register entries at the AML serializer boundary. The CPU
# generator selects the package by UID. Its _CPC inputs use physical Coreid
# on older trees and a GICC token on current ones.
SINK = r'''
typedef struct {UINT32 seen,count,num[23];GAS reg[23];} Package;
typedef void *AML_OBJECT_NODE_HANDLE,*AML_NODE_HANDLE;
typedef int ACPI_TABLE_GENERATOR;
static Package packages[12],*current;
static EFI_STATUS CreateAmlCpu(void *gen,void *parent,CM_ARM_GICC_INFO *g,UINT32 uid,void **node) {
  assert(gen && parent && uid<12 && g->AcpiProcessorUid==uid);
  *node=current=&packages[uid];current->seen++;return 0;
}
static void count_objects(UINT32 *out,UINT32 n) {*out=n;}
#define GetECixObjCpuTopoInfo(p,t,out,n) (*(out)=(p)->PlatRepoInfo->CpuTopoInfo,count_objects(n,1),0)
#define GetEArmObjGicCInfo(p,t,out,n) (*(out)=(p)->PlatRepoInfo->GicCInfo,count_objects(n,12),0)
#define GetEArmObjCpcInfo(p,t,out,n) (CppcEnable ? (*(out)=(p)->PlatRepoInfo->CpuCpcInfo,*(n)=12,0) : EFI_NOT_FOUND)
#define GetEArchCommonObjCpcInfo(p,t,out,n) (CppcEnable ? (*(out)=(t),0) : EFI_NOT_FOUND)
#define CreateAmlScmiDomains(...) 0
#define CreateAmlProcessorContainer(p,parent,id,n) (*(n)=(parent),0)
#define AmlCodeGenMethodRetInteger(name,v,...) ((void)(v),0)
#define CreateAmlLpiMethod(...) 0
#define CreateAmlPsdNode(...) 0
#define AmlCodeGenNamePackage(name,parent,node) (assert(!strcmp(name,"_CPC")),*(node)=current,0)
#define AmlGetFixedArgument(node,i) (node)
#define EAmlNodeObject 1
#define AmlGetNodeType(node) EAmlNodeObject
#define AmlNodeHasOpCode(node,op,i) 1
#define AmlDeleteTree(node) ((void)0)
#define LinkNode(node,parent,out) (assert((node)==(parent)),0)
static EFI_STATUS AmlAddRegisterToPackage(GAS *reg,Package *p) {
  assert(p==current && p->count<23);p->reg[p->count++]=*reg;return 0;
}
static EFI_STATUS AmlCodeGenInteger(UINT32 value,void **node) {
  *node=(void*)(uintptr_t)value;return 0;
}
static EFI_STATUS AmlVarListAddTail(Package *p,void *value) {
  assert(p==current && p->count<23);p->num[p->count++]=(UINT32)(uintptr_t)value;return 0;
}
'''

MAIN = r'''
static void check_fast(Package *p, UINT32 core, UINT32 original) {
  UINT32 d=domain[core],low=d==2?992:2520,high=stock[d].SustainedPerfLevel;
  UINT32 low_mhz=800,mhz=stock[d].SustainedFreq/1000,ref=d==2?1240:3150;
  if(scenario==FRACTION) {
    ref/=2;
    if(d==2) {low=1000;high=2000;low_mhz=500;mhz=1001;ref=999;}
  }
  if(d==2 && scenario==WIDE) {low=1800;high=12000;low_mhz=900;mhz=6000;ref=2000;}
  if(d==2 && scenario==ONE) {high=low;mhz=low_mhz;}
  assert(p->num[2]==high && p->num[3]==high && p->num[4]==low && p->num[5]==low);
  assert(p->reg[7].Address==0x06590094u+4*(d-2) && p->reg[7].AddressSpaceId==0);
  for(UINT32 i=13;i<=14;i++) {
    assert(p->reg[i].AddressSpaceId==127 && p->reg[i].RegisterBitWidth==64);
    assert(p->reg[i].Address==14-i);
  }
  assert(p->num[20]==(fixes ? ref : original));
  assert(p->num[21]==low_mhz && p->num[22]==mhz);
}

int main(void) {
  fixes=FIXES;
  boot_core=10;(void)ArmReadMpidr;
  UINT32 map[12]={10,11,0,1,2,3,4,5,6,7,8,9};
  CIX_CPU_CORE cores[12];
  CIX_CLUSTER_TOPO clusters[3]={{4,cores},{4,cores+4},{4,cores+8}};
  CM_CIX_CPU_TOPO_INFO topo={3,clusters};
  CM_ARM_GICC_INFO ordered[12];
  AML_CPC_INFO original[12]=PLAT_CPC_INFO;
  ACPI_TABLE_GENERATOR gen=0;
  for(UINT32 mode=CPPC_DISABLE;mode<=CPPC_PCC;mode++)
  for(scenario=STOCK;scenario<((mode==CPPC_FAST_CHANNEL && fixes)?END:1);scenario++) {
    SKY1_PLATFORM_REPOSITORY_INFO repo={.CpuTopoInfo=&topo,.CpuCpcInfo=PLAT_CPC_INFO};
    EDKII_CONFIGURATION_MANAGER_PROTOCOL protocol={&repo};
    CppcEnable=TRUE;
    config.Misc.CpuCppcType=mode;event_count=0;
    memset(queries,0,sizeof(queries));memset(packages,0,sizeof(packages));
    UINT32 mask,max;
    GetCpuCoreMask(&mask,&max);
    for(UINT32 i=0;i<12;i++) cores[i]=(CIX_CPU_CORE){i,map[i],map[i]!=7 && !(mask&(1u<<map[i]))};
    assert(InitializePlatformRepository(&protocol)==EFI_SUCCESS);
    assert(event_count==(mode==CPPC_DISABLE));
    assert(AddGICCList(ordered,repo.GicCInfo,12,5)==EFI_SUCCESS);
    assert(CreateTopologyFromCpuTopoInfo(&gen,&protocol,&gen)==EFI_SUCCESS);
    for(UINT32 i=0;i<12;i++) {
      UINT32 uid=ordered[i].AcpiProcessorUid, core=ordered[i].MPIDR>>8;
      assert(uid<12 && map[uid]==core && repo.CpuUidtoCoreNumberMap[uid]==core);
      assert(ordered[i].Flags==cores[uid].Enable);
      int token_expected=fixes ? mode!=CPPC_DISABLE : VENDOR_TOKENS;
      assert(ordered[i].CpcToken==(token_expected ? (CM_OBJECT_TOKEN)&repo.CpuCpcInfo[core] : CM_NULL_TOKEN));
      Package *p=&packages[uid];assert(p->seen==1);
      if(mode==CPPC_DISABLE || (mask&(1u<<core)) || scenario>=NO_PROTOCOL ||
         (domain[core]==2 && scenario>=BAD_FREQ)) {
        assert(!p->count);continue;
      }
      assert(p->count==23 && p->num[0]==23 && p->num[1]==3);
      if(mode==CPPC_PCC) {
        assert(p->reg[20].AddressSpaceId==10 && p->reg[20].Address==64*core+44);
        assert(p->reg[13].AddressSpaceId==10 && p->reg[13].Address==64*core);
      } else check_fast(p,core,original[core].ReferencePerformanceInteger);
    }
    if(fixes) for(UINT32 d=2;d<=6;d++)
      assert(queries[d]==(mode==CPPC_FAST_CHANNEL && scenario<NO_PROTOCOL && !(scenario==MASK && d==3)));
    free(repo.GicCInfo);
  }
  return 0;
}
'''


def harness(read):
    custom = read(CM)
    vendor = read(CM.replace('custom/overlay/', 'src/'))
    header = read(CM[:-1].replace('custom/overlay/', 'src/') + 'h')
    topology = read(SSDT)
    aml = read(AML)
    include = read(INCLUDE + 'Library/AmlLib/AmlLib.h')
    fields = read(INCLUDE + re.search(r'#include <(AmlCpcInfo.h|AcpiObjects.h)>', include)[1])
    vendor_tokens = 'GicCInfo[GicCIndex].CpcToken' in function(vendor, 'InitializeCmArmGiccInfo')
    state = re.search(r'BOOLEAN\s+CppcEnable\s*=\s*TRUE\s*;', custom).group()
    return '\n'.join((
        TYPES, fields[fields.index('typedef struct AmlCpcInfo'):fields.index('} AML_CPC_INFO;') + len('} AML_CPC_INFO;')],
        re.sub(r'^#include.*', '', read(PLATFORM), flags=re.M),
        header[header.index('#define CPC_NULL_BUFFER'):header.index('/** A structure describing the platform')],
        SERVICES, state, SINK,
        custom[custom.index('STATIC\nEFI_STATUS\nGetCpcGranularity ('):custom.index('/** Initialize the CPU topology')],
        function(custom, 'InitializeCmArmGiccInfo'), function(custom, 'InitializePlatformRepository'),
        aml[aml.index('STATIC\nBOOLEAN\nEFIAPI\nIsNullGenericAddress ('):aml.index('\n}', aml.index('\nAmlCreateCpcNode (')) + 2],
        function(topology, 'CreateAmlCpcNode'), function(topology, 'CreateTopologyFromCpuTopoInfo'),
        madt(read(MADT), 'AddGICCList'), MAIN.replace('VENDOR_TOKENS', str(int(vendor_tokens)))))


def variants():
    if os.environ.get('SOURCE_TEST_ROOT') or os.environ.get('SOURCE_TEST_REF'):
        yield os.environ.get('SOURCE_TEST_REF', 'local'), harness(repo_source)
        return
    refs = sorted({
        active_unofficial_source_ref(ROOT, radxa, edk2)
        or unofficial_source_ref(ROOT, radxa, edk2)
        for edk2, checkpoints in unofficial_checkpoints_by_edk2(ROOT).items()
        for radxa in checkpoints
    })
    paths = [CM, CM.replace('custom/overlay/', 'src/'), CM[:-1].replace('custom/overlay/', 'src/') + 'h',
             PLATFORM, SSDT, AML, MADT, INCLUDE + 'Library/AmlLib/AmlLib.h',
             INCLUDE + 'AcpiObjects.h', INCLUDE + 'AmlCpcInfo.h']
    query = ''.join(f'{resolve_ref(ROOT, ref)}:{path}\n' for ref in refs for path in paths)
    ids = subprocess.check_output(['git', '-C', str(ROOT), 'cat-file', '--batch-check=%(objectname)'],
                                  text=True, input=query).splitlines()
    cache = {}
    for i, ref in enumerate(refs):
        identities = dict(zip(paths, ids[i * len(paths):(i + 1) * len(paths)], strict=True))

        def read(path):
            oid = identities[path]
            if oid not in cache:
                cache[oid] = repo_source(path, ref=ref)
            return cache[oid]

        yield ref, harness(read)


class FirmwareCppcRuntimeTests(unittest.TestCase):
    def test_physical_tokens_and_disabled_mode_in_every_core_order(self):
        seen = set()
        for ref, source in variants():
            if source in seen:
                continue
            seen.add(source)
            for order, fixes in (('CIX', 0), ('CIX', 1), ('PERFORMANCE', 1)):
                with self.subTest(ref=ref, order=order, fixes=fixes):
                    flags = '' if order == 'CIX' else '#define ENABLE_CORE_ORDER_PERFORMANCE 1\n'
                    execute(flags + f'#define FIXES {fixes}\n' + source)
        self.assertTrue(seen, 'no selected Unofficial source checkpoints')


if __name__ == '__main__':
    unittest.main()
