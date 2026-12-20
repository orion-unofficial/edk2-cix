/** @file
  Dispatch the ACPI stack without consulting or changing DtAcpiPref.
  A dual-mode firmware may still use the saved preference on a later boot.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include <Uefi.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiDriverEntryPoint.h>

EFI_STATUS
EFIAPI
OrionAcpiEntryPoint (
  IN EFI_HANDLE        ImageHandle,
  IN EFI_SYSTEM_TABLE  *SystemTable
  )
{
  return gBS->InstallMultipleProtocolInterfaces (
                &ImageHandle,
                &gEdkiiPlatformHasAcpiGuid,
                NULL,
                NULL
                );
}
