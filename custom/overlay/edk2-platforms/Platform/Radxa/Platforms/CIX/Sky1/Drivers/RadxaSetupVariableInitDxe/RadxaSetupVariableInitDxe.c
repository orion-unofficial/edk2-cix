/** @file

  Copyright 2024 Cix Technology Group Co., Ltd. All Rights Reserved

**/
#include <Uefi.h>
#include <Library/UefiLib.h>
#include <Library/DebugLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiRuntimeServicesTableLib.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/PcdLib.h>
#include "../../Include/RadxaSetupVar.h"

STATIC
VOID
ApplyBoardDeviceModelDefaults (
  OUT RADXA_SETUP_DATA  *RadxaSetupVar
  )
{
  CHAR16  *SystemProductName;

  RadxaSetupVar->PcieDeviceModel = RADXA_SETUP_PCIE_DEVICE_MODEL_LINUX;
  RadxaSetupVar->UsbDeviceModel  = RADXA_SETUP_USB_DEVICE_MODEL_LINUX;

  RadxaSetupVar->UsbGenericXhciVisible[0] = 1;
  RadxaSetupVar->UsbGenericXhciVisible[1] = 0;
  RadxaSetupVar->UsbGenericXhciVisible[2] = 1;
  RadxaSetupVar->UsbGenericXhciVisible[3] = 0;
  RadxaSetupVar->ThermalPowerModel = RADXA_SETUP_THERMAL_POWER_MODEL_VENDOR_ACPI;

  SystemProductName = (CHAR16 *)FixedPcdGetPtr (PcdSystemProductName);
  if (!StrCmp (L"Radxa Orion O6N", SystemProductName)) {
    RadxaSetupVar->UsbGenericXhciVisible[2] = 0;
  }
}

EFI_STATUS
EFIAPI
RadxaSetupVariableInitDxeEntry (
  IN EFI_HANDLE        ImageHandle,
  IN EFI_SYSTEM_TABLE  *SystemTable
  )
{
  EFI_STATUS        Status = EFI_SUCCESS;
  UINTN             VarSize;
  RADXA_SETUP_DATA  RadxaSetupVar;
  UINT32            Attributes;

  VarSize = sizeof (RADXA_SETUP_DATA);
  ZeroMem (&RadxaSetupVar, sizeof (RadxaSetupVar));
  ApplyBoardDeviceModelDefaults (&RadxaSetupVar);

  Status = gRT->GetVariable (
                  RADXA_SETUP_VAR,
                  &gRadxaSetupVariableGuid,
                  &Attributes,
                  &VarSize,
                  &RadxaSetupVar
                  );
  if ((Status != EFI_NOT_FOUND) && EFI_ERROR (Status)) {
    // A future larger schema or a read failure is not an absent variable.
    // Preserve it: rewriting here would destroy the user's saved settings.
    return Status;
  }

  if (!EFI_ERROR (Status) &&
      (Attributes != RADXA_SETUP_VAR_ATTRIBUTES ||
       !RADXA_SETUP_LAYOUT_SUPPORTED (VarSize)))
  {
    // Preserve unknown or incompatible stored preferences without consuming them.
    return EFI_COMPROMISED_DATA;
  }

  if (Status == EFI_NOT_FOUND) {
    ZeroMem (&RadxaSetupVar, sizeof (RadxaSetupVar));
    ApplyBoardDeviceModelDefaults (&RadxaSetupVar);
  }

  if ((Status == EFI_NOT_FOUND) || (VarSize != sizeof (RadxaSetupVar))) {
    Status = gRT->SetVariable (
                    RADXA_SETUP_VAR,
                    &gRadxaSetupVariableGuid,
                    RADXA_SETUP_VAR_ATTRIBUTES,
                    sizeof (RadxaSetupVar),
                    &RadxaSetupVar
                    );
    if (EFI_ERROR (Status)) {
      DEBUG ((DEBUG_ERROR, "%a: EfiSetVariable failed - %r\n", __FUNCTION__, Status));
      return Status;
    }
  }

  Status = gBS->InstallMultipleProtocolInterfaces (
                  &ImageHandle,
                  &gRadxaSetupVariableGuid,
                  NULL,
                  NULL
                  );
  if (EFI_ERROR (Status)) {
    DEBUG ((DEBUG_ERROR, "%a: InstallMultipleProtocolInterfaces failed - %r\n", __FUNCTION__, Status));
    return Status;
  }

  return Status;
}
