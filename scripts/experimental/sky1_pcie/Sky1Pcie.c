/** @file
  Pure region planning and a protocol-backed port transfer. No register access.
  See README.md for the hardware assumptions and sources of register fields.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include "Sky1Pcie.h"
#include <Library/BaseMemoryLib.h>
#include <Library/PlatformPcieLib.h>

typedef struct {
  UINT32    Bus;
  UINT64    Low;
  UINT64    LowSize;
  UINT64    High;
  UINT64    HighSize;
} SKY1_ROOT;

#define ROOT(N, Bus)  { Bus, PCI_HB0RB##N##_MEM_BASE, PCI_HB0RB##N##_MEM_SIZE, \
                       PCI_HB0RB##N##_MEM_ABOVE_4G_BASE, PCI_HB0RB##N##_MEM_ABOVE_4G_SIZE }

STATIC CONST SKY1_ROOT  mRoots[] = {
  ROOT (0, 0xC0), ROOT (1, 0x90), ROOT (2, 0x60), ROOT (3, 0x30), ROOT (4, 0x00)
};

// Both address fields encode log2(size) - 1 for naturally aligned matches.
STATIC
UINT32
SizeField (
  IN UINT64  Size
  )
{
  UINT32  Field;

  for (Field = 0; Size > 2; Size >>= 1) {
    Field++;
  }

  return Field;
}

STATIC
BOOLEAN
MatchesVendor (
  IN CONST SKY1_ROOT    *Port,
  IN CONST SKY1_REGION  Original[4]
  )
{
  CONST UINT32  Requester = Port->Bus << 24;
  CONST UINT32  Config    = 0x20000000 + (Port->Bus << 20) + ((Port->Bus == 0xC0) ? 25 : 24);

  // The vendor uses wider PCI passthrough fields than the CPU match widths.
  CONST SKY1_REGION  Slots[4] = {
    { Config, 0, 0x05010000, Requester, 0x1B, 0, 0x06000000 },
    { Config, 0, 0x04010000, Requester + BIT24, 0x10001B, 0, 0x06000000 },
    { (UINT32)Port->Low | SizeField (Port->LowSize), 0, 0, Requester, 0x1F, 0, 0x06000000 },
    { SizeField (Port->HighSize), (UINT32)(Port->High >> 32), 0, Requester, 0x3F, 0, 0x06000000 }
  };

  return CompareMem (Original, Slots, sizeof (Slots)) == 0;
}

STATIC
BOOLEAN
TakeSlot (
  IN OUT SKY1_PLAN  *Plan,
  IN OUT UINT32     *Available,
  IN     UINT64     Cpu,
  IN     UINT64     Pci,
  IN     UINT64     Size,
  IN     UINT32     Type
  )
{
  UINTN        Index;
  UINT32       Field;
  SKY1_REGION  *Region;

  if (*Available == 0) {
    return FALSE;
  }

  for (Index = 0; ((*Available >> Index) & 1U) == 0; Index++) {
  }

  *Available        &= ~(1U << Index);
  Plan->Changed     |= 1U << Index;
  Field              = SizeField (Size);
  Region             = &Plan->Regions[Index];
  Region->CpuLo      = (UINT32)Cpu | Field;
  Region->CpuHi      = (UINT32)(Cpu >> 32);
  Region->Descriptor = Type << 24;
  Region->Requester  = Plan->Regions[0].Requester;
  Region->PciLo      = (Type == 0x10) ? 0 : (UINT32)Pci | Field;
  Region->PciHi      = (UINT32)(Pci >> 32);
  Region->Control    = 0x06000000; // Supply root bus and device/function zero
  return TRUE;
}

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
  )
{
  CONST SKY1_ROOT           *Port;
  SKY1_PLAN                 Next;
  PCI_ROOT_BRIDGE_APERTURE  *Mem;
  UINT64                    Base;
  UINT64                    Offset;
  UINT64                    Cpu;
  UINT64                    Size;

  if (Plan == NULL) {
    return EFI_INVALID_PARAMETER;
  }

  ZeroMem (Plan, sizeof (*Plan));
  Plan->Io.Base         = MAX_UINT64;
  Plan->Mem.Base        = MAX_UINT64;
  Plan->MemAbove4G.Base = MAX_UINT64;
  if ((Root >= ARRAY_SIZE (mRoots)) || (Original == NULL) || ((FreeSlots & 0xFU) != 0) ||
      ((UINT32)Target > Sky1IoIdentity) || (Reserve < (Message ? SIZE_2MB : SIZE_1MB)) ||
      ((Reserve & (Reserve - 1)) != 0))
  {
    return EFI_INVALID_PARAMETER;
  }

  Port = &mRoots[Root];
  if (!MatchesVendor (Port, Original) || (Above4G && (Target == Sky1IoIdentity))) {
    return EFI_UNSUPPORTED;
  }

  ZeroMem (&Next, sizeof (Next));
  CopyMem (Next.Regions, Original, 4 * sizeof (*Original));
  Next.Mem.Base         = Port->Low;
  Next.Mem.Limit        = Port->Low + Port->LowSize - 1;
  Next.MemAbove4G.Base  = Port->High;
  Next.MemAbove4G.Limit = Port->High + Port->HighSize - 1;
  Mem                   = Above4G ? &Next.MemAbove4G : &Next.Mem;
  Base                  = Mem->Base;
  if (Reserve >= Mem->Limit - Base + 1) {
    return EFI_INVALID_PARAMETER;
  }

  // Replace exactly one original memory match. Keep both config slots and
  // the other memory match intact. No dependence on overlap precedence.
  FreeSlots          |= Above4G ? BIT3 : BIT2;
  Mem->Base          += Reserve;
  Cpu                 = Base + (Message ? SIZE_1MB : 0);
  Size                = (Target == Sky1Io16) ? SIZE_64KB : SIZE_1MB;
  Next.Io.Base        = (Target == Sky1IoIdentity) ? Cpu : 0;
  Next.Io.Limit       = Next.Io.Base + Size - 1;
  Next.Io.Translation = Next.Io.Base - Cpu; // UEFI device minus host, modulo 2^64
  if (!TakeSlot (&Next, &FreeSlots, Cpu, Next.Io.Base, Size, 2) ||
      (Message && !TakeSlot (&Next, &FreeSlots, Base, 0, SIZE_128KB, 0x10)))
  {
    return EFI_OUT_OF_RESOURCES;
  }

  // At each offset k, [base+k, base+2k) is the largest naturally aligned
  // exact match. A rounded-up single match would cover the prefix as well.
  for (Offset = Reserve; Offset <= Mem->Limit - Base; Offset <<= 1) {
    if (!TakeSlot (&Next, &FreeSlots, Base + Offset, Base + Offset, Offset, 0)) {
      return EFI_OUT_OF_RESOURCES;
    }
  }

  *Plan = Next;
  return EFI_SUCCESS;
}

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
  )
{
  EFI_CPU_IO_PROTOCOL_IO_MEM      Transfer;
  CONST PCI_ROOT_BRIDGE_APERTURE  *Io;
  CONST SKY1_REGION               *Route;
  UINT64                          Cpu;
  UINT64                          Span;
  UINTN                           Index;
  UINTN                           Size;
  UINTN                           Ports;
  UINTN                           Elements;

  if ((Plan == NULL) || (Current == NULL) || (CpuIo == NULL) || (Buffer == NULL) ||
      ((UINT32)Width >= EfiPciWidthMaximum) || ((Width & 3) == EfiPciWidthUint64))
  {
    return EFI_INVALID_PARAMETER;
  }

  Transfer = Write ? CpuIo->Mem.Write : CpuIo->Mem.Read;
  if ((Transfer == NULL) || (Plan->Changed == 0) || (RootBus != (Plan->Regions[0].Requester >> 24))) {
    return EFI_UNSUPPORTED;
  }

  for (Index = 0; Index < ARRAY_SIZE (Plan->Regions); Index++) {
    if ((((Plan->Changed | 0xFU) >> Index) & 1U) &&
        (CompareMem (&Current[Index], &Plan->Regions[Index], sizeof (*Current)) != 0))
    {
      return EFI_DEVICE_ERROR;
    }
  }

  Io    = &Plan->Io;
  Route = &Current[(Plan->Changed & BIT2) ? 2 : 3];
  Cpu   = Io->Base - Io->Translation;
  Span  = Io->Limit - Io->Base + 1;
  if ((Io->Base > Io->Limit) || (Io->Limit > MAX_UINT32) ||
      ((Span != SIZE_64KB) && (Span != SIZE_1MB)) ||
      (((Io->Base | Cpu) & (Span - 1)) != 0) ||
      (Route->Descriptor != (2U << 24)) || (Route->Requester != (RootBus << 24)) ||
      (Route->PciHi != 0) || (Route->PciLo != (Io->Base | SizeField (Span))) ||
      (Route->CpuLo != ((UINT32)Cpu | SizeField (Span))) || (Route->CpuHi != (Cpu >> 32)))
  {
    return EFI_DEVICE_ERROR;
  }

  Size     = 1U << (Width & 3);
  Ports    = ((Width >= EfiPciWidthFifoUint8) && (Width < EfiPciWidthFillUint8)) ? 1 : Count;
  Elements = (Width >= EfiPciWidthFillUint8) ? 1 : Count;
  if ((Address < Io->Base) || (Address > Io->Limit) ||
      (((Address | (UINTN)Buffer) & (Size - 1)) != 0) ||
      (Ports > (Io->Limit - Address + 1) / Size) ||
      (Elements > (MAX_UINTN - (UINTN)Buffer + 1) / Size))
  {
    return EFI_UNSUPPORTED;
  }

  if (Count == 0) {
    return EFI_SUCCESS;
  }

  // CPU Mem uses the exact physical aperture. CPU Io would add the global
  // PcdPciIoTranslation and rejects host addresses above 0xffff.
  return Transfer (CpuIo, (EFI_CPU_IO_PROTOCOL_WIDTH)Width, Address - Io->Translation, Count, Buffer);
}
