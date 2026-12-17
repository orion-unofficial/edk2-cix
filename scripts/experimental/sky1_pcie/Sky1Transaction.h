/** @file
  Backend contract for an isolated Sky1 root. There is no live backend.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#pragma once

#include "Sky1Pcie.h"

typedef enum {
  Sky1Inspect,   // Authorized, side-effect-free access to this specific register set
  Sky1Program,   // Exclusive, traffic drained, before GCD/PCI enumeration
  Sky1Prepare,   // Complete pre-enumeration root, allocator and translation contract
  Sky1Use,       // Same generation, confirmed fabric route and device memory attributes
  Sky1Describe,  // Transaction and OS handoff contract independently qualified
  Sky1Restore    // Exclusive again, no published resources or live consumers
} SKY1_OPERATION;

// The backend must hold the root and its generation stable across the entire
// call, including CpuIo. Reset, loss of power or transfer of ownership ends
// that generation. Authorize must reject unknown facts. In particular:
//
// - Implemented is the complete verified bitmap, never a probe range. All
//   spare slots must be independently known idle and restorable as zeros.
// - Both directions of the exact transition must be safe under quiescence.
//   The seven documented words must support ordered access and readback.
// - The planned match widths, CPU device mapping, fabric and transaction
//   types must be supported. No unmodelled aliases or competing matches.
// - ForwardBits is independent evidence for the root port's type 1 window.
//
// Plan is NULL for inspection. Authorization must never configure hardware.
typedef struct SKY1_BACKEND SKY1_BACKEND;

struct SKY1_BACKEND {
  VOID                    *Context;
  UINTN                   Root;
  UINT64                  Generation;
  UINT32                  Implemented;
  UINTN                   ForwardBits;
  EFI_CPU_IO2_PROTOCOL    *CpuIo;
  EFI_STATUS (EFIAPI *Authorize)(CONST SKY1_BACKEND *, SKY1_OPERATION, CONST SKY1_PLAN *);
  EFI_STATUS (EFIAPI *Read32)(VOID *, UINT64, UINT32 *);
  EFI_STATUS (EFIAPI *Write32)(VOID *, UINT64, UINT32);
  EFI_STATUS (EFIAPI *Drain)(VOID *);
};

typedef enum {
  Sky1Untouched,         // Zero-initialize a fresh transaction
  Sky1Ready,             // Complete image verified, subject to renewed authorization
  Sky1Restored,          // Original image verified after rollback
  Sky1RecoveryRequired   // Do not enumerate or fall back on this result
} SKY1_STATE;

// Caller-owned storage. Keep private to the root and immutable between calls.
typedef struct {
  SKY1_STATE      State;
  SKY1_BACKEND    Backend;
  SKY1_PLAN       Plan;
  SKY1_REGION     Original[4];
  UINT8           Written[32];
  BOOLEAN         BarConfigWritten;
} SKY1_TRANSACTION;

EFI_STATUS
Sky1ConfigureRoot (
  IN OUT SKY1_TRANSACTION  *Transaction,
  IN CONST SKY1_BACKEND    *Backend,
  IN BOOLEAN               Above4G,
  IN UINT64                Reserve,
  IN BOOLEAN               Message,
  IN SKY1_IO_TARGET        Target
  );

EFI_STATUS
Sky1RestoreRoot (
  IN OUT SKY1_TRANSACTION  *Transaction
  );

// Update a private, unregistered host bridge template only after a fresh
// check. No GCD registration, protocol installation or ACPI publication.
EFI_STATUS
Sky1PrepareRoot (
  IN OUT SKY1_TRANSACTION  *Transaction,
  IN OUT PCI_ROOT_BRIDGE   *Candidate
  );

// Allocator-owned downstream path, excluding the root port. Each BDF is
// on the previous bridge's secondary bus. No bus scan or sizing probes.
typedef struct {
  UINT8    Device;
  UINT8    Function;
  UINT8    SecondaryBus;
} SKY1_HOP;

typedef struct {
  EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL    *RootIo;
  UINT8                              RootBus;
  UINT8                              Device;
  UINT8                              Function;
  UINT8                              Bar;
  UINT32                             Assigned;
  UINT32                             Length;
  UINTN                              HopCount;
  CONST SKY1_HOP                     *Hops;
} SKY1_ALLOCATION;

// Build a test descriptor from a verified live image of the fake backend.
// This component has no table install protocol.
EFI_STATUS
Sky1DescribeRoot (
  IN OUT SKY1_TRANSACTION   *Transaction,
  IN CONST SKY1_ALLOCATION  *Allocation,
  OUT SKY1_IO_RESOURCE      *Resource
  );

// Address is in PCI space, before applying any UEFI translation.
EFI_STATUS
Sky1RootTransfer (
  IN OUT SKY1_TRANSACTION                       *Transaction,
  IN CONST SKY1_ALLOCATION                      *Allocation,
  IN     BOOLEAN                                Write,
  IN     EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL_WIDTH  Width,
  IN     UINT64                                 Address,
  IN     UINTN                                  Count,
  IN OUT VOID                                   *Buffer
  );
