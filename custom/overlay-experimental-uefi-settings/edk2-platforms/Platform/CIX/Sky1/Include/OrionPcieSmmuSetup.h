/** @file
  Versioned configuration for the Orion PCIe IORT policy.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#ifndef ORION_PCIE_SMMU_SETUP_H_
#define ORION_PCIE_SMMU_SETUP_H_

#define ORION_PCIE_SMMU_SETUP_GUID \
  { 0x8a33d304, 0xbd41, 0x44a7, { 0x89, 0x9c, 0x27, 0xaf, 0xca, 0xfd, 0x16, 0xbc } }

#define ORION_PCIE_IORT_SIGNATURE  SIGNATURE_32 ('P', 'I', 'O', 'R')

typedef struct {
  UINT8    Enable;
} ORION_PCIE_SMMU_DATA_V1;

#if !defined (VFRCOMPILE) && !defined (ORION_SETUP_PREFERENCES)
#include <Library/UefiRuntimeServicesTableLib.h>

STATIC
BOOLEAN
OrionPcieSmmuEnabled (
  VOID
  )
{
  EFI_GUID                 Guid = ORION_PCIE_SMMU_SETUP_GUID;
  ORION_PCIE_SMMU_DATA_V1   Setup;
  UINTN                    Size = sizeof (Setup);
  UINT32                   Attributes;
  EFI_STATUS               Status;

  Status = gRT->GetVariable (L"OrionPcieSmmuV1", &Guid, &Attributes, &Size, &Setup);
  if (EFI_ERROR (Status) || (Size != sizeof (Setup)) ||
      (Attributes != (EFI_VARIABLE_NON_VOLATILE | EFI_VARIABLE_BOOTSERVICE_ACCESS)))
  {
    return TRUE;
  }

  return Setup.Enable != 0;
}
#endif

#endif
