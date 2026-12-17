/** @file
  Instrumented, posted register backend and routed endpoints. Host only.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include <assert.h>
#include <string.h>
#undef NULL
#include "Sky1Transaction.h"
#include <Library/BaseMemoryLib.h>

STATIC CONST UINT64 Bases[] = {
  #include "Bases.inc"
};

BOOLEAN EFIAPI IsZeroBuffer (CONST VOID *Buffer, UINTN Length) {
  CONST UINT8 *P = Buffer;
  while (Length--) {
    if (*P++ != 0) {
      return FALSE;
    }
  }
  return TRUE;
}

typedef struct {
  UINT32 Config;
  UINT32 Slots[32][12];
} IMAGE;

typedef struct {
  IMAGE Regs;
  IMAGE Initial;
  UINTN Root;
  UINT64 Generation;
  UINT32 Implemented;
  UINTN ForwardBits;
  BOOLEAN Authorized[Sky1Restore + 1];
  UINT32 *Pending;
  UINT32 Value;
  UINTN Reads, Writes, Drains, Transfers;
  UINTN FailAfterWrite, Drop, FailRead, LoseOwner, CorruptOther, FailDrain;
  BOOLEAN Link, FailRollback, ConfigError;
  PCI_TYPE01 Port, Switch[2];
  BOOLEAN Switched, LosePath;
  PCI_TYPE00 Endpoint;
  UINT64 Host;
} MODEL;

STATIC MODEL M;
STATIC SKY1_BACKEND B;
STATIC SKY1_TRANSACTION T;
STATIC SKY1_ALLOCATION A;
STATIC SKY1_IO_RESOURCE Resource;

STATIC EFI_STATUS EFIAPI Authorize (CONST SKY1_BACKEND *Backend, SKY1_OPERATION Op,
                                    CONST SKY1_PLAN *Plan) {
  assert (Backend->Context == &M && Backend->Root == M.Root);
  assert ((Op == Sky1Inspect) == (Plan == NULL));
  if (Backend->Generation != M.Generation || Backend->Implemented != M.Implemented ||
      Backend->ForwardBits != M.ForwardBits || !M.Authorized[Op] ||
      (Op == Sky1Restore && M.FailRollback && M.Writes)) {
    return EFI_ACCESS_DENIED;
  }
  return EFI_SUCCESS;
}

STATIC UINT32 *Register (UINT64 Address, BOOLEAN Write) {
  assert (Address >= Bases[M.Root] && Address < Bases[M.Root] + 0x10000);
  UINT64 Offset = Address - Bases[M.Root];
  if (Offset == 0x4C14) {
    return &M.Regs.Config;
  }
  assert (Offset >= 0xA000 && Offset < 0xB000 && (Offset & 3) == 0);
  UINTN Slot = (Offset - 0xA000) >> 7;
  UINTN Word = (Offset & 127) >> 2;
  assert ((M.Implemented & (1U << Slot)) && Word < 12);
  assert (!Write || (Slot >= 2 && Word < 7));
  return &M.Regs.Slots[Slot][Word];
}

STATIC EFI_STATUS EFIAPI Read32 (VOID *Context, UINT64 Address, UINT32 *Result) {
  assert (Context == &M && !M.Pending && M.Generation == 1);
  if (++M.Reads == M.FailRead) {
    return EFI_DEVICE_ERROR;
  }
  *Result = Address == Bases[M.Root] + 0x1420 ? M.Link : *Register (Address, FALSE);
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI Write32 (VOID *Context, UINT64 Address, UINT32 Value) {
  assert (Context == &M && !M.Pending && M.Generation == 1);
  M.Pending = Register (Address, TRUE);
  M.Value = Value;
  M.Writes++;
  if (M.Writes == 1) {
    assert (M.Pending == &M.Regs.Slots[(T.Plan.Changed & BIT2) ? 2 : 3][0]);
  }
  if (M.Pending == &M.Regs.Config) {
    assert (((Value ^ 0x00344918U) & ~(BIT22 | BIT23)) == 0);
  }
  return M.Writes == M.FailAfterWrite ? EFI_DEVICE_ERROR : EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI Drain (VOID *Context) {
  assert (Context == &M && M.Pending && ++M.Drains == M.Writes);
  if (M.Drains == M.FailDrain) {
    return EFI_DEVICE_ERROR;
  }
  if (M.Writes != M.Drop) {
    *M.Pending = M.Value;
  }
  M.Pending = NULL;
  if (M.Writes == M.LoseOwner) {
    M.Generation++;
  }
  if (M.Writes == M.CorruptOther) {
    M.Regs.Slots[0][5] ^= 1;
  }
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI ConfigRead (EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL *This,
                                     EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL_WIDTH Width,
                                     UINT64 Addr, UINTN Count, VOID *Buffer) {
  assert (This == A.RootIo && Width == EfiPciWidthUint32 && Count == 16);
  assert (M.Generation == 1 && M.Link);
  if (M.ConfigError) {
    return EFI_DEVICE_ERROR;
  }
  if (Addr == ((UINT64)A.RootBus << 24)) {
    memcpy (Buffer, &M.Port, sizeof (M.Port));
  } else {
    if (M.Switched && Addr == EFI_PCI_ADDRESS (A.RootBus + 1, 0, 0, 0)) {
      memcpy (Buffer, &M.Switch[0], sizeof (M.Switch[0]));
      if (M.LosePath) {
        M.Generation++;
      }
      return EFI_SUCCESS;
    }
    if (M.Switched && Addr == EFI_PCI_ADDRESS (A.RootBus + 2, 3, 1, 0)) {
      memcpy (Buffer, &M.Switch[1], sizeof (M.Switch[1]));
      return EFI_SUCCESS;
    }
    assert (Addr == EFI_PCI_ADDRESS (A.RootBus + (M.Switched ? 4 : 1), 0, 0, 0));
    memcpy (Buffer, &M.Endpoint, sizeof (M.Endpoint));
  }
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI Mem (EFI_CPU_IO2_PROTOCOL *This, EFI_CPU_IO_PROTOCOL_WIDTH Width,
                              UINT64 Addr, UINTN Count, VOID *Buffer) {
  assert (This == B.CpuIo && Addr == M.Host + 0x1000 && M.Generation == 1 && M.Link);
  assert (Width == EfiCpuIoWidthUint32 && Count == 1 && Buffer);
  M.Transfers++;
  return EFI_SUCCESS;
}

STATIC VOID Init (CONST SKY1_REGION *Vendor, UINTN Root) {
  STATIC EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL Io = { .Pci = { .Read = ConfigRead } };
  STATIC EFI_CPU_IO2_PROTOCOL Cpu = { .Mem = { Mem, Mem } };

  memset (&M, 0, sizeof (M));
  memset (&T, 0, sizeof (T));
  M.Root = Root;
  M.Link = TRUE;
  M.Generation = 1;
  M.ForwardBits = 16;
  M.Implemented = 0x1FFF; // Synthetic exact 13-slot x8 budget
  M.Regs.Config = 0x00344918U;
  memset (M.Authorized, TRUE, sizeof (M.Authorized));
  for (UINTN I = 0; I < 4; I++) {
    memcpy (M.Regs.Slots[I], Vendor + 4 * Root + I, sizeof (*Vendor));
  }
  M.Initial = M.Regs;
  M.Host = M.Regs.Slots[2][0] & ~255U;
  B = (SKY1_BACKEND){ &M, Root, M.Generation, M.Implemented, 16, &Cpu,
                      Authorize, Read32, Write32, Drain };
  A = (SKY1_ALLOCATION){ &Io, M.Regs.Slots[0][3] >> 24, 0, 0, 0, 0x1000, 256, 0, NULL };
  M.Port.Hdr.VendorId = 0x1F6C;
  M.Port.Hdr.HeaderType = 1;
  M.Port.Hdr.ClassCode[2] = PCI_CLASS_BRIDGE;
  M.Port.Hdr.ClassCode[1] = PCI_CLASS_BRIDGE_P2P;
  M.Port.Hdr.Command = M.Endpoint.Hdr.Command = 7;
  M.Port.Bridge.PrimaryBus = A.RootBus;
  M.Port.Bridge.SecondaryBus = M.Port.Bridge.SubordinateBus = A.RootBus + 1;
  M.Port.Bridge.IoBase = M.Port.Bridge.IoLimit = 0x10;
  M.Endpoint.Hdr.VendorId = 0x10EC;
  M.Endpoint.Device.Bar[0] = A.Assigned | 1;
}

STATIC VOID CheckBridge (VOID) {
  PCI_ROOT_BRIDGE Bridge = { 0 };
  Bridge.Bus.Base = A.RootBus;
  Bridge.Bus.Limit = A.RootBus + (M.Root ? 31 : 63);
  Bridge.PMem.Base = Bridge.PMemAbove4G.Base = Bridge.Io.Base = MAX_UINT64;
  Bridge.Mem.Base = M.Initial.Slots[2][0] & ~255U;
  Bridge.Mem.Limit = Bridge.Mem.Base + (2ULL << (M.Initial.Slots[2][0] & 63)) - 1;
  Bridge.MemAbove4G.Base = (UINT64)M.Initial.Slots[3][1] << 32;
  Bridge.MemAbove4G.Limit = Bridge.MemAbove4G.Base + (16ULL << 30) - 1;
  Bridge.Bus.Limit++;
  assert (Sky1PrepareRoot (&T, &Bridge) == EFI_UNSUPPORTED && Bridge.Io.Base == MAX_UINT64);
  Bridge.Bus.Limit--;
  Bridge.ResourceAssigned = TRUE;
  assert (Sky1PrepareRoot (&T, &Bridge) == EFI_UNSUPPORTED && Bridge.Io.Base == MAX_UINT64);
  Bridge.ResourceAssigned = FALSE;
  assert (Sky1PrepareRoot (&T, &Bridge) == EFI_SUCCESS);
  assert (Bridge.Io.Base - Bridge.Io.Translation == M.Host);
  assert (Bridge.Mem.Base == T.Plan.Mem.Base && Bridge.MemAbove4G.Base == T.Plan.MemAbove4G.Base);
  assert (Sky1PrepareRoot (&T, &Bridge) == EFI_UNSUPPORTED);
}

STATIC EFI_STATUS Configure (VOID) {
  return Sky1ConfigureRoot (&T, &B, FALSE, SIZE_1MB, FALSE, Sky1Io16);
}

STATIC EFI_STATUS Access (UINT64 Address, UINTN Count) {
  UINT32 Data[2];
  return Sky1RootTransfer (&T, &A, FALSE, EfiPciWidthUint32, Address, Count, Data);
}

STATIC VOID AssertBlocked (VOID) {
  UINTN Before = M.Transfers;
  memset (&Resource, 0xAB, sizeof (Resource));
  assert (Sky1DescribeRoot (&T, &A, &Resource) != EFI_SUCCESS);
  assert (IsZeroBuffer (&Resource, sizeof (Resource)));
  assert (Access (A.Assigned, 1) != EFI_SUCCESS && M.Transfers == Before);
}

STATIC VOID Restored (VOID) {
  assert (T.State == Sky1Restored && !M.Pending && M.Drains == M.Writes);
  assert (!memcmp (&M.Regs, &M.Initial, sizeof (M.Regs)));
  AssertBlocked ();
}

STATIC VOID CheckSwitch (CONST SKY1_REGION *Vendor, UINTN Root) {
  Init (Vendor, Root);
  assert (Configure () == EFI_SUCCESS);
  SKY1_HOP Hops[] = { { 0, 0, A.RootBus + 2 }, { 3, 1, A.RootBus + 4 } };
  A.HopCount = ARRAY_SIZE (Hops);
  AssertBlocked (); // Missing path.
  A.Hops = Hops;
  M.Switched = TRUE;
  M.Port.Bridge.SubordinateBus = A.RootBus + 5;
  M.Port.Bridge.IoLimit = 0x30;
  M.Switch[0] = M.Port;
  M.Switch[0].Bridge.PrimaryBus = A.RootBus + 1;
  M.Switch[0].Bridge.SecondaryBus = A.RootBus + 2;
  M.Switch[0].Bridge.SubordinateBus = A.RootBus + 4;
  M.Switch[0].Bridge.IoLimit = 0x20;
  M.Switch[1] = M.Switch[0];
  M.Switch[1].Bridge.PrimaryBus = A.RootBus + 2;
  M.Switch[1].Bridge.SecondaryBus = A.RootBus + 4;
  M.Switch[1].Bridge.IoLimit = 0x10;
  assert (Sky1DescribeRoot (&T, &A, &Resource) == EFI_SUCCESS);
  assert (Access (A.Assigned, 1) == EFI_SUCCESS && M.Transfers == 1);
  for (UINTN I = 0; I < 2; I++) {
    PCI_TYPE01 *P = &M.Switch[I];
    PCI_TYPE01 Saved = *P;
    P->Hdr.Command &= ~BIT0; AssertBlocked (); *P = Saved;
    P->Hdr.ClassCode[0] = 1; AssertBlocked (); *P = Saved;
    P->Bridge.BridgeControl = BIT2; AssertBlocked (); *P = Saved;
    P->Bridge.BridgeControl = BIT3; AssertBlocked (); *P = Saved;
    P->Bridge.BridgeControl = BIT6; AssertBlocked (); *P = Saved;
    P->Bridge.PrimaryBus--; AssertBlocked (); *P = Saved;
    P->Bridge.SubordinateBus += 2; AssertBlocked (); *P = Saved;
    P->Bridge.IoLimit += 0x20; AssertBlocked (); *P = Saved;
    P->Bridge.IoBase = P->Bridge.IoLimit = 0x20; AssertBlocked (); *P = Saved;
    Hops[I].SecondaryBus--; AssertBlocked (); Hops[I].SecondaryBus++;
  }
  M.Switch[1].Bridge.IoLimit = 0;
  AssertBlocked (); // A nonzero base with a smaller limit is disabled even with I/O+.
  M.Switch[1].Bridge.IoLimit = 0x10;
  Hops[1].Device = 32; AssertBlocked (); Hops[1].Device = 3;
  Hops[1].Function = 8; AssertBlocked (); Hops[1].Function = 1;
  M.Port.Bridge.BridgeControl = BIT6;
  AssertBlocked ();
  M.Port.Bridge.BridgeControl = 0;
  assert (Access (A.Assigned, 1) == EFI_SUCCESS && M.Transfers == 2);
  M.LosePath = TRUE;
  AssertBlocked ();
  assert (T.State == Sky1RecoveryRequired);
}

VOID TestTransaction (CONST SKY1_REGION *Vendor) {
  UINTN Writes = 0;

  for (UINTN Root = 0; Root < 5; Root++) {
    Init (Vendor, Root);
    assert (Configure () == EFI_SUCCESS && T.State == Sky1Ready);
    if (!Root) {
      Writes = M.Writes;
    }
    assert (Configure () == EFI_ALREADY_STARTED);
    assert (M.Regs.Config == 0x00744918U && M.Writes > 1);
    CheckBridge ();
    assert (Sky1DescribeRoot (&T, &A, &Resource) == EFI_SUCCESS);
    assert (Resource.Dword.AddrTranslationOffset == M.Host && Resource.Dword.AddrLen == SIZE_64KB);
    assert (Access (A.Assigned, 1) == EFI_SUCCESS && M.Transfers == 1);
    assert (Access (A.Assigned - 4, 1) == EFI_UNSUPPORTED);
    assert (Access (A.Assigned + 252, 2) == EFI_UNSUPPORTED && M.Transfers == 1);
    A.Bar = 1;
    M.Endpoint.Device.Bar[1] = M.Endpoint.Device.Bar[0];
    M.Endpoint.Device.Bar[0] = 4;
    AssertBlocked ();
    M.Endpoint.Device.Bar[0] = A.Assigned | 1;
    M.Endpoint.Device.Bar[1] = 0;
    A.Bar = 0;
    M.Endpoint.Hdr.Command = 6; AssertBlocked (); M.Endpoint.Hdr.Command = 7;
    M.Port.Hdr.Command = 6; AssertBlocked (); M.Port.Hdr.Command = 7;
    M.Endpoint.Device.Bar[0] ^= 256; AssertBlocked (); M.Endpoint.Device.Bar[0] ^= 256;
    M.Port.Bridge.IoLimit ^= 1; AssertBlocked (); M.Port.Bridge.IoLimit ^= 1;
    if (Root != 0) {
      M.Port.Bridge.SubordinateBus = A.RootBus + 32;
      AssertBlocked ();
      M.Port.Bridge.SubordinateBus = A.RootBus + 1;
    }
    A.RootBus++; AssertBlocked (); A.RootBus--;
    M.ConfigError = TRUE; AssertBlocked (); M.ConfigError = FALSE;
    M.Authorized[Sky1Describe] = FALSE;
    assert (Sky1DescribeRoot (&T, &A, &Resource) == EFI_ACCESS_DENIED);
    assert (IsZeroBuffer (&Resource, sizeof (Resource)));
    assert (Sky1RestoreRoot (&T) == EFI_SUCCESS);
    Restored ();

    CheckSwitch (Vendor, Root);

    // A synthetic spare bitmap with holes. No accesses to undeclared slots.
    Init (Vendor, Root);
    M.Implemented = B.Implemented = 0x8000007F;
    M.ForwardBits = B.ForwardBits = 32;
    M.Port.Bridge.IoBase = M.Port.Bridge.IoLimit = 0x11;
    M.Host = (UINT64)M.Regs.Slots[3][1] << 32;
    assert (Sky1ConfigureRoot (&T, &B, TRUE, SIZE_1GB, FALSE, Sky1Io32) == EFI_SUCCESS);
    assert (M.Regs.Config == 0x00F44918U && T.Plan.Changed == 0x80000078U);
    CheckBridge ();
    assert (Sky1DescribeRoot (&T, &A, &Resource) == EFI_SUCCESS);
    assert (Resource.Qword.AddrTranslationOffset == M.Host);
    assert (Access (A.Assigned, 1) == EFI_SUCCESS);
    assert (Sky1RestoreRoot (&T) == EFI_SUCCESS);
    Restored ();
  }

  Init (Vendor, 0);
  B.Implemented = 0;
  assert (Configure () == EFI_UNSUPPORTED && !M.Reads);
  B.Implemented = M.Implemented | BIT31;
  assert (Configure () == EFI_ACCESS_DENIED && !M.Reads);
  B.Implemented = M.Implemented;
  B.ForwardBits = 32;
  assert (Configure () == EFI_ACCESS_DENIED && !M.Reads);
  B.ForwardBits = 0;
  assert (Configure () == EFI_UNSUPPORTED && !M.Reads);
  B.ForwardBits = 16;
  assert (Sky1ConfigureRoot (&T, &B, FALSE, SIZE_1MB, FALSE, Sky1Io32) == EFI_UNSUPPORTED);
  M.Authorized[Sky1Inspect] = FALSE;
  assert (Configure () == EFI_ACCESS_DENIED && !M.Reads);
  M.Authorized[Sky1Inspect] = TRUE;
  M.Authorized[Sky1Program] = FALSE;
  assert (Configure () == EFI_ACCESS_DENIED);
  M.Authorized[Sky1Program] = TRUE;
  M.Authorized[Sky1Restore] = FALSE;
  assert (Configure () == EFI_ACCESS_DENIED && !M.Writes);
  M.Authorized[Sky1Restore] = TRUE;
  M.Regs.Slots[4][0] = 7;
  assert (Configure () == EFI_UNSUPPORTED);
  M.Regs.Slots[4][0] = 0;
  M.Regs.Slots[2][11] = 1;
  assert (Configure () == EFI_DEVICE_ERROR);
  M.Regs = M.Initial;
  M.Regs.Config ^= BIT21;
  assert (Configure () == EFI_DEVICE_ERROR);
  M.Regs = M.Initial;
  M.Link = FALSE;
  assert (Configure () == EFI_NOT_READY);
  M.Link = TRUE;
  M.Implemented = B.Implemented = 0xFFF;
  assert (Configure () == EFI_OUT_OF_RESOURCES && !M.Writes && T.State == Sky1Untouched);
  AssertBlocked ();

  // Exercise every forward write, including failure after the write landed.
  for (UINTN I = 1; I <= Writes; I++) {
    Init (Vendor, 0);
    M.FailAfterWrite = I;
    assert (Configure () == EFI_DEVICE_ERROR);
    Restored ();
    Init (Vendor, 0);
    M.Drop = I;
    assert (Configure () == EFI_DEVICE_ERROR);
    Restored ();
  }
  Init (Vendor, 0);
  M.FailRead = 2 + 13 * 12 + Writes + 3;
  assert (Configure () == EFI_DEVICE_ERROR);
  Restored ();
  Init (Vendor, 0);
  M.FailAfterWrite = 1 + Writes;
  assert (Configure () == EFI_SUCCESS);
  assert (Sky1RestoreRoot (&T) == EFI_ABORTED && T.State == Sky1RecoveryRequired);
  AssertBlocked ();
  Init (Vendor, 0);
  M.Drop = 3;
  M.FailRollback = TRUE;
  assert (Configure () == EFI_ABORTED && T.State == Sky1RecoveryRequired);
  AssertBlocked ();
  Init (Vendor, 0);
  M.CorruptOther = 2;
  assert (Configure () == EFI_ABORTED && T.State == Sky1RecoveryRequired);
  AssertBlocked ();
  Init (Vendor, 0);
  M.FailDrain = 3;
  assert (Configure () == EFI_ABORTED && T.State == Sky1RecoveryRequired && M.Pending && M.Writes == 3);
  AssertBlocked ();
  Init (Vendor, 0);
  M.LoseOwner = 3;
  assert (Configure () == EFI_ABORTED && T.State == Sky1RecoveryRequired && M.Writes == 3);
  AssertBlocked ();
  for (UINTN Fault = 0; Fault < 4; Fault++) {
    Init (Vendor, 0);
    assert (Configure () == EFI_SUCCESS);
    switch (Fault) {
      case 0: M.Generation++; break;
      case 1: M.Regs = M.Initial; break;
      case 2: M.Link = FALSE; break;
      case 3: M.Regs.Slots[5][2] ^= 1; break;
    }
    AssertBlocked ();
    assert (T.State == Sky1RecoveryRequired && Sky1RestoreRoot (&T) == EFI_NOT_READY);
    assert (M.Writes == Writes);
  }
}
