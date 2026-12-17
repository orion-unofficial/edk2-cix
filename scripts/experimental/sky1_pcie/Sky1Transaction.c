/** @file
  Ordered, reversible HPA changes using a supplied backend. No MMIO primitives.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include "Sky1Transaction.h"
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/PlatformPcieLib.h>

STATIC CONST UINT64  mBase[] = {
  PCI_HB0RB0_PCI_BASE, PCI_HB0RB1_PCI_BASE, PCI_HB0RB2_PCI_BASE,
  PCI_HB0RB3_PCI_BASE, PCI_HB0RB4_PCI_BASE
};

// Sky1 offsets are relative to the port's register bank, not its ECAM.
#define LINK_STATUS       0x1420U
#define BAR_CONFIG        0x4C14U
#define VENDOR_CONFIG     0x00344918U
#define IO_WINDOW_ENABLE  BIT22
#define IO_WINDOW_32      BIT23
#define OB_WORD(S, W)     (0xA000U + (S) * 0x80U + (W) * sizeof (UINT32))

STATIC_ASSERT (sizeof (SKY1_REGION) == 7 * sizeof (UINT32), "Expected seven HPA words");

STATIC
EFI_STATUS
Check (
  IN SKY1_TRANSACTION  *T,
  IN SKY1_OPERATION    Op
  )
{
  SKY1_BACKEND  *B = &T->Backend;

  if (B->Authorize (B, Op, (Op == Sky1Inspect) ? NULL : &T->Plan) != EFI_SUCCESS) {
    return EFI_ACCESS_DENIED;
  }

  return EFI_SUCCESS;
}

STATIC
UINT32
BarConfig (
  IN SKY1_TRANSACTION  *T
  )
{
  return VENDOR_CONFIG | IO_WINDOW_ENABLE | ((T->Backend.ForwardBits == 32) ? IO_WINDOW_32 : 0);
}

// Check all implemented slots, including untouched entries. The retained DXEs
// write and read twelve words per slot. Offsets 0x1c..0x2c have no established
// writable meaning here. Require zero and never write them.
STATIC
EFI_STATUS
Snapshot (
  IN  SKY1_TRANSACTION  *T,
  IN  SKY1_OPERATION    Op,
  IN  UINT32            ExpectedConfig,
  OUT SKY1_REGION       Current[32]
  )
{
  SKY1_BACKEND  *B = &T->Backend;
  UINT64        Base = mBase[B->Root];
  UINT32        Word[12];
  UINT32        Value;
  UINTN         Slot;
  UINTN         I;

  if (Check (T, Op) != EFI_SUCCESS) {
    return EFI_ACCESS_DENIED;
  }

  if ((B->Read32 (B->Context, Base + LINK_STATUS, &Value) != EFI_SUCCESS) || !(Value & BIT0)) {
    return EFI_NOT_READY;
  }

  if ((B->Read32 (B->Context, Base + BAR_CONFIG, &Value) != EFI_SUCCESS) ||
      (Value != ExpectedConfig))
  {
    return EFI_DEVICE_ERROR;
  }

  ZeroMem (Current, 32 * sizeof (*Current));
  for (Slot = 0; Slot < 32; Slot++) {
    if (!(B->Implemented & (1U << Slot))) {
      continue;
    }

    for (I = 0; I < ARRAY_SIZE (Word); I++) {
      if ((B->Read32 (B->Context, Base + OB_WORD (Slot, I), &Word[I]) != EFI_SUCCESS) ||
          ((I >= 7) && (Word[I] != 0)))
      {
        return EFI_DEVICE_ERROR;
      }
    }

    CopyMem (&Current[Slot], Word, sizeof (*Current));
  }

  return Check (T, Op);
}

STATIC
EFI_STATUS
WriteVerified (
  IN SKY1_TRANSACTION  *T,
  IN SKY1_OPERATION    Op,
  IN UINTN             Offset,
  IN UINT32            Value
  )
{
  SKY1_BACKEND  *B = &T->Backend;
  UINT64        Address = mBase[B->Root] + Offset;
  UINT32        Readback;
  EFI_STATUS    Status;

  if (Check (T, Op) != EFI_SUCCESS) {
    return EFI_ACCESS_DENIED;
  }

  if (Op == Sky1Program) {
    if (Offset == BAR_CONFIG) {
      T->BarConfigWritten = TRUE;
    } else {
      T->Written[(Offset - OB_WORD (0, 0)) / 0x80] |= (UINT8)(1U << ((Offset % 0x80) / sizeof (UINT32)));
    }
  }

  // A reported failure can still have reached the device. Drain first.
  Status = B->Write32 (B->Context, Address, Value);
  if ((B->Drain (B->Context) != EFI_SUCCESS) || (Check (T, Op) != EFI_SUCCESS)) {
    // No further writes, even for rollback, with an outstanding write or
    // after losing ownership of the controller.
    return EFI_ABORTED;
  }

  if ((B->Read32 (B->Context, Address, &Readback) != EFI_SUCCESS) ||
      (Readback != Value) || (Status != EFI_SUCCESS))
  {
    return EFI_DEVICE_ERROR;
  }

  return EFI_SUCCESS;
}

// Only roll back the words we attempted. Clear the type 1 enable first,
// then retire additional slots before restoring the original wide match.
STATIC
EFI_STATUS
Restore (
  IN OUT SKY1_TRANSACTION  *T
  )
{
  SKY1_REGION  Current[32];
  UINT32       Word[7];
  UINTN        Slot;
  UINTN        I;

  T->State = Sky1RecoveryRequired;
  if (T->BarConfigWritten &&
      (WriteVerified (T, Sky1Restore, BAR_CONFIG, VENDOR_CONFIG) != EFI_SUCCESS))
  {
    return EFI_ABORTED;
  }

  for (Slot = 32; Slot-- > 2; ) {
    if (T->Written[Slot] == 0) {
      continue;
    }

    ZeroMem (Word, sizeof (Word));
    if (Slot < 4) {
      CopyMem (Word, &T->Original[Slot], sizeof (Word));
    }

    for (I = 7; I-- > 0; ) {
      if ((T->Written[Slot] & (1U << I)) &&
          (WriteVerified (T, Sky1Restore, OB_WORD (Slot, I), Word[I]) != EFI_SUCCESS))
      {
        return EFI_ABORTED;
      }
    }
  }

  if ((Snapshot (T, Sky1Restore, VENDOR_CONFIG, Current) != EFI_SUCCESS) ||
      (CompareMem (Current, T->Original, sizeof (T->Original)) != 0) ||
      !IsZeroBuffer (&Current[4], sizeof (Current) - sizeof (T->Original)))
  {
    return EFI_ABORTED;
  }

  T->State = Sky1Restored;
  return EFI_SUCCESS;
}

EFI_STATUS
Sky1ConfigureRoot (
  IN OUT SKY1_TRANSACTION  *Transaction,
  IN CONST SKY1_BACKEND    *Backend,
  IN BOOLEAN               Above4G,
  IN UINT64                Reserve,
  IN BOOLEAN               Message,
  IN SKY1_IO_TARGET        Target
  )
{
  SKY1_TRANSACTION  *T = Transaction;
  SKY1_REGION       Current[32];
  UINT32            Old[7];
  UINT32            New[7];
  UINTN             Slot;
  UINTN             I;
  EFI_STATUS        Status;

  if ((T == NULL) || (Backend == NULL) || (Backend->Root >= ARRAY_SIZE (mBase))) {
    return EFI_INVALID_PARAMETER;
  }

  if (T->State != Sky1Untouched) {
    return EFI_ALREADY_STARTED;
  }

  if ((Backend->Generation == 0) || ((Backend->Implemented & 15U) != 15U) ||
      ((Backend->ForwardBits != 32) && ((Backend->ForwardBits != 16) || (Target != Sky1Io16))) ||
      (Backend->Authorize == NULL) || (Backend->Read32 == NULL) || (Backend->Write32 == NULL) ||
      (Backend->Drain == NULL) || (Backend->CpuIo == NULL) ||
      (Backend->CpuIo->Mem.Read == NULL) || (Backend->CpuIo->Mem.Write == NULL))
  {
    return EFI_UNSUPPORTED;
  }

  T->Backend = *Backend;
  T->BarConfigWritten = FALSE;
  ZeroMem (T->Written, sizeof (T->Written));
  Status = Snapshot (T, Sky1Inspect, VENDOR_CONFIG, Current);
  if (Status != EFI_SUCCESS) {
    return Status;
  }

  if (!IsZeroBuffer (&Current[4], sizeof (Current) - sizeof (T->Original))) {
    return EFI_UNSUPPORTED;
  }

  CopyMem (T->Original, Current, sizeof (T->Original));
  Status = Sky1PlanOutbound (Backend->Root, Current, Backend->Implemented & ~15U,
                             Above4G, Reserve, Message, Target, &T->Plan);
  if (Status != EFI_SUCCESS) {
    return Status;
  }

  if ((Check (T, Sky1Program) != EFI_SUCCESS) || (Check (T, Sky1Restore) != EFI_SUCCESS)) {
    return EFI_ACCESS_DENIED;
  }

  // The old memory match is shrunk first. The control word supplies
  // requester fields and is not treated as a region enable bit.
  T->State = Sky1RecoveryRequired;
  for (Slot = 2; Slot < 32; Slot++) {
    if (!(T->Plan.Changed & (1U << Slot))) {
      continue;
    }

    CopyMem (Old, &Current[Slot], sizeof (Old));
    CopyMem (New, &T->Plan.Regions[Slot], sizeof (New));
    for (I = 0; I < ARRAY_SIZE (New); I++) {
      if (New[I] == Old[I]) {
        continue;
      }

      Status = WriteVerified (T, Sky1Program, OB_WORD (Slot, I), New[I]);
      if (Status != EFI_SUCCESS) {
        return ((Status != EFI_ABORTED) && (Restore (T) == EFI_SUCCESS)) ? Status : EFI_ABORTED;
      }
    }
  }

  Status = WriteVerified (T, Sky1Program, BAR_CONFIG, BarConfig (T));
  if (Status == EFI_ABORTED) {
    return Status;
  }

  if ((Status != EFI_SUCCESS) || (Snapshot (T, Sky1Program, BarConfig (T), Current) != EFI_SUCCESS) ||
      (CompareMem (Current, T->Plan.Regions, sizeof (Current)) != 0))
  {
    return (Restore (T) == EFI_SUCCESS) ? EFI_DEVICE_ERROR : EFI_ABORTED;
  }

  T->State = Sky1Ready;
  return EFI_SUCCESS;
}

STATIC
EFI_STATUS
Verify (
  IN OUT SKY1_TRANSACTION  *T,
  IN SKY1_OPERATION        Op,
  OUT SKY1_REGION          Current[32]
  )
{
  if ((T == NULL) || (T->State != Sky1Ready)) {
    return EFI_NOT_READY;
  }

  if ((Snapshot (T, Op, BarConfig (T), Current) != EFI_SUCCESS) ||
      (CompareMem (Current, T->Plan.Regions, sizeof (T->Plan.Regions)) != 0))
  {
    // Never replay stale state over a reset or a new controller owner.
    T->State = Sky1RecoveryRequired;
    return EFI_DEVICE_ERROR;
  }

  return EFI_SUCCESS;
}

EFI_STATUS
Sky1RestoreRoot (
  IN OUT SKY1_TRANSACTION  *Transaction
  )
{
  SKY1_REGION  Current[32];
  EFI_STATUS   Status;

  Status = Verify (Transaction, Sky1Restore, Current);
  return (Status == EFI_SUCCESS) ? Restore (Transaction) : Status;
}

EFI_STATUS
Sky1PrepareRoot (
  IN OUT SKY1_TRANSACTION  *Transaction,
  IN OUT PCI_ROOT_BRIDGE   *Candidate
  )
{
  SKY1_REGION  Current[32];
  EFI_STATUS   Status;
  UINT64       BusCount;

  if (Candidate == NULL) {
    return EFI_INVALID_PARAMETER;
  }

  Status = Verify (Transaction, Sky1Prepare, Current);
  if (Status != EFI_SUCCESS) {
    return Status;
  }

  // MatchesVendor established the original ECAM size. Each bus uses 1 MiB.
  BusCount = (2ULL << (Current[0].CpuLo & 63)) / SIZE_1MB;
  if ((Candidate->Segment != 0) || Candidate->ResourceAssigned ||
      (Candidate->Bus.Base != (Current[0].Requester >> 24)) ||
      (Candidate->Bus.Limit != Candidate->Bus.Base + BusCount - 1) || Candidate->Bus.Translation ||
      (Candidate->Io.Base <= Candidate->Io.Limit) ||
      (Candidate->PMem.Base <= Candidate->PMem.Limit) ||
      (Candidate->PMemAbove4G.Base <= Candidate->PMemAbove4G.Limit) ||
      (Candidate->Mem.Base != (Transaction->Original[2].CpuLo & ~255U)) ||
      (Candidate->MemAbove4G.Base != ((UINT64)Transaction->Original[3].CpuHi << 32)) ||
      (Candidate->Mem.Limit != Transaction->Plan.Mem.Limit) ||
      (Candidate->MemAbove4G.Limit != Transaction->Plan.MemAbove4G.Limit) ||
      Candidate->Mem.Translation || Candidate->MemAbove4G.Translation)
  {
    return EFI_UNSUPPORTED;
  }

  Candidate->Mem = Transaction->Plan.Mem;
  Candidate->MemAbove4G = Transaction->Plan.MemAbove4G;
  Candidate->Io = Transaction->Plan.Io;
  return EFI_SUCCESS;
}

// Check the allocator's ownership against both sides of the bridge before
// permitting a port transaction. Configuration reads only, never BAR probes.
STATIC
EFI_STATUS
CheckEndpoint (
  IN OUT SKY1_TRANSACTION   *T,
  IN CONST SKY1_ALLOCATION  *A,
  OUT SKY1_REGION           Current[32]
  )
{
  EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL  *Io;
  EFI_STATUS                       Status;
  UINT64                           Address;
  UINT32                           Bar;
  PCI_ROOT_BRIDGE_APERTURE         Window;
  UINTN                            Bus;
  UINTN                            Last;
  UINTN                            Secondary;
  CONST SKY1_HOP                   *Hop;
  UINTN                            Index;
  union {
    UINT32        Words[16];
    PCI_TYPE01    Port;
  } Rp;
  union {
    UINT32        Words[16];
    PCI_TYPE00    Endpoint;
  } Ep;

  if ((A == NULL) || (A->RootIo == NULL) || (A->Device > 31) || (A->Function > 7) ||
      (A->Bar >= PCI_MAX_BAR) || ((A->HopCount != 0) && (A->Hops == NULL)))
  {
    return EFI_INVALID_PARAMETER;
  }

  Io = A->RootIo;
  if ((Io->SegmentNumber != 0) || (Io->Pci.Read == NULL)) {
    return EFI_UNSUPPORTED;
  }

  Status = Verify (T, Sky1Use, Current);
  if (Status != EFI_SUCCESS) {
    return Status;
  }

  Bus  = A->RootBus;
  Last = Bus + (2ULL << (Current[0].CpuLo & 63)) / SIZE_1MB - 1;
  if ((Bus != (T->Original[0].Requester >> 24)) || (Last > MAX_UINT8) ||
      (A->HopCount >= Last - Bus) || (T->Plan.Changed == 0))
  {
    return EFI_UNSUPPORTED;
  }

  Window = T->Plan.Io;
  for (Index = 0; Index <= A->HopCount; Index++) {
    if (Index == 0) {
      Address   = EFI_PCI_ADDRESS (Bus, 0, 0, 0);
      Secondary = Bus + 1;
    } else {
      Hop = &A->Hops[Index - 1];
      if ((Hop->Device > 31) || (Hop->Function > 7) ||
          (Hop->SecondaryBus <= Bus) || (Hop->SecondaryBus > Last))
      {
        return EFI_UNSUPPORTED;
      }

      Address   = EFI_PCI_ADDRESS (Bus, Hop->Device, Hop->Function, 0);
      Secondary = Hop->SecondaryBus;
    }

    if ((Io->Pci.Read (Io, EfiPciWidthUint32, Address, ARRAY_SIZE (Rp.Words), Rp.Words) != EFI_SUCCESS) ||
        (Rp.Port.Hdr.VendorId == 0) || (Rp.Port.Hdr.VendorId == MAX_UINT16) ||
        (Rp.Port.Bridge.PrimaryBus != Bus) || (Rp.Port.Bridge.SecondaryBus != Secondary) ||
        (Rp.Port.Bridge.SubordinateBus < Secondary) || (Rp.Port.Bridge.SubordinateBus > Last) ||
        ((Index == 0) && ((Rp.Port.Bridge.IoBase & 1) != (T->Backend.ForwardBits == 32))))
    {
      return EFI_DEVICE_ERROR;
    }

    Status = Sky1NarrowIoWindow (&Window, &Rp.Port);
    if (Status != EFI_SUCCESS) {
      return Status;
    }

    if (Check (T, Sky1Use) != EFI_SUCCESS) {
      T->State = Sky1RecoveryRequired;
      return EFI_ACCESS_DENIED;
    }

    Bus  = Secondary;
    Last = Rp.Port.Bridge.SubordinateBus;
  }

  Address = EFI_PCI_ADDRESS (Bus, A->Device, A->Function, 0);
  if ((Io->Pci.Read (Io, EfiPciWidthUint32, Address, ARRAY_SIZE (Ep.Words), Ep.Words) != EFI_SUCCESS) ||
      (Ep.Endpoint.Hdr.VendorId == 0) || (Ep.Endpoint.Hdr.VendorId == MAX_UINT16) ||
      ((Ep.Endpoint.Hdr.HeaderType & 0x7F) != 0))
  {
    return EFI_DEVICE_ERROR;
  }

  // An odd high DWORD of a 64-bit memory BAR is not an I/O resource.
  for (Index = 0; Index < A->Bar; Index++) {
    if ((Ep.Endpoint.Device.Bar[Index] & 7U) == 4U) {
      Index++;
    }
  }

  if (Index != A->Bar) {
    return EFI_UNSUPPORTED;
  }

  Bar = Ep.Endpoint.Device.Bar[A->Bar];
  if ((Bar & ~3U) != A->Assigned) {
    return EFI_DEVICE_ERROR;
  }

  if (Check (T, Sky1Use) != EFI_SUCCESS) {
    T->State = Sky1RecoveryRequired;
    return EFI_ACCESS_DENIED;
  }

  return Sky1CheckIoBar (&Window, Ep.Endpoint.Hdr.Command, Bar, A->Length);
}

EFI_STATUS
Sky1DescribeRoot (
  IN OUT SKY1_TRANSACTION   *Transaction,
  IN CONST SKY1_ALLOCATION  *Allocation,
  OUT SKY1_IO_RESOURCE      *Resource
  )
{
  SKY1_REGION  Current[32];
  EFI_STATUS   Status;

  if (Resource == NULL) {
    return EFI_INVALID_PARAMETER;
  }

  ZeroMem (Resource, sizeof (*Resource));
  Status = CheckEndpoint (Transaction, Allocation, Current);
  if (Status != EFI_SUCCESS) {
    return Status;
  }

  if (Check (Transaction, Sky1Describe) != EFI_SUCCESS) {
    return EFI_ACCESS_DENIED;
  }

  return Sky1IoProducer (&Transaction->Plan, Allocation->RootBus, Current,
                         Transaction->Backend.ForwardBits, Resource);
}

EFI_STATUS
Sky1RootTransfer (
  IN OUT SKY1_TRANSACTION                       *Transaction,
  IN CONST SKY1_ALLOCATION                      *Allocation,
  IN     BOOLEAN                                Write,
  IN     EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL_WIDTH  Width,
  IN     UINT64                                 Address,
  IN     UINTN                                  Count,
  IN OUT VOID                                   *Buffer
  )
{
  SKY1_REGION  Current[32];
  EFI_STATUS   Status;
  UINTN        Size;
  UINTN        Ports;
  UINT64       Offset;

  if ((Buffer == NULL) || ((UINT32)Width >= EfiPciWidthMaximum) || ((Width & 3) == EfiPciWidthUint64)) {
    return EFI_INVALID_PARAMETER;
  }

  Status = CheckEndpoint (Transaction, Allocation, Current);
  if (Status != EFI_SUCCESS) {
    return Status;
  }

  Size   = 1U << (Width & 3);
  Ports  = ((Width >= EfiPciWidthFifoUint8) && (Width < EfiPciWidthFillUint8)) ? 1 : Count;
  Offset = Address - Allocation->Assigned;
  if ((Offset >= Allocation->Length) || (Ports > (Allocation->Length - Offset) / Size)) {
    return EFI_UNSUPPORTED;
  }

  return Sky1PortTransfer (&Transaction->Plan, Allocation->RootBus, Current, Transaction->Backend.CpuIo,
                           Write, Width, Address, Count, Buffer);
}
