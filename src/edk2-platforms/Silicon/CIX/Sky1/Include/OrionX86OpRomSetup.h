/** @file
  Orion's PCI Option ROM preference has its own store. Keep the vendor
  PlatformSetupVar and RadxaSetupVar layouts and their migration unchanged.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#ifndef ORION_X86_OPROM_SETUP_H_
#define ORION_X86_OPROM_SETUP_H_

#define ORION_X86_OPROM_SETUP_GUID  \
  { 0x915e6b9f, 0x2eca, 0x4e0e, { 0xae, 0x4a, 0x33, 0xd9, 0x18, 0xb3, 0x3c, 0x29 } }

typedef struct {
  UINT8    Enable;
} ORION_X86_OPROM_DATA_V1;

#ifndef VFRCOMPILE
#include <Library/UefiRuntimeServicesTableLib.h>

#define ORION_X86_OPROM_VAR         L"OrionX86OpRomV1"
#define ORION_X86_OPROM_ATTRIBUTES  (EFI_VARIABLE_NON_VOLATILE | EFI_VARIABLE_BOOTSERVICE_ACCESS)

STATIC EFI_GUID  mOrionX86OpRomGuid = ORION_X86_OPROM_SETUP_GUID;

STATIC
EFI_STATUS
ReadOrionX86OpRomSetup (
  OUT ORION_X86_OPROM_DATA_V1  *Setup
  )
{
  EFI_STATUS  Status;
  UINT32      Attributes;
  UINTN       Size;

  Size   = sizeof (*Setup);
  Status = gRT->GetVariable (ORION_X86_OPROM_VAR, &mOrionX86OpRomGuid, &Attributes, &Size, Setup);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  if ((Size != sizeof (*Setup)) || (Attributes != ORION_X86_OPROM_ATTRIBUTES) || (Setup->Enable > 1)) {
    return EFI_COMPROMISED_DATA;
  }

  return EFI_SUCCESS;
}
#endif

#endif
