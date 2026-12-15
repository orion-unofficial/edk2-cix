/** @file
  Offline Cadence HPA outbound plans for a firmware-owned Sky1 root.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#pragma once

#include <Uefi.h>
#include <Library/PciHostBridgeLib.h>
#include <Protocol/CpuIo2.h>
#include <Protocol/PciRootBridgeIo.h>

// Seven significant words of a retained outbound record, in offset order.
// The five-bit HPA index bounds the model. Actual slot availability is an input.
typedef struct {
  UINT32    CpuLo;
  UINT32    CpuHi;
  UINT32    Descriptor;
  UINT32    Requester;
  UINT32    PciLo;
  UINT32    PciHi;
  UINT32    Control;
} SKY1_REGION;

typedef enum {
  Sky1Io16,       // Translated 64 KiB, suitable for a 16-bit forwarding path
  Sky1Io32,       // Translated 1 MiB, requires 32-bit forwarding and BARs
  Sky1IoIdentity  // Identity 1 MiB, likewise, only within low MMIO
} SKY1_IO_TARGET;

typedef struct {
  UINT32                      Changed;
  SKY1_REGION                 Regions[32];
  PCI_ROOT_BRIDGE_APERTURE    Mem;
  PCI_ROOT_BRIDGE_APERTURE    MemAbove4G;
  PCI_ROOT_BRIDGE_APERTURE    Io;
} SKY1_PLAN;

// Original must describe the only active matches. FreeSlots is a mask of
// additional, implemented, unused slots beyond 0..3.
// Reserve is the power-of-two prefix removed from one memory aperture.
EFI_STATUS
Sky1PlanOutbound (
  IN  UINTN               Root,
  IN  CONST SKY1_REGION   Original[4],
  IN  UINT32              FreeSlots,
  IN  BOOLEAN             Above4G,
  IN  UINT64              Reserve,
  IN  BOOLEAN             Message,
  IN  SKY1_IO_TARGET      Target,
  OUT SKY1_PLAN           *Plan
  );

// Model a root bridge I/O operation against a supplied post-transition snapshot
// and CPU I/O backend. Address is PCI-side, before root bridge translation.
EFI_STATUS
Sky1PortTransfer (
  IN     CONST SKY1_PLAN                        *Plan,
  IN     UINTN                                  RootBus,
  IN     CONST SKY1_REGION                      Current[32],
  IN     EFI_CPU_IO2_PROTOCOL                   *CpuIo,
  IN     BOOLEAN                                Write,
  IN     EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL_WIDTH  Width,
  IN     UINT64                                 Address,
  IN     UINTN                                  Count,
  IN OUT VOID                                   *Buffer
  );
