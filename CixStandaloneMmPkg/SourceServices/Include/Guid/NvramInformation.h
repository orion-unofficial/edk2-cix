/** @file
  NVRAM information HOB: where the UEFI variable store and the fault tolerant
  write areas lie in the boot flash.

  On CIX Sky1 the secure OS (OP-TEE) passes these values to StandaloneMM
  after the CPU information in the boot information buffer; the MM core turns
  them into this HOB for the NOR flash driver and VariablePcdLib.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#ifndef NVRAM_INFORMATION_H_
#define NVRAM_INFORMATION_H_

#define NVRAM_INFORMATION_HOB_GUID \
  { 0x4c8167fc, 0x5a9d, 0x468e, { 0xa9, 0x42, 0x86, 0x1f, 0xb5, 0x0a, 0xb5, 0x39 } }

#pragma pack (1)
typedef struct {
  UINT64    VariableBase;     // flash offsets
  UINT64    FtwWorkingBase;
  UINT64    FtwSpareBase;
  UINT32    VariableSize;
  UINT32    FtwWorkingSize;
  UINT32    FtwSpareSize;
} NVRAM_INFORMATION_HOB_DATA;
#pragma pack ()

extern EFI_GUID  gNvramInformationHobGuid;

#endif
