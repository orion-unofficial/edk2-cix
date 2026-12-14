/** @file
  Per-controller Orion NVMe handoff state.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#pragma once

#include <Library/PcdLib.h>

#if FixedPcdGetBool (PcdCustomFirmwareFixesEnable)
#include <Protocol/PciRootBridgeIo.h>

typedef struct {
  // First member. DriverBindingStart is the sole allocator of Private.
  NVME_CONTROLLER_PRIVATE_DATA        Private;
  EFI_EVENT                           ExitEvent;
  EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL     *Root;
  UINT64                              Config;
  UINT64                              Bar;
  UINT32                              Id;
  BOOLEAN                             Attempted;
} ORION_NVME_CONTROLLER;

VOID
OrionNvmeArmHandoff (
  IN NVME_CONTROLLER_PRIVATE_DATA  *Private
  );

EFI_STATUS
OrionNvmeDisarmHandoff (
  IN NVME_CONTROLLER_PRIVATE_DATA  *Private
  );
#endif
