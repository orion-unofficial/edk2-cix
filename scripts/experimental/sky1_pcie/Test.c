/** @file
  Host harness. All register, configuration and CPU access uses fake backends.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include <assert.h>
#include <stdio.h>
#include <string.h>
#undef NULL
#include "Sky1Pcie.h"
#include <Library/BaseMemoryLib.h>

STATIC CONST SKY1_REGION  Vendor[] = {
  #include "Vendor.inc"
};

VOID *EFIAPI ZeroMem (VOID *Ptr, UINTN Size) {
  return memset (Ptr, 0, Size);
}

VOID *EFIAPI CopyMem (VOID *Dest, CONST VOID *Src, UINTN Size) {
  return memcpy (Dest, Src, Size);
}

INTN EFIAPI CompareMem (CONST VOID *A, CONST VOID *B, UINTN Size) {
  return memcmp (A, B, Size);
}

STATIC SKY1_REGION  Current[32];
STATIC UINT64       Host;
STATIC UINT64       HostLimit;
STATIC UINT32       Data[4];
STATIC UINTN        Calls;
STATIC UINTN        Bus;

// Independent decoding of the planned match, using the HPA base and width fields.
STATIC UINT64 CpuBase (CONST SKY1_REGION *Region) {
  return ((UINT64)Region->CpuHi << 32) | (Region->CpuLo & 0xFFFFFF00U);
}

STATIC UINT64 Length (CONST SKY1_REGION *Region) {
  return 2ULL << (Region->CpuLo & 63);
}

STATIC VOID CheckMap (CONST SKY1_PLAN *Plan, UINT64 Start, UINT64 End, BOOLEAN Message) {
  UINT64  Total = 0;
  UINTN   Io = 0, Msg = 0;

  assert ((Plan->Changed & 3) == 0);
  for (UINTN I = 2; I < 32; I++) {
    if (!(Plan->Changed & (1U << I))) {
      continue;
    }
    CONST SKY1_REGION *R = &Plan->Regions[I];
    UINT64 Base = CpuBase (R), Size = Length (R);
    UINT64 Pci = ((UINT64)R->PciHi << 32) | (R->PciLo & 0xFFFFFF00U);
    assert (R->Requester == (Bus << 24) && R->Control == 0x06000000);
    assert (Size >= SIZE_64KB && !(Base % Size) && !(Pci % Size));
    for (UINTN J = 2; J < I; J++) {
      CONST SKY1_REGION *Other = &Plan->Regions[J];
      if (Plan->Changed & (1U << J)) {
        assert (Base >= CpuBase (Other) + Length (Other) || Base + Size <= CpuBase (Other));
      }
    }
    if (R->Descriptor == 0x10000000) {
      Msg++;
      assert (Base == Host - SIZE_1MB && Size == SIZE_128KB && !Pci && !R->PciLo);
      continue;
    }
    assert ((R->PciLo & 0xFF) == (R->CpuLo & 0xFF));
    if (R->Descriptor == 0x02000000) {
      Io++;
      assert (Base == Host && Pci == Plan->Io.Base && Pci + Size - 1 == Plan->Io.Limit);
    } else {
      assert (R->Descriptor == 0 && Base == Pci && Start <= Base && Base + Size <= End);
      Total += Size;
    }
  }
  assert (Io == 1 && Msg == Message && Total == End - Start);
}

#define IO_ARGS EFI_CPU_IO2_PROTOCOL *This, EFI_CPU_IO_PROTOCOL_WIDTH Width, UINT64 Addr, UINTN Count, VOID *Buffer
STATIC EFI_STATUS EFIAPI Read (IO_ARGS) {
  assert (This->Mem.Read == Read);
  if (Width == EfiCpuIoWidthFillUint8) {
    assert (Addr == HostLimit - 1 && Count == 2 && Buffer == Data);
    Calls++;
    return EFI_SUCCESS;
  }
  assert (Addr == Host + 0x1000 && Width == EfiCpuIoWidthUint32 && Count == 1 && Buffer == Data);
  Calls++;
  Data[0] = 0x11223344;
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI Write (IO_ARGS) {
  assert (This->Mem.Write == Write);
  assert (Addr == HostLimit - 1 && Width == EfiCpuIoWidthFifoUint16 && Count == 4);
  assert (Buffer == Data && Data[0] == 0x11223344);
  Calls++;
  return EFI_DEVICE_ERROR;
}

STATIC VOID CheckTransfer (SKY1_PLAN *Plan, CONST SKY1_REGION *Original) {
  EFI_CPU_IO2_PROTOCOL Cpu = { .Mem = { Read, Write } };
  UINT64               Port = Plan->Io.Base + 0x1000;
  UINT64               Last = Plan->Io.Limit;

  memcpy (Current, Plan->Regions, sizeof (Current));
  HostLimit = Host + (Last - Plan->Io.Base);
  Calls = 0;
  #define TRANSFER(W, Width, Addr, N, Buf) Sky1PortTransfer (Plan, Bus, Current, &Cpu, W, Width, Addr, N, Buf)
  assert (TRANSFER (FALSE, EfiPciWidthUint32, Port, 1, Data) == EFI_SUCCESS);
  assert (TRANSFER (TRUE, EfiPciWidthFifoUint16, Last - 1, 4, Data) == EFI_DEVICE_ERROR);
  assert (TRANSFER (FALSE, EfiPciWidthFillUint8, Last - 1, 2, Data) == EFI_SUCCESS);
  assert (Calls == 3);
  assert (TRANSFER (TRUE, EfiPciWidthUint8, Port, 0, Data) == EFI_SUCCESS);
  assert (TRANSFER (TRUE, EfiPciWidthUint8, Plan->Io.Base - 1, 1, Data) == EFI_UNSUPPORTED);
  assert (TRANSFER (TRUE, EfiPciWidthUint8, Last + 1, 1, Data) == EFI_UNSUPPORTED);
  assert (TRANSFER (TRUE, EfiPciWidthFillUint16, Last - 1, 2, Data) == EFI_UNSUPPORTED);
  assert (TRANSFER (TRUE, EfiPciWidthFifoUint32, Port, MAX_UINTN, Data) == EFI_UNSUPPORTED);
  assert (TRANSFER (TRUE, EfiPciWidthUint16, Port + 1, 1, Data) == EFI_UNSUPPORTED);
  assert (TRANSFER (TRUE, EfiPciWidthUint32, Port, 1, (UINT8 *)Data + 1) == EFI_UNSUPPORTED);
  assert (TRANSFER (TRUE, EfiPciWidthUint64, Port, 1, Data) == EFI_INVALID_PARAMETER);
  assert (TRANSFER (TRUE, EfiPciWidthMaximum, Port, 1, Data) == EFI_INVALID_PARAMETER);
  assert (TRANSFER (TRUE, EfiPciWidthUint8, Port, 1, NULL) == EFI_INVALID_PARAMETER);
  Bus++;
  assert (TRANSFER (FALSE, EfiPciWidthUint32, Port, 1, Data) == EFI_UNSUPPORTED);
  Bus--;
  Plan->Io.Translation ^= SIZE_1MB;
  assert (TRANSFER (FALSE, EfiPciWidthUint32, Port, 1, Data) == EFI_DEVICE_ERROR);
  Plan->Io.Translation ^= SIZE_1MB;
  // Model a reset back to the vendor memory route.
  memcpy (Current, Original, 4 * sizeof (*Current));
  assert (TRANSFER (FALSE, EfiPciWidthUint32, Port, 1, Data) == EFI_DEVICE_ERROR);
  assert (Calls == 3);
}

STATIC EFI_STATUS CheckDirect (SKY1_PLAN *Plan, PCI_TYPE01 *Bridge, UINT16 Command, UINT32 Bar) {
  PCI_ROOT_BRIDGE_APERTURE Window = Plan->Io;
  EFI_STATUS Status = Sky1NarrowIoWindow (&Window, Bridge);
  return Status == EFI_SUCCESS ? Sky1CheckIoBar (&Window, Command, Bar, 256) : Status;
}

STATIC VOID CheckProducer (SKY1_PLAN *Plan) {
  SKY1_IO_RESOURCE Resource;
  PCI_TYPE01       Bridge = { 0 };
  UINT32           Port = (UINT32)Plan->Io.Base + 0x1000;
  BOOLEAN          Wide = Plan->Io.Limit > MAX_UINT16;
  UINTN            Bits = Wide ? 32 : 16;

  memcpy (Current, Plan->Regions, sizeof (Current));
  #define PRODUCE(N) Sky1IoProducer (Plan, Bus, Current, N, &Resource)
  assert (PRODUCE (0) == EFI_UNSUPPORTED && !Resource.Dword.Header.Header.Byte);
  if (Wide) {
    assert (PRODUCE (16) == EFI_UNSUPPORTED);
  }
  assert (PRODUCE (Bits) == EFI_SUCCESS);
  assert (fwrite (&Resource, 1, sizeof (Resource), stdout) == sizeof (Resource));
  Current[2].Control ^= 1;
  assert (PRODUCE (Bits) == EFI_DEVICE_ERROR && !Resource.Dword.Header.Header.Byte);
  Current[2].Control ^= 1;
  Plan->Io.Translation++;
  assert (PRODUCE (Bits) == EFI_DEVICE_ERROR);
  Plan->Io.Translation--;
  PCI_ROOT_BRIDGE_APERTURE *Mem = (Plan->Changed & BIT2) ? &Plan->Mem : &Plan->MemAbove4G;
  UINT64 Saved = Mem->Base;
  Mem->Base = Host;
  assert (PRODUCE (Bits) == EFI_DEVICE_ERROR);
  Mem->Base = Saved;
  #undef PRODUCE

  Bridge.Bridge.PrimaryBus = (UINT8)Bus;
  Bridge.Hdr.HeaderType = 1;
  Bridge.Hdr.ClassCode[2] = PCI_CLASS_BRIDGE;
  Bridge.Hdr.ClassCode[1] = PCI_CLASS_BRIDGE_P2P;
  Bridge.Hdr.Command = 7;
  #define CHECK(C, BAR) CheckDirect (Plan, &Bridge, C, BAR)
  assert (CHECK (7, Port | 1) == EFI_UNSUPPORTED);
  // A 4 KiB window in PCI address space. Include a non-zero upper word
  // even for the translated 32-bit case.
  if (Wide) {
    Port += SIZE_64KB;
  }
  Bridge.Bridge.IoBase = Bridge.Bridge.IoLimit = (UINT8)((Port >> 8) | Wide);
  Bridge.Bridge.IoBaseUpper16 = Bridge.Bridge.IoLimitUpper16 = (UINT16)(Port >> 16);
  assert (CHECK (7, Port | 1) == EFI_SUCCESS);
  assert (CHECK (6, Port | 1) == EFI_UNSUPPORTED);
  assert (CHECK (7, Port) == EFI_INVALID_PARAMETER);
  assert (CHECK (7, Port | 5) == EFI_INVALID_PARAMETER);
  assert (CHECK (7, (Port + SIZE_4KB) | 1) == EFI_DEVICE_ERROR);
  assert (CHECK (7, (Port - SIZE_4KB) | 1) == EFI_DEVICE_ERROR);
  Bridge.Bridge.IoLimit ^= 1;
  assert (CHECK (7, Port | 1) == EFI_UNSUPPORTED);
  Bridge.Bridge.IoLimit ^= 1;
  Bridge.Hdr.Command = 6;
  assert (CHECK (7, Port | 1) == EFI_UNSUPPORTED);
  Bridge.Hdr.Command = 7;
  if (Wide) {
    Bridge.Bridge.IoBaseUpper16 = Bridge.Bridge.IoLimitUpper16 = 0;
    assert (CHECK (7, Port | 1) == EFI_DEVICE_ERROR);
  }
  #undef CHECK
}

VOID TestTransaction (CONST SKY1_REGION *Vendor);

int main (void) {
  SKY1_PLAN Plan;

  TestTransaction (Vendor);

  for (UINTN Root = 0; Root < 5; Root++) {
    CONST SKY1_REGION *Original = &Vendor[4 * Root];
    Bus = Original->Requester >> 24;
    for (UINTN High = 0; High <= 1; High++) {
      UINTN Fixed = 3 - High;
      UINT64 Base = CpuBase (&Original[2 + High]);
      UINT64 End = Base + Length (&Original[2 + High]);
      for (UINTN Msg = 0; Msg <= 1; Msg++) {
        UINT64 Prefix = Msg ? SIZE_2MB : SIZE_1MB;
        Host = Base + (Msg ? SIZE_1MB : 0);
        for (UINTN Target = Sky1Io16; Target <= Sky1IoIdentity; Target++) {
          EFI_STATUS Status = Sky1PlanOutbound (Root, Original, 0xFFFFFFF0, High, Prefix, Msg, Target, &Plan);
          if (High && Target == Sky1IoIdentity) {
            assert (Status == EFI_UNSUPPORTED);
            continue;
          }
          assert (Status == EFI_SUCCESS);
          assert (memcmp (&Original[Fixed], &Plan.Regions[Fixed], sizeof (*Original)) == 0);
          assert ((High ? Plan.Mem : Plan.MemAbove4G).Base == CpuBase (&Original[Fixed]));
          assert ((High ? Plan.MemAbove4G : Plan.Mem).Base == Base + Prefix);
          assert ((High ? Plan.MemAbove4G : Plan.Mem).Limit == End - 1);
          assert (Plan.Io.Base == (Target == Sky1IoIdentity ? Host : 0));
          assert (Plan.Io.Limit - Plan.Io.Base + 1 == (Target == Sky1Io16 ? SIZE_64KB : SIZE_1MB));
          assert (Plan.Io.Base - Plan.Io.Translation == Host);
          CheckMap (&Plan, Base + Prefix, End, Msg);
          CheckProducer (&Plan);
          CheckTransfer (&Plan, Original);
          // Remove the first additional slot. Never offer partial resources.
          UINT32 Short = Plan.Changed & 0xFFFFFFE0;
          assert (Sky1PlanOutbound (Root, Original, Short, High, Prefix, Msg, Target, &Plan) == EFI_OUT_OF_RESOURCES);
          assert (!Plan.Changed && Plan.Io.Base > Plan.Io.Limit);
        }
      }
    }
    // A smaller hypothetical slot budget can preserve all low memory at
    // the cost of a larger high reservation. Also exercise sparse bit 31.
    assert (Sky1PlanOutbound (Root, Original, 0x80000070, TRUE, SIZE_1GB, FALSE, Sky1Io16, &Plan) == EFI_SUCCESS);
    assert (Plan.Changed == 0x80000078 && Plan.MemAbove4G.Limit - Plan.MemAbove4G.Base + 1 == 15ULL * SIZE_1GB);
    assert (Sky1PlanOutbound (Root, Original, 0, FALSE, SIZE_1MB, FALSE, Sky1Io16, &Plan) == EFI_OUT_OF_RESOURCES);
    assert (Sky1PlanOutbound (Root, Original, 0xF1, FALSE, SIZE_1MB, FALSE, Sky1Io16, &Plan) == EFI_INVALID_PARAMETER);
    assert (Sky1PlanOutbound (Root, Original, 0xF0, FALSE, 3 * SIZE_1MB, FALSE, Sky1Io16, &Plan) == EFI_INVALID_PARAMETER);
    assert (Sky1PlanOutbound (Root, Original, 0xF0, FALSE, SIZE_1MB, TRUE, Sky1Io16, &Plan) == EFI_INVALID_PARAMETER);
    assert (Sky1PlanOutbound ((Root + 1) % 5, Original, 0xF0, TRUE, SIZE_1GB, FALSE, Sky1Io16, &Plan) == EFI_UNSUPPORTED);
  }
  return 0;
}
