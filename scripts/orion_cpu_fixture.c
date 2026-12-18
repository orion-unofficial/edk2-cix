// Host configuration manager and memory services for the CIX CPU SSDT.
// Link the maintained generator and serializer without DXE or hardware.
#include <Library/BaseLib.h>
#include <Library/PcdLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/DebugLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Protocol/AcpiTable.h>

// Module specific include files.
#include <AcpiTableGenerator.h>
#include <ConfigurationManagerObject.h>
#include <ConfigurationManagerHelper.h>
#include <Library/AcpiHelperLib.h>
#include <Library/TableHelperLib.h>
#include <Library/AmlLib/AmlLib.h>
#include <Protocol/ConfigurationManagerProtocol.h>

#include "SsdtCpuTopologyGenerator.h"
#include <CIXAmlLib.h>
#include <Drivers/ConfigurationManagerDxe/ConfigurationManager.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
void *AllocatePool(UINTN n) { return malloc(n); }
void *AllocateZeroPool(UINTN n) { return calloc(1, n); }
void *AllocateCopyPool(UINTN n, const void *p) { return memcpy(malloc(n), p, n); }
void FreePool(void *p) { free(p); }
static CONST ACPI_TABLE_GENERATOR *gen;
EFI_STATUS RegisterAcpiTableGenerator(CONST ACPI_TABLE_GENERATOR *CONST g) {
  gen = g;
  return 0;
}

// CIX core order, all cores enabled. The repository CPPC test exercises
// alternative UID orders, discovery failures and SCMI return data.
static CIX_CPU_CORE cores[] = {{10, 0, 1}, {11, 1, 1}, {0, 2, 1},  {1, 3, 1},
                               {2, 4, 1},  {3, 5, 1},  {4, 6, 1},  {5, 7, 1},
                               {6, 8, 1},  {7, 9, 1},  {8, 10, 1}, {9, 11, 1}};
static CIX_CLUSTER_TOPO clusters[] = {
    {cores, 1, 2}, {cores + 2, 2, 4}, {cores + 6, 3, 2}, {cores + 8, 4, 2}, {cores + 10, 5, 2}};
static CM_CIX_CPU_TOPO_INFO topology = {clusters, 5};
static CM_ARM_GICC_INFO gicc[12];
static AML_CPC_INFO cpc[12] = PLAT_CPC_INFO;
static int cppc;
static CM_STD_OBJ_CONFIGURATION_MANAGER_INFO info = {.Revision = CONFIGURATION_MANAGER_REVISION,
                                                     .OemId = CFG_MGR_OEM_ID};
static EFI_STATUS get(CONST EDKII_CONFIGURATION_MANAGER_PROTOCOL *CONST t, CM_OBJECT_ID id,
                      CM_OBJECT_TOKEN token, CM_OBJ_DESCRIPTOR *o) {
  o->ObjectId = id;
  o->Count = 1;
  switch (id) {
  case CREATE_CM_STD_OBJECT_ID(EStdObjCfgMgrInfo):
    o->Data = &info;
    o->Size = sizeof(info);
    break;
  case CREATE_CM_ARM_OBJECT_ID(EArmObjGicCInfo):
    o->Data = gicc;
    o->Size = sizeof(gicc);
    o->Count = 12;
    break;
  case CREATE_CM_OBJECT_ID(EObjNameSpaceCix, ECixObjCpuTopoInfo):
    o->Data = &topology;
    o->Size = sizeof(topology);
    break;
#ifdef CREATE_CM_ARCH_COMMON_OBJECT_ID
  case CREATE_CM_ARCH_COMMON_OBJECT_ID(EArchCommonObjCpcInfo):
    if (!cppc)
      return EFI_NOT_FOUND;
    o->Data = (void *)token;
    o->Size = sizeof(cpc[0]);
    break;
#else
  case CREATE_CM_ARM_OBJECT_ID(EArmObjCpcInfo):
    if (!cppc)
      return EFI_NOT_FOUND;
    o->Data = cpc;
    o->Size = sizeof(cpc);
    o->Count = 12;
    break;
#endif
  default:
    fprintf(stderr, "unknown %u\n", id);
    abort();
  }
  return EFI_SUCCESS;
}
extern EFI_STATUS AcpiSsdtCpuTopologyLibConstructor(EFI_HANDLE a, EFI_SYSTEM_TABLE *b);
int main(int argc, char **argv) {
  cppc = (argc > 1);
  for (int i = 0; i < 12; i++) {
    gicc[i].AcpiProcessorUid = i;
    gicc[i].CpcToken = (CM_OBJECT_TOKEN)&cpc[cores[i].Coreid];
  }
  if (AcpiSsdtCpuTopologyLibConstructor(NULL, NULL))
    return 1;
  CM_STD_OBJ_ACPI_TABLE_INFO tab = {.TableGeneratorId = gen->GeneratorID,
                                    .AcpiTableSignature = gen->AcpiTableSignature,
                                    .AcpiTableRevision = 0,
                                    .OemTableId = EFI_ACPI_OEM_TABLE_ID,
                                    .OemRevision = EFI_ACPI_OEM_REVISION};
  EDKII_CONFIGURATION_MANAGER_PROTOCOL cm = {.GetObject = get};
  EFI_ACPI_DESCRIPTION_HEADER *table = 0;
  EFI_STATUS s = gen->BuildAcpiTable(gen, &tab, &cm, &table);
  if (s) {
    fprintf(stderr, "error %lx\n", s);
    return 1;
  }
  // Finalize the checksum as the ACPI table installer would.
  table->Checksum = 0;
  UINT8 sum = 0;
  for (int i = 0; i < table->Length; i++)
    sum += ((UINT8 *)table)[i];
  table->Checksum = -sum;
  return fwrite(table, table->Length, 1, stdout) != 1;
}
UINTN AsciiStrLen(const CHAR8 *s) { return strlen(s); }
UINT64 LShiftU64(UINT64 x, UINTN n) { return x << n; }
INTN CompareMem(const void *x, const void *y, UINTN n) { return memcmp(x, y, n); }
void *CopyMem(void *x, const void *y, UINTN n) { return memmove(x, y, n); }
void *SetMem(void *x, UINTN n, UINT8 c) { return memset(x, c, n); }
