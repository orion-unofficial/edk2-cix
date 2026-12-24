/** @file
  Experimental RTL8126 Simple Network Protocol driver for Orion.
  One polled queue, one outstanding TX, no interrupts and no port I/O.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/
#include <Uefi.h>
#include <Guid/EventGroup.h>
#include <IndustryStandard/Acpi.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/DevicePathLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Protocol/DriverBinding.h>
#include <Protocol/PciIo.h>
#include <Protocol/SimpleNetwork.h>
#include "RgeHw.h"

#define MTU        1500U
#define HEADER     14U
#define SLOT       2048U
#define UNICAST    EFI_SIMPLE_NETWORK_RECEIVE_UNICAST
#define BROADCAST  EFI_SIMPLE_NETWORK_RECEIVE_BROADCAST
#define ALL_MULTI  EFI_SIMPLE_NETWORK_RECEIVE_PROMISCUOUS_MULTICAST
#define FILTERS    (UNICAST | BROADCAST | ALL_MULTI)
#define BAR        2
#define MEM        EFI_PCI_IO_ATTRIBUTE_MEMORY
#define MASTER     EFI_PCI_IO_ATTRIBUTE_BUS_MASTER
#define SNP        EFI_SIMPLE_NETWORK_PROTOCOL

typedef struct {
  volatile UINT32  Command;
  UINT32           Extension;
  UINT64           Address;
} TX_DESC;

typedef struct {
  UINT64           Address;
  UINT32           Extension;
  volatile UINT32  Command;
} RX_DESC;

typedef struct {
  TX_DESC  Tx[RGE_TX_COUNT];
  RX_DESC  Rx[RGE_RX_COUNT];
  UINT8    Out[SLOT];
  UINT8    In[RGE_RX_COUNT][SLOT];
} ARENA;

STATIC_ASSERT (sizeof (TX_DESC) == 16 && sizeof (RX_DESC) == 16, "V2 descriptors");
STATIC_ASSERT (OFFSET_OF (ARENA, Rx) % RGE_ALIGN == 0, "unaligned RX");

// The OS must never reuse these pages if the final callback cannot stop
// DMA. Use complete AArch64 runtime granules. Normal Shutdown returns them.
#define PAGES  (ALIGN_VALUE (sizeof (ARENA), SIZE_64KB) / EFI_PAGE_SIZE)

typedef struct {
  SNP                       Net;
  EFI_SIMPLE_NETWORK_MODE   Mode;
  RGE_HW                    Hw;
  EFI_PCI_IO_PROTOCOL       *Pci;
  EFI_HANDLE                Child;
  EFI_DEVICE_PATH_PROTOCOL  *Path;
  EFI_EVENT                 BeforeExit;
  EFI_EVENT                 Exit;
  ARENA                     *Cpu;
  EFI_PHYSICAL_ADDRESS      Bus;
  VOID                      *Cookie;
  VOID                      *Pending;
  UINTN                     Tx;
  UINTN                     Rx;
  UINT16                    Original;
  BOOLEAN                   ChildOpen;
  BOOLEAN                   Published;
  UINT32                    Interrupts;
  BOOLEAN                   TxObserved;
  BOOLEAN                   RxObserved;
  BOOLEAN                   Aborted;
  BOOLEAN                   Mapped;
  BOOLEAN                   Armed;
  BOOLEAN                   Fault;
  BOOLEAN                   Quarantined;
  BOOLEAN                   Exiting;
#if defined (ORION_SNP_EXIT_TRACE)
  UINT8                     TraceBus;
  UINT8                     TraceStop;
#endif
} PORT;

#if defined (ORION_SNP_EXIT_TRACE)
// Private O6 UART2 experiment only. No Boot Services, output locks, timer,
// MMIO configuration, allocations or controller reads in the reporter.
// Bounds cover polling on a responding interconnect. A short record is lost.
STATIC UINT8
Disposition (PORT *P)
{
  return (P->Armed ? 1 : 0) | (P->Mapped ? 2 : 0) | (P->Cpu != NULL ? 4 : 0) |
         (P->Quarantined ? 8 : 0) | (P->Fault ? 16 : 0) | (P->Exiting ? 32 : 0);
}

STATIC VOID
TraceExit (PORT *P, UINT8 Phase, UINT8 Initial)
{
  STATIC CONST CHAR8 Hex[] = "0123456789ABCDEF";
  volatile UINT32 *Uart = (volatile UINT32 *)(UINTN)0x040D0000;
  UINT8 End = Disposition (P);
  UINT8 Record[] = {
    '@', Phase, Hex[P->TraceBus >> 4], Hex[P->TraceBus & 15],
    Hex[Initial >> 4], Hex[Initial & 15], Hex[P->TraceStop],
    Hex[End >> 4], Hex[End & 15], '.'
  };
  UINTN Index = 0;
  UINTN Budget;

  for (Budget = 16384; Budget != 0 && Index < sizeof (Record); --Budget) {
    UINT32 Flags = Uart[0x18 / 4];
    if (Flags == MAX_UINT32) {
      return;
    }
    if ((Flags & BIT5) == 0) {
      Uart[0] = Record[Index++];
    }
  }
}
#endif

STATIC EFI_GUID mPortGuid = { 0x45f015ae, 0xf32c, 0x448f, { 0xb8, 0x59, 0xf3, 0x11, 0xd4, 0xc8, 0x41, 0x5a } };

// Register on both versions so an older build also works on a newer DXE
// core. 202208 accepts the group but never signals it.
#ifndef EFI_EVENT_GROUP_BEFORE_EXIT_BOOT_SERVICES
#define EFI_EVENT_GROUP_BEFORE_EXIT_BOOT_SERVICES \
  { 0x8be0e274, 0x3970, 0x4b44, { 0x80, 0xc5, 0x1a, 0xb9, 0x50, 0x2f, 0x3b, 0xfc } }
#endif
STATIC EFI_GUID mBeforeExit = EFI_EVENT_GROUP_BEFORE_EXIT_BOOT_SERVICES;

STATIC RETURN_STATUS
ReadBar (VOID *Context, UINT32 Reg, UINT8 Width, UINT32 *Value)
{
  EFI_PCI_IO_PROTOCOL *Pci = Context;
  *Value = 0;
  return Pci->Mem.Read (Pci, Width >> 1, BAR, Reg, 1, Value);
}

STATIC RETURN_STATUS
WriteBar (VOID *Context, UINT32 Reg, UINT8 Width, UINT32 Value)
{
  EFI_PCI_IO_PROTOCOL *Pci = Context;
  return Pci->Mem.Write (Pci, Width >> 1, BAR, Reg, 1, &Value);
}

STATIC VOID
Delay (VOID *Context, UINT32 Us)
{
  gBS->Stall (Us);
}

// CIX PciIo.Attributes can mask a failed endpoint write with the result
// of a subsequent parent operation. Read the real command, never cached flags.
STATIC EFI_STATUS
Decode (PORT *P, UINT64 Flag, BOOLEAN Enable)
{
  EFI_STATUS Status;
  UINT16     Command;
  Status = P->Pci->Attributes (P->Pci, Enable ? EfiPciIoAttributeOperationEnable :
                              EfiPciIoAttributeOperationDisable, Flag, NULL);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  Status = P->Pci->Pci.Read (P->Pci, EfiPciIoWidthUint16, 4, 1, &Command);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  if (Command == MAX_UINT16 || (((Command & (Flag >> 8)) != 0) != Enable) ||
      ((Flag == MASTER) && !(Command & 2))) {
    return EFI_DEVICE_ERROR;
  }

  return EFI_SUCCESS;
}

STATIC EFI_STATUS
Quiesce (PORT *P)
{
  EFI_STATUS Stop;
  EFI_STATUS Disable;
  if (!P->Armed) {
    return EFI_SUCCESS;
  }

  Stop = RgeStop (&P->Hw);
  Disable = Decode (P, MASTER, FALSE);
#if defined (ORION_SNP_EXIT_TRACE)
  // Record the two existing results independently. Zero means unattempted.
  P->TraceStop = 4 | (EFI_ERROR (Stop) ? 0 : 1) | (EFI_ERROR (Disable) ? 0 : 2);
#endif
  if (EFI_ERROR (Stop) || EFI_ERROR (Disable)) {
    P->Fault = TRUE;
    return EFI_ERROR (Stop) ? Stop : Disable;
  }

  MemoryFence ();
  P->Armed = FALSE;
  return EFI_SUCCESS;
}

STATIC EFI_STATUS
Release (PORT *P)
{
  EFI_STATUS Status;
  if (P->Quarantined) {
    return EFI_DEVICE_ERROR;
  }

  Status = Quiesce (P);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  if (P->Mapped) {
    Status = P->Pci->Unmap (P->Pci, P->Cookie);
    if (EFI_ERROR (Status)) {
      // No proof that the implementation still owns a retryable cookie.
      P->Quarantined = TRUE;
      return Status;
    }
    P->Mapped = FALSE;
    P->Cookie = NULL;
  }

  if (P->Cpu != NULL) {
    Status = P->Pci->FreeBuffer (P->Pci, PAGES, P->Cpu);
    if (EFI_ERROR (Status)) {
      P->Quarantined = TRUE;
      return Status;
    }
    P->Cpu = NULL;
  }

  P->Fault = FALSE;
  return EFI_SUCCESS;
}

STATIC EFI_STATUS
Reserve (PORT *P)
{
  EFI_STATUS Status;
  UINTN      Size = PAGES * EFI_PAGE_SIZE;
  VOID       *Cookie = NULL;
  VOID       *Cpu = NULL;

  Status = P->Pci->AllocateBuffer (P->Pci, AllocateAnyPages, EfiRuntimeServicesData, PAGES, &Cpu, 0);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  P->Cpu = Cpu;
  Status = P->Pci->Map (P->Pci, EfiPciIoOperationBusMasterCommonBuffer,
                        Cpu, &Size, &P->Bus, &Cookie);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  // Match every successful Map, regardless of the opaque token value.
  P->Mapped = TRUE;
  P->Cookie = Cookie;
  if (Size != PAGES * EFI_PAGE_SIZE || P->Bus > MAX_UINT64 - Size ||
      ((P->Bus | (UINTN)Cpu) & (RGE_ALIGN - 1)) != 0) {
    return EFI_UNSUPPORTED;
  }
  return EFI_SUCCESS;
}

STATIC VOID
ArmRx (PORT *P, UINTN Index)
{
  RX_DESC *Desc = &P->Cpu->Rx[Index];
  // V2 overwrites the address with RSS metadata on receive.
  Desc->Address = P->Bus + OFFSET_OF (ARENA, In) + Index * SLOT;
  Desc->Extension = 0;
  MemoryFence ();
  Desc->Command = RGE_OWN | SLOT | (Index == RGE_RX_COUNT - 1 ? RGE_EOR : 0);
  MemoryFence ();
}

STATIC EFI_STATUS
Filters (PORT *P, UINT32 Mask)
{
  EFI_STATUS Status;
  Status = RgeFilters (&P->Hw, (Mask & UNICAST) != 0, (Mask & BROADCAST) != 0,
                       (Mask & ALL_MULTI) != 0);
  if (!EFI_ERROR (Status)) {
    P->Mode.ReceiveFilterSetting = Mask;
  } else {
    P->Fault = TRUE;
  }
  return Status;
}

STATIC EFI_STATUS
Configure (PORT *P, UINT32 Mask)
{
  EFI_STATUS Status;
  UINTN I;

  P->Interrupts = 0;
  P->RxObserved = FALSE;
  P->TxObserved = FALSE;
  P->Aborted = P->Pending != NULL;
  P->Tx = P->Rx = 0;
  for (I = 0; I < RGE_TX_COUNT; I++) {
    P->Cpu->Tx[I].Address = P->Bus + OFFSET_OF (ARENA, Out);
    P->Cpu->Tx[I].Extension = 0;
    P->Cpu->Tx[I].Command = (I == RGE_TX_COUNT - 1) ? RGE_EOR : 0;
  }
  for (I = 0; I < RGE_RX_COUNT; I++) {
    ArmRx (P, I);
  }

  // From this point even a partially completed initialisation must
  // execute the full stop sequence before recycling any descriptor.
  P->Armed = TRUE;
  Status = RgeInit (&P->Hw, P->Bus, P->Bus + OFFSET_OF (ARENA, Rx), P->Mode.CurrentAddress.Addr);
  if (!EFI_ERROR (Status)) {
    Status = Decode (P, MASTER, TRUE);
  }
  if (!EFI_ERROR (Status)) {
    Status = RgeStart (&P->Hw);
  }
  if (!EFI_ERROR (Status)) {
    Status = Filters (P, Mask);
  }
  if (!EFI_ERROR (Status)) {
    Status = RgeLink (&P->Hw, &P->Mode.MediaPresent);
  }
  P->Fault = EFI_ERROR (Status);
  return Status;
}

// Serialize against MNP callbacks and WaitForPacket. No service here waits
// for an event at a lower TPL. The hardware polls have finite iteration limits.
STATIC EFI_STATUS
Enter (SNP *This, PORT **Port, EFI_TPL *Old, BOOLEAN Ready)
{
  PORT *P;
  if (This == NULL) {
    return EFI_INVALID_PARAMETER;
  }
  P = (PORT *)This;
  *Old = gBS->RaiseTPL (TPL_NOTIFY);
  if (P->Exiting || P->Quarantined || (Ready && P->Fault)) {
    gBS->RestoreTPL (*Old);
    return EFI_DEVICE_ERROR;
  }
  if (Ready && P->Mode.State != EfiSimpleNetworkInitialized) {
    gBS->RestoreTPL (*Old);
    return EFI_NOT_STARTED;
  }
  *Port = P;
  return EFI_SUCCESS;
}

#define ENTER(Ready) \
  PORT *P; EFI_TPL Old; EFI_STATUS Status = Enter (This, &P, &Old, Ready); \
  if (EFI_ERROR (Status)) { return Status; }

STATIC EFI_STATUS
Leave (EFI_TPL Old, EFI_STATUS Status)
{
  gBS->RestoreTPL (Old);
  return Status;
}

STATIC EFI_STATUS EFIAPI
Start (SNP *This)
{
  ENTER (FALSE);
  if (P->Mode.State != EfiSimpleNetworkStopped) {
    return Leave (Old, EFI_ALREADY_STARTED);
  }
  P->Mode.State = EfiSimpleNetworkStarted;
  return Leave (Old, EFI_SUCCESS);
}

STATIC EFI_STATUS
ShutdownPort (PORT *P)
{
  EFI_STATUS Status = Release (P);
  if (!EFI_ERROR (Status)) {
    P->Pending = NULL;
    P->Mode.ReceiveFilterSetting = 0;
    P->Mode.MediaPresent = FALSE;
    P->Mode.State = EfiSimpleNetworkStarted;
  }
  return Status;
}

STATIC EFI_STATUS EFIAPI
Stop (SNP *This)
{
  ENTER (FALSE);
  if (P->Mode.State == EfiSimpleNetworkStopped) {
    return Leave (Old, EFI_NOT_STARTED);
  }
  Status = ShutdownPort (P);
  if (!EFI_ERROR (Status)) {
    P->Mode.State = EfiSimpleNetworkStopped;
  }
  return Leave (Old, Status);
}

STATIC EFI_STATUS EFIAPI
Initialize (SNP *This, UINTN ExtraRx, UINTN ExtraTx)
{
  EFI_STATUS Cleanup;
  ENTER (FALSE);
  if (P->Mode.State != EfiSimpleNetworkStarted) {
    return Leave (Old, P->Mode.State == EfiSimpleNetworkStopped ? EFI_NOT_STARTED : EFI_DEVICE_ERROR);
  }
  if (ExtraRx || ExtraTx) {
    return Leave (Old, EFI_UNSUPPORTED);
  }

  // Never replace a failed initialisation's outstanding mapping.
  if (P->Cpu != NULL) {
    return Leave (Old, EFI_DEVICE_ERROR);
  }
  Status = Decode (P, MASTER, FALSE);
  if (!EFI_ERROR (Status)) {
    Status = Reserve (P);
  }
  if (!EFI_ERROR (Status)) {
    Status = Configure (P, 0);
  }
  if (EFI_ERROR (Status)) {
    Cleanup = Release (P);
    return Leave (Old, EFI_ERROR (Cleanup) ? Cleanup : Status);
  }
  P->Mode.State = EfiSimpleNetworkInitialized;
  return Leave (Old, EFI_SUCCESS);
}

STATIC EFI_STATUS EFIAPI
Reset (SNP *This, BOOLEAN Extended)
{
  EFI_STATUS Cleanup;
  ENTER (FALSE);
  if (P->Mode.State != EfiSimpleNetworkInitialized) {
    return Leave (Old, EFI_NOT_STARTED);
  }
  Status = Quiesce (P);
  if (!EFI_ERROR (Status)) {
    // Pending identifies a caller buffer, never a DMA destination. After
    // reset GetStatus returns it for recycling even if TX was aborted.
    Status = Configure (P, P->Mode.ReceiveFilterSetting);
    if (EFI_ERROR (Status)) {
      Cleanup = Quiesce (P);
      if (EFI_ERROR (Cleanup)) {
        Status = Cleanup;
      }
    }
  }
  return Leave (Old, Status);
}

STATIC EFI_STATUS EFIAPI
Shutdown (SNP *This)
{
  ENTER (FALSE);
  if (P->Mode.State != EfiSimpleNetworkInitialized && P->Cpu == NULL) {
    return Leave (Old, EFI_NOT_STARTED);
  }
  return Leave (Old, ShutdownPort (P));
}

STATIC EFI_STATUS EFIAPI
ReceiveFilters (SNP *This, UINT32 Enable, UINT32 Disable, BOOLEAN Clear,
                UINTN Count, EFI_MAC_ADDRESS *List)
{
  ENTER (TRUE);
  if ((Enable & Disable) || ((Enable | Disable) & ~FILTERS) || Count != 0) {
    return Leave (Old, EFI_INVALID_PARAMETER);
  }
  return Leave (Old, Filters (P, (P->Mode.ReceiveFilterSetting | Enable) & ~Disable));
}

STATIC EFI_STATUS EFIAPI
Station (SNP *This, BOOLEAN ResetAddress, EFI_MAC_ADDRESS *Address)
{
  return EFI_UNSUPPORTED;
}

STATIC EFI_STATUS EFIAPI
Statistics (SNP *This, BOOLEAN Clear, UINTN *Size, EFI_NETWORK_STATISTICS *Stats)
{
  return EFI_UNSUPPORTED;
}

STATIC EFI_STATUS EFIAPI
NvData (SNP *This, BOOLEAN Read, UINTN Offset, UINTN Size, VOID *Buffer)
{
  return EFI_UNSUPPORTED;
}

STATIC EFI_STATUS EFIAPI
Multicast (SNP *This, BOOLEAN V6, EFI_IP_ADDRESS *Ip, EFI_MAC_ADDRESS *Mac)
{
  ENTER (TRUE);
  if (!Ip || !Mac || (V6 ? Ip->v6.Addr[0] != 0xff : (Ip->v4.Addr[0] & 0xf0) != 0xe0)) {
    return Leave (Old, EFI_INVALID_PARAMETER);
  }
  ZeroMem (Mac, sizeof (*Mac));
  if (V6) {
    Mac->Addr[0] = Mac->Addr[1] = 0x33;
    CopyMem (&Mac->Addr[2], &Ip->v6.Addr[12], 4);
  } else {
    Mac->Addr[0] = 1;
    Mac->Addr[2] = 0x5e;
    CopyMem (&Mac->Addr[3], &Ip->v4.Addr[1], 3);
    Mac->Addr[3] &= 0x7f;
  }
  return Leave (Old, EFI_SUCCESS);
}

STATIC BOOLEAN
HasPacket (PORT *P)
{
  if (P->Cpu->Rx[P->Rx].Command & RGE_OWN) {
    return FALSE;
  }
  if (!P->RxObserved) {
    P->Interrupts |= EFI_SIMPLE_NETWORK_RECEIVE_INTERRUPT;
    P->RxObserved = TRUE;
  }
  return TRUE;
}

STATIC VOID EFIAPI
Wait (EFI_EVENT Event, VOID *Context)
{
  PORT *P = Context;
  if (!P->Exiting && !P->Fault && !P->Quarantined &&
      P->Mode.State == EfiSimpleNetworkInitialized && HasPacket (P)) {
    gBS->SignalEvent (Event);
  }
}

STATIC EFI_STATUS EFIAPI
GetStatus (SNP *This, UINT32 *Irq, VOID **Recycled)
{
  UINT32 Cmd;
  ENTER (TRUE);
  if (Recycled) {
    *Recycled = NULL;
  }
  HasPacket (P);
  Status = RgeLink (&P->Hw, &P->Mode.MediaPresent);
  if (!EFI_ERROR (Status) && P->Pending) {
    Cmd = P->Cpu->Tx[P->Tx].Command;
    if (!(Cmd & RGE_OWN)) {
      MemoryFence ();
      if (!P->TxObserved && !P->Aborted) {
        P->Interrupts |= EFI_SIMPLE_NETWORK_TRANSMIT_INTERRUPT;
        P->TxObserved = TRUE;
      }
      if (Cmd & RGE_TXERR) {
        // Report once; the caller still needs its pointer on the next poll.
        P->Cpu->Tx[P->Tx].Command = Cmd & ~RGE_TXERR;
        Status = EFI_DEVICE_ERROR;
      } else if (Recycled) {
        *Recycled = P->Pending;
        P->Pending = NULL;
        if (!P->Aborted) {
          P->Tx = (P->Tx + 1) % RGE_TX_COUNT;
        }
        P->Aborted = FALSE;
        P->TxObserved = FALSE;
      }
    }
  }
  // Reading interrupt status and recycling a TX pointer are independent.
  if (Irq && !EFI_ERROR (Status)) {
    *Irq = P->Interrupts;
    P->Interrupts = 0;
  }
  return Leave (Old, Status);
}

STATIC EFI_STATUS EFIAPI
Transmit (SNP *This, UINTN HeaderSize, UINTN Size, VOID *Buffer,
          EFI_MAC_ADDRESS *Source, EFI_MAC_ADDRESS *Destination, UINT16 *Protocol)
{
  UINT8 *Bytes = Buffer;
  TX_DESC *Desc;
  UINTN I;
  ENTER (TRUE);
  if (!Buffer || (HeaderSize && (HeaderSize != HEADER || !Destination || !Protocol)) ||
      Size > HEADER + MTU) {
    return Leave (Old, EFI_INVALID_PARAMETER);
  }
  if (Size < HEADER) {
    return Leave (Old, EFI_BUFFER_TOO_SMALL);
  }
  if (P->Pending) {
    return Leave (Old, EFI_NOT_READY);
  }
  Status = RgeLink (&P->Hw, &P->Mode.MediaPresent);
  if (EFI_ERROR (Status) || !P->Mode.MediaPresent) {
    return Leave (Old, EFI_ERROR (Status) ? Status : EFI_NOT_READY);
  }
  Desc = &P->Cpu->Tx[P->Tx];
  if (Desc->Command & RGE_OWN) {
    return Leave (Old, EFI_DEVICE_ERROR);
  }
  if (HeaderSize) {
    CopyMem (Bytes, Destination, 6);
    CopyMem (Bytes + 6, Source ? Source : &P->Mode.CurrentAddress, 6);
    Bytes[12] = (UINT8)(*Protocol >> 8);
    Bytes[13] = (UINT8)*Protocol;
  }
  // Use byte loads/stores for a possibly UC (Device) mapping on Arm.
  for (I = 0; I < Size; I++) {
    ((volatile UINT8 *)P->Cpu->Out)[I] = Bytes[I];
  }
  for (; I < 60; I++) {
    ((volatile UINT8 *)P->Cpu->Out)[I] = 0;
  }
  Desc->Address = P->Bus + OFFSET_OF (ARENA, Out);
  Desc->Extension = 0;
  MemoryFence ();
  Desc->Command = (UINT32)I | RGE_OWN | RGE_FS | RGE_LS |
                  (P->Tx == RGE_TX_COUNT - 1 ? RGE_EOR : 0);
  MemoryFence ();
  Status = RgeKick (&P->Hw);
  if (EFI_ERROR (Status)) {
    P->Fault = TRUE; // OWN was published. Only Stop/Reset can recover it.
  } else {
    P->Pending = Buffer;
  }
  return Leave (Old, Status);
}

STATIC EFI_STATUS EFIAPI
Receive (SNP *This, UINTN *HeaderSize, UINTN *Size, VOID *Buffer,
         EFI_MAC_ADDRESS *Source, EFI_MAC_ADDRESS *Destination, UINT16 *Protocol)
{
  UINT32 Cmd;
  UINTN I, Length;
  UINT8 *Bytes = Buffer;
  ENTER (TRUE);
  if (!Size || !Buffer) {
    return Leave (Old, EFI_INVALID_PARAMETER);
  }
  if (!HasPacket (P)) {
    return Leave (Old, EFI_NOT_READY);
  }
  MemoryFence ();
  Cmd = P->Cpu->Rx[P->Rx].Command;
  Length = Cmd & RGE_RX_LEN;
  if ((Cmd & (RGE_FS | RGE_LS | RGE_RXERR)) != (RGE_FS | RGE_LS) ||
      Length < HEADER + 4 || Length > HEADER + MTU + 4) {
    Status = EFI_DEVICE_ERROR;
  } else {
    Length -= 4; // FCS
    if (*Size < Length) {
      *Size = Length;
      return Leave (Old, EFI_BUFFER_TOO_SMALL);
    }
    for (I = 0; I < Length; I++) {
      Bytes[I] = ((volatile UINT8 *)P->Cpu->In[P->Rx])[I];
    }
    *Size = Length;
    if (HeaderSize) {
      *HeaderSize = HEADER;
    }
    if (Destination) {
      ZeroMem (Destination, sizeof (*Destination));
      CopyMem (Destination, Bytes, 6);
    }
    if (Source) {
      ZeroMem (Source, sizeof (*Source));
      CopyMem (Source, Bytes + 6, 6);
    }
    if (Protocol) {
      *Protocol = (UINT16)((Bytes[12] << 8) | Bytes[13]);
    }
  }
  ArmRx (P, P->Rx);
  P->RxObserved = FALSE;
  P->Rx = (P->Rx + 1) % RGE_RX_COUNT;
  return Leave (Old, Status);
}

STATIC VOID EFIAPI
BeforeExit (EFI_EVENT Event, VOID *Context)
{
  PORT *P = Context;
  EFI_TPL Old = gBS->RaiseTPL (TPL_NOTIFY);

#if defined (ORION_SNP_EXIT_TRACE)
  UINT8 Initial = Disposition (P);
  P->TraceStop = 0;
#endif
  // The first attempt may invalidate the loader's map key. Never rearm
  // the interface on retry or repeat an ambiguous Unmap/FreeBuffer.
  if (!P->Exiting) {
    P->Exiting = TRUE;
    if (P->Cpu != NULL && EFI_ERROR (ShutdownPort (P))) {
      P->Fault = TRUE;
    }
  }
#if defined (ORION_SNP_EXIT_TRACE)
  TraceExit (P, 'B', Initial);
#endif
  gBS->RestoreTPL (Old);
}

STATIC VOID EFIAPI
AtExit (EFI_EVENT Event, VOID *Context)
{
  PORT *P = Context;
#if defined (ORION_SNP_EXIT_TRACE)
  UINT8 Initial = Disposition (P);
  P->TraceStop = 0;
#endif
  P->Exiting = TRUE;
  // No memory services here. A 202208 core or an earlier failure can
  // leave DMA active. Make one bounded final stop attempt. Retaining
  // runtime pages alone cannot protect a future reuse of the bus address
  // under OS translation. This event cannot return an error to the loader.
  if (EFI_ERROR (Quiesce (P))) {
#if defined (ORION_SNP_EXIT_TRACE)
    TraceExit (P, '!', Initial);
#endif
    CpuDeadLoop ();
  }
#if defined (ORION_SNP_EXIT_TRACE)
  TraceExit (P, 'E', Initial);
#endif
}

STATIC EFI_STATUS
Identify (EFI_PCI_IO_PROTOCOL *Pci)
{
  UINT32                    Id;
  UINT64                    Supported;
  EFI_ACPI_ADDRESS_SPACE_DESCRIPTOR *Bar = NULL;
  EFI_STATUS                Status;

  Status = Pci->Pci.Read (Pci, EfiPciIoWidthUint32, 0, 1, &Id);
  if (EFI_ERROR (Status) || Id != 0x812610ec) {
    return EFI_ERROR (Status) ? Status : EFI_UNSUPPORTED;
  }
  Status = Pci->Attributes (Pci, EfiPciIoAttributeOperationSupported, 0, &Supported);
  if (EFI_ERROR (Status) || (Supported & (MEM | MASTER)) != (MEM | MASTER)) {
    return EFI_ERROR (Status) ? Status : EFI_UNSUPPORTED;
  }
  Status = Pci->GetBarAttributes (Pci, BAR, NULL, (VOID **)&Bar);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  if (Bar == NULL) {
    return EFI_DEVICE_ERROR;
  }
  if (Bar->Desc != ACPI_ADDRESS_SPACE_DESCRIPTOR || Bar->Len != sizeof (*Bar) - 3 ||
      Bar->ResType != ACPI_ADDRESS_SPACE_TYPE_MEM || Bar->AddrLen < RGE_MMIO_END ||
      Bar->AddrRangeMin == 0 || Bar->AddrRangeMin > MAX_UINT64 - Bar->AddrLen + 1) {
    Status = EFI_UNSUPPORTED;
  }
  gBS->FreePool (Bar);
  return Status;
}

STATIC BOOLEAN
SupportedPath (EFI_DEVICE_PATH_PROTOCOL *Path)
{
  return Path == NULL || IsDevicePathEnd (Path) ||
         (DevicePathType (Path) == MESSAGING_DEVICE_PATH &&
          DevicePathSubType (Path) == MSG_MAC_ADDR_DP &&
          DevicePathNodeLength (Path) == sizeof (MAC_ADDR_DEVICE_PATH));
}

STATIC EFI_STATUS EFIAPI
Supported (EFI_DRIVER_BINDING_PROTOCOL *Binding, EFI_HANDLE Controller,
           EFI_DEVICE_PATH_PROTOCOL *Remaining)
{
  EFI_PCI_IO_PROTOCOL *Pci;
  EFI_STATUS Status, Close;
  PORT *P;
  if (!SupportedPath (Remaining)) {
    return EFI_UNSUPPORTED;
  }
  Status = gBS->OpenProtocol (Controller, &gEfiPciIoProtocolGuid, (VOID **)&Pci,
                              Binding->DriverBindingHandle, Controller, EFI_OPEN_PROTOCOL_BY_DRIVER);
  if (Status == EFI_ALREADY_STARTED) {
    Status = gBS->HandleProtocol (Controller, &mPortGuid, (VOID **)&P);
    return EFI_ERROR (Status) || P->Published ? EFI_ALREADY_STARTED : EFI_SUCCESS;
  }
  if (EFI_ERROR (Status)) {
    return Status;
  }
  Status = Identify (Pci);
  Close = gBS->CloseProtocol (Controller, &gEfiPciIoProtocolGuid, Binding->DriverBindingHandle, Controller);
  return EFI_ERROR (Close) ? Close : Status;
}

STATIC CONST SNP mTemplate = {
  EFI_SIMPLE_NETWORK_PROTOCOL_REVISION, Start, Stop, Initialize, Reset, Shutdown,
  ReceiveFilters, Station, Statistics, Multicast, NvData, GetStatus, Transmit, Receive, NULL, NULL
};

STATIC EFI_STATUS
OpenChild (EFI_DRIVER_BINDING_PROTOCOL *Binding, EFI_HANDLE Controller, PORT *P)
{
  EFI_PCI_IO_PROTOCOL *Pci;
  EFI_STATUS Status;
  Status = gBS->OpenProtocol (Controller, &gEfiPciIoProtocolGuid, (VOID **)&Pci,
                              Binding->DriverBindingHandle, P->Child, EFI_OPEN_PROTOCOL_BY_CHILD_CONTROLLER);
  P->ChildOpen = !EFI_ERROR (Status);
  return Status;
}

STATIC EFI_STATUS
RemoveChild (EFI_DRIVER_BINDING_PROTOCOL *Binding, EFI_HANDLE Controller, PORT *P)
{
  EFI_STATUS Status;
  EFI_TPL Old = gBS->RaiseTPL (TPL_NOTIFY);
  Status = Release (P);
  if (!EFI_ERROR (Status)) {
    P->Mode.State = EfiSimpleNetworkStopped;
    P->Pending = NULL;
  }
  gBS->RestoreTPL (Old);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  if (P->ChildOpen) {
    Status = gBS->CloseProtocol (Controller, &gEfiPciIoProtocolGuid, Binding->DriverBindingHandle, P->Child);
    if (EFI_ERROR (Status)) {
      return Status;
    }
    P->ChildOpen = FALSE;
  }
  if (P->Published) {
    Status = gBS->UninstallMultipleProtocolInterfaces (P->Child, &gEfiSimpleNetworkProtocolGuid,
                                                       &P->Net, &gEfiDevicePathProtocolGuid, P->Path, NULL);
    if (EFI_ERROR (Status)) {
      OpenChild (Binding, Controller, P);
      return Status;
    }
    P->Published = FALSE;
    P->Child = NULL;
  }
  return EFI_SUCCESS;
}

STATIC EFI_STATUS
CloseEvents (PORT *P)
{
  EFI_STATUS Status;
  if (P->BeforeExit) {
    Status = gBS->CloseEvent (P->BeforeExit);
    if (EFI_ERROR (Status)) {
      return Status;
    }
    P->BeforeExit = NULL;
  }
  if (P->Exit) {
    Status = gBS->CloseEvent (P->Exit);
    if (EFI_ERROR (Status)) {
      return Status;
    }
    P->Exit = NULL;
  }
  if (P->Net.WaitForPacket) {
    Status = gBS->CloseEvent (P->Net.WaitForPacket);
    if (EFI_ERROR (Status)) {
      return Status;
    }
    P->Net.WaitForPacket = NULL;
  }
  return EFI_SUCCESS;
}

STATIC EFI_STATUS
Disconnect (EFI_DRIVER_BINDING_PROTOCOL *Binding, EFI_HANDLE Controller, PORT *P)
{
  EFI_STATUS Status;
  if (P->Published || P->Cpu || P->Armed) {
    return EFI_ACCESS_DENIED;
  }
  Status = CloseEvents (P);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  if (!(P->Original & 2)) {
    Status = Decode (P, MEM, FALSE);
    if (EFI_ERROR (Status)) {
      return Status;
    }
  }
  Status = gBS->UninstallProtocolInterface (Controller, &mPortGuid, P);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  Status = gBS->CloseProtocol (Controller, &gEfiPciIoProtocolGuid, Binding->DriverBindingHandle, Controller);
  if (P->Path != NULL) {
    gBS->FreePool (P->Path);
  }
  gBS->FreePool (P);
  return Status;
}

STATIC EFI_STATUS
MakePort (EFI_DRIVER_BINDING_PROTOCOL *Binding, EFI_HANDLE Controller, PORT *P)
{
  EFI_DEVICE_PATH_PROTOCOL *Parent;
  MAC_ADDR_DEVICE_PATH Node;
  EFI_STATUS Status;
  EFI_EVENT Event;
  EFI_SIMPLE_NETWORK_MODE *Mode = &P->Mode;

  Status = Decode (P, MEM, TRUE);
  if (EFI_ERROR (Status)) {
    return Status;
  }
#if defined (ORION_SNP_EXIT_TRACE)
  // Cache the identity during binding. Never query it at exit.
  UINTN Segment, Bus, Device, Function;
  P->TraceBus = 0xff;
  if (!EFI_ERROR (P->Pci->GetLocation (P->Pci, &Segment, &Bus, &Device, &Function)) &&
      Segment == 0 && Bus < 0xff && Device == 0 && Function == 0) {
    P->TraceBus = (UINT8)Bus;
  }
#endif
  P->Hw.Context = P->Pci;
  P->Hw.Read = ReadBar;
  P->Hw.Write = WriteBar;
  P->Hw.Delay = Delay;
  Status = RgeProbe (&P->Hw, Mode->PermanentAddress.Addr);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  CopyMem (&P->Net, &mTemplate, sizeof (mTemplate));
  P->Net.Mode = Mode;
  Mode->State = EfiSimpleNetworkStopped;
  Mode->HwAddressSize = 6;
  Mode->MediaHeaderSize = HEADER;
  Mode->MaxPacketSize = MTU;
  Mode->ReceiveFilterMask = FILTERS;
  Mode->CurrentAddress = Mode->PermanentAddress;
  SetMem (Mode->BroadcastAddress.Addr, 6, 0xff);
  Mode->IfType = 1;
  Mode->MediaPresentSupported = TRUE;

  Status = gBS->HandleProtocol (Controller, &gEfiDevicePathProtocolGuid, (VOID **)&Parent);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  ZeroMem (&Node, sizeof (Node));
  Node.Header.Type = MESSAGING_DEVICE_PATH;
  Node.Header.SubType = MSG_MAC_ADDR_DP;
  SetDevicePathNodeLength (&Node, sizeof (Node));
  Node.MacAddress = Mode->CurrentAddress;
  Node.IfType = Mode->IfType;
  P->Path = AppendDevicePathNode (Parent, &Node.Header);
  if (!P->Path) {
    return EFI_OUT_OF_RESOURCES;
  }
  Status = gBS->CreateEvent (EVT_NOTIFY_WAIT, TPL_NOTIFY, Wait, P, &Event);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  P->Net.WaitForPacket = Event;
  Status = gBS->CreateEvent (EVT_SIGNAL_EXIT_BOOT_SERVICES, TPL_NOTIFY, AtExit, P, &Event);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  P->Exit = Event;
  Status = gBS->CreateEventEx (EVT_NOTIFY_SIGNAL, TPL_CALLBACK, BeforeExit, P, &mBeforeExit, &Event);
  if (!EFI_ERROR (Status)) {
    P->BeforeExit = Event;
  }
  return Status;
}

STATIC EFI_STATUS EFIAPI
Bind (EFI_DRIVER_BINDING_PROTOCOL *Binding, EFI_HANDLE Controller, EFI_DEVICE_PATH_PROTOCOL *Remaining)
{
  EFI_PCI_IO_PROTOCOL *Pci;
  PORT *P = NULL;
  EFI_STATUS Status, Cleanup;
  BOOLEAN New;

  if (!SupportedPath (Remaining)) {
    return EFI_UNSUPPORTED;
  }
  Status = gBS->OpenProtocol (Controller, &gEfiPciIoProtocolGuid, (VOID **)&Pci,
                              Binding->DriverBindingHandle, Controller, EFI_OPEN_PROTOCOL_BY_DRIVER);
  New = Status != EFI_ALREADY_STARTED;
  if (!New) {
    Status = gBS->HandleProtocol (Controller, &mPortGuid, (VOID **)&P);
    if (EFI_ERROR (Status) || P->Published || !P->BeforeExit || !P->Exit || !P->Net.WaitForPacket || P->Exiting) {
      return EFI_ALREADY_STARTED;
    }
  } else {
    if (EFI_ERROR (Status)) {
      return Status;
    }
    Status = Identify (Pci);
    if (!EFI_ERROR (Status)) {
      Status = gBS->AllocatePool (EfiBootServicesData, sizeof (*P), (VOID **)&P);
    }
    if (EFI_ERROR (Status)) {
      goto Close;
    }
    ZeroMem (P, sizeof (*P));
    P->Pci = Pci;
    Status = Pci->Pci.Read (Pci, EfiPciIoWidthUint16, 4, 1, &P->Original);
    if (!EFI_ERROR (Status)) {
      Status = gBS->InstallProtocolInterface (&Controller, &mPortGuid, EFI_NATIVE_INTERFACE, P);
    }
    if (EFI_ERROR (Status)) {
      gBS->FreePool (P);
      goto Close;
    }
    Status = MakePort (Binding, Controller, P);
    if (EFI_ERROR (Status)) {
      goto Undo;
    }
  }

  if (Remaining && IsDevicePathEnd (Remaining)) {
    return EFI_SUCCESS;
  }
  if (Remaining && CompareMem (&((MAC_ADDR_DEVICE_PATH *)Remaining)->MacAddress,
                               &P->Mode.CurrentAddress, 6) != 0) {
    Status = EFI_UNSUPPORTED;
    goto Undo;
  }
  Status = gBS->InstallMultipleProtocolInterfaces (&P->Child, &gEfiSimpleNetworkProtocolGuid,
                                                   &P->Net, &gEfiDevicePathProtocolGuid, P->Path, NULL);
  if (!EFI_ERROR (Status)) {
    P->Published = TRUE;
    Status = OpenChild (Binding, Controller, P);
    if (EFI_ERROR (Status)) {
      Cleanup = RemoveChild (Binding, Controller, P);
      if (EFI_ERROR (Cleanup)) {
        return Cleanup;
      }
    }
  }
Undo:
  if (New && EFI_ERROR (Status)) {
    Cleanup = Disconnect (Binding, Controller, P);
    if (EFI_ERROR (Cleanup)) {
      return Cleanup;
    }
  }
  return Status;
Close:
  Cleanup = gBS->CloseProtocol (Controller, &gEfiPciIoProtocolGuid, Binding->DriverBindingHandle, Controller);
  return EFI_ERROR (Cleanup) ? Cleanup : Status;
}

STATIC EFI_STATUS EFIAPI
Unbind (EFI_DRIVER_BINDING_PROTOCOL *Binding, EFI_HANDLE Controller, UINTN Count, EFI_HANDLE *Children)
{
  PORT *P;
  EFI_STATUS Status = gBS->HandleProtocol (Controller, &mPortGuid, (VOID **)&P);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  if (P->Exiting) {
    return EFI_ACCESS_DENIED;
  }
  if (!Count) {
    return Disconnect (Binding, Controller, P);
  }
  if (!P->Published || Count != 1 || !Children || Children[0] != P->Child) {
    return EFI_INVALID_PARAMETER;
  }
  return RemoveChild (Binding, Controller, P);
}

STATIC EFI_DRIVER_BINDING_PROTOCOL mBinding = { Supported, Bind, Unbind, 0x10, NULL, NULL };

EFI_STATUS EFIAPI
OrionEntry (EFI_HANDLE Image, EFI_SYSTEM_TABLE *SystemTable)
{
  mBinding.ImageHandle = Image;
  mBinding.DriverBindingHandle = Image;
  return gBS->InstallProtocolInterface (&mBinding.DriverBindingHandle, &gEfiDriverBindingProtocolGuid,
                                        EFI_NATIVE_INTERFACE, &mBinding);
}
