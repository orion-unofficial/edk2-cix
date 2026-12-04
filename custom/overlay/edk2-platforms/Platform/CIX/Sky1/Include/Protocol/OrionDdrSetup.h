/** @file
  Internal DXE interface between Orion Setup and the SPI configuration updater.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#ifndef ORION_DDR_SETUP_H_
#define ORION_DDR_SETUP_H_

#include <Uefi.h>

#define ORION_DDR_BSET_SIZE  0x2d

typedef struct {
  UINT32    Address;
  UINT32    Length;
  UINT16    BlockOffset;
  UINT8     Bset[ORION_DDR_BSET_SIZE];
} ORION_DDR_SNAPSHOT;

typedef enum {
  OrionDdrUnchanged,      // No attempt, or the complete previous sector was read back.
  OrionDdrVerifiedNew,    // The complete requested sector was read back.
  OrionDdrIndeterminate  // Neither sector could be verified after the attempt.
} ORION_DDR_WRITE_STATE;

// The buffer is the current release's typed PlatformSetupVar. Load replaces
// only DDR fields in the caller's copy, without changing either persistent store.
typedef EFI_STATUS (EFIAPI *ORION_DDR_LOAD)(
  IN OUT VOID                *Setup,
  IN     UINTN               SetupSize,
  OUT    ORION_DDR_SNAPSHOT  *Snapshot
  );

// Store compares against the validated Load snapshot. On error the caller must
// leave PlatformSetupVar alone. An indeterminate result inhibits later writes.
typedef EFI_STATUS (EFIAPI *ORION_DDR_STORE)(
  IN  CONST VOID                *Setup,
  IN  UINTN                     SetupSize,
  IN  CONST ORION_DDR_SNAPSHOT  *Snapshot,
  OUT ORION_DDR_WRITE_STATE     *State
  );

typedef struct {
  ORION_DDR_LOAD     Load;
  ORION_DDR_STORE    Store;
} ORION_DDR_SETUP_PROTOCOL;

extern EFI_GUID  gOrionDdrSetupProtocolGuid;

#endif
