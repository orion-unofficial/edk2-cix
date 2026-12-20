/*	$OpenBSD: if_rge.c,v 1.53 2026/12/16 00:50:15 kevlo Exp $	*/

/*
 * Copyright (c) 2019, 2020, 2023-2026
 *	Kevin Lo <kevlo@openbsd.org>
 *
 * Permission to use, copy, modify, and distribute this software for any
 * purpose with or without fee is hereby granted, provided that the above
 * copyright notice and this permission notice appear in all copies.
 *
 * THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
 * WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
 * MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
 * ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
 * WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
 * ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
 * OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
 */

/** Experimental, polled single-queue hardware support adapted from
    OpenBSD sys/dev/pci/if_rge.c and if_rgereg.h at
    30a331d919e8138331d9365ba305c60c7953ade1. No PCI configuration,
    power policy, offload or MSI changes. RgeFirmware.h contains only
    the pinned RTL8126 MAC and PHY microcode. See microcode.py and
    rge-license before building. */
#include "RgeHw.h"

#define COMMAND        0x37
#define STOP_REQUEST   0x80
#define RESET          0x10
#define TX_RX          0x0c
#define TX_CONFIG      0x40
#define REVISION_MASK  0x7cf00000U
#define RX_CONFIG      0x44
#define RX_FILTERS     0x3f
#define EE_COMMAND     0x50
#define CONFIG_WRITE   0xc0
#define MAC_OCP        0xb0
#define PHY_OCP        0xb8
#define OCP_BUSY       0x80000000U
#define MCU_COMMAND    0xd3
#define RX_DV_GATE     0xf2
#define MII_CONTROL    0xa400
#define MII_ADVERTISE  0xa408
#define MII_GIGABIT    0xa412

typedef struct {
  UINT16    Reg;
  UINT16    Value;
} RGE_PAIR;

typedef struct {
  UINT16    Reg;
  UINT16    Clear;
  UINT16    Set;
} RGE_TUNING;

#include "RgeFirmware.h"
#include "RgePhy.h"

// Every MAC/PHY access in a sequence is conditional on the first failure.
// Bound individual polls and total requested stalls, including thousands
// of indirect writes. Recovery and relocking use fresh, separate sequences.
typedef struct {
  RGE_HW           *Hw;
  RETURN_STATUS    Status;
  UINT32           Remaining;
} RGE_IO;

STATIC
RGE_IO
Begin (
  RGE_HW *Hw
  )
{
  RGE_IO Io = { Hw, RETURN_SUCCESS, 6000000 };

  if ((Hw == NULL) || (Hw->Read == NULL) || (Hw->Write == NULL) || (Hw->Delay == NULL)) {
    Io.Status = RETURN_INVALID_PARAMETER;
  }

  return Io;
}

STATIC
VOID
Stall (
  RGE_IO *Io,
  UINT32 Us
  )
{
  if (Io->Status != RETURN_SUCCESS) {
    return;
  }

  if (Io->Remaining < Us) {
    Io->Status = RETURN_TIMEOUT;
    return;
  }

  Io->Remaining -= Us;
  Io->Hw->Delay (Io->Hw->Context, Us);
}

STATIC
UINT32
Read (
  RGE_IO *Io,
  UINT32 Offset,
  UINT8  Width
  )
{
  UINT32 Value = 0;

  if (Io->Status == RETURN_SUCCESS) {
    Io->Status = Io->Hw->Read (Io->Hw->Context, Offset, Width, &Value);
  }

  return Value;
}

STATIC
VOID
Write (
  RGE_IO *Io,
  UINT32 Offset,
  UINT8  Width,
  UINT32 Value
  )
{
  if (Io->Status == RETURN_SUCCESS) {
    Io->Status = Io->Hw->Write (Io->Hw->Context, Offset, Width, Value);
  }
}

STATIC
VOID
Update (
  RGE_IO *Io,
  UINT32 Offset,
  UINT8  Width,
  UINT32 Clear,
  UINT32 Set
  )
{
  UINT32 Value = Read (Io, Offset, Width);

  Write (Io, Offset, Width, (Value & ~Clear) | Set);
}

STATIC
VOID
Check (
  RGE_IO *Io,
  BOOLEAN Valid
  )
{
  if ((Io->Status == RETURN_SUCCESS) && !Valid) {
    Io->Status = RETURN_DEVICE_ERROR;
  }
}

STATIC
UINT32
Poll (
  RGE_IO *Io,
  UINT32 Offset,
  UINT8  Width,
  UINT32 Mask,
  UINT32 Expected,
  UINT32 Attempts,
  UINT32 Us
  )
{
  UINT32 Value;

  while ((Io->Status == RETURN_SUCCESS) && (Attempts-- != 0)) {
    Stall (Io, Us);
    Value = Read (Io, Offset, Width);
    // A removed or inaccessible endpoint must never satisfy an idle gate.
    Check (Io, Value != (MAX_UINT32 >> (32 - 8 * Width)));
    if ((Value & Mask) == Expected) {
      return Value;
    }
  }

  if (Io->Status == RETURN_SUCCESS) {
    Io->Status = RETURN_TIMEOUT;
  }

  return 0;
}

STATIC
UINT16
OcpRead (
  RGE_IO *Io,
  UINT32 Port,
  UINT16 Reg
  )
{
  Write (Io, Port, 4, (UINT32)(Reg >> 1) << 16);
  if (Port == PHY_OCP) {
    return (UINT16)Poll (Io, Port, 4, OCP_BUSY, OCP_BUSY, 20000, 1);
  }

  return (UINT16)Read (Io, Port, 4);
}

STATIC
VOID
OcpWrite (
  RGE_IO *Io,
  UINT32 Port,
  UINT16 Reg,
  UINT16 Value
  )
{
  Write (Io, Port, 4, OCP_BUSY | ((UINT32)(Reg >> 1) << 16) | Value);
  if (Port == PHY_OCP) {
    Poll (Io, Port, 4, OCP_BUSY, 0, 20000, 1);
  }
}

STATIC
VOID
OcpUpdate (
  RGE_IO *Io,
  UINT32 Port,
  UINT16 Reg,
  UINT16 Clear,
  UINT16 Set
  )
{
  UINT16 Value = OcpRead (Io, Port, Reg);

  OcpWrite (Io, Port, Reg, (UINT16)((Value & ~Clear) | Set));
}

STATIC
VOID
PhyWait (
  RGE_IO *Io,
  UINT16 Reg,
  UINT16 Mask,
  UINT16 Expected,
  UINT32 Attempts,
  UINT32 Us
  )
{
  while ((Io->Status == RETURN_SUCCESS) && (Attempts-- != 0)) {
    if ((OcpRead (Io, PHY_OCP, Reg) & Mask) == Expected) {
      return;
    }

    Stall (Io, Us);
  }

  if (Io->Status == RETURN_SUCCESS) {
    Io->Status = RETURN_TIMEOUT;
  }
}

STATIC
VOID
Chip (
  RGE_IO *Io
  )
{
  UINT32 Revision = Read (Io, TX_CONFIG, 4) & REVISION_MASK;

  if (Io->Status == RETURN_SUCCESS) {
    Check (Io, ((Revision == RGE_R26_1) || (Revision == RGE_R26_2)) &&
           (Revision == Io->Hw->Revision));
  }
}

RETURN_STATUS
RgeProbe (
  RGE_HW *Hw,
  UINT8  Mac[6]
  )
{
  RGE_IO Io = Begin (Hw);
  UINT32 Lo;
  UINT16 Hi;

  if ((Io.Status != RETURN_SUCCESS) || (Mac == NULL)) {
    return RETURN_INVALID_PARAMETER;
  }

  Hw->Revision = Read (&Io, TX_CONFIG, 4) & REVISION_MASK;
  if (Io.Status != RETURN_SUCCESS) {
    return Io.Status;
  }

  if ((Hw->Revision != RGE_R26_1) && (Hw->Revision != RGE_R26_2)) {
    return RETURN_UNSUPPORTED;
  }

  // Prefer permanent station address registers to a previous driver's IDR.
  Lo = Read (&Io, 0x19e0, 4);
  Hi = (UINT16)Read (&Io, 0x19e4, 2);
  Check (&Io, ((Lo & 1) == 0) && ((Lo | Hi) != 0));
  if (Io.Status == RETURN_SUCCESS) {
    Mac[0] = (UINT8)Lo;
    Mac[1] = (UINT8)(Lo >> 8);
    Mac[2] = (UINT8)(Lo >> 16);
    Mac[3] = (UINT8)(Lo >> 24);
    Mac[4] = (UINT8)Hi;
    Mac[5] = (UINT8)(Hi >> 8);
  }

  return Io.Status;
}

STATIC
VOID
Reset (
  RGE_IO *Io
  )
{
  UINT32 Value;

  // Mask legacy and multi-vector interrupts and close the receiver.
  Write (Io, 0x38, 4, 0);
  Write (Io, 0x0d00, 4, MAX_UINT32);
  Write (Io, 0x3c, 4, Read (Io, 0x3c, 4));
  Write (Io, 0x0d04, 4, MAX_UINT32);
  Write (Io, 0x58, 4, 0);
  Write (Io, 0x5c, 4, 0);
  Write (Io, 0x8c, 4, 0);
  Write (Io, 0xf4, 4, 0);
  Update (Io, RX_CONFIG, 4, RX_FILTERS, 0);
  Update (Io, RX_DV_GATE, 1, 0, 0x08);
  Update (Io, COMMAND, 1, 0, STOP_REQUEST);
  Check (Io, (Read (Io, COMMAND, 1) & STOP_REQUEST) != 0);
  Stall (Io, 200);

  // Both hardware drain conditions are mandatory. On timeout leave
  // StopReq asserted and keep all mappings. Never reset across a timeout.
  Poll (Io, MCU_COMMAND, 1, 0x30, 0x30, 3000, 50);
  Poll (Io, 0xe2, 2, 0x0103, 0x0103, 3000, 50);
  Value = Read (Io, COMMAND, 1);
  Write (Io, COMMAND, 1, Value & TX_RX);
  Write (Io, COMMAND, 1, RESET);
  Poll (Io, COMMAND, 1, RESET | TX_RX | STOP_REQUEST, 0, 100, 100);
  Chip (Io);
}

RETURN_STATUS
RgeStop (
  RGE_HW *Hw
  )
{
  RGE_IO Io = Begin (Hw);

  Chip (&Io);
  Reset (&Io);
  return Io.Status;
}

STATIC
VOID
MacCode (
  RGE_IO *Io,
  BOOLEAN First
  )
{
  STATIC CONST RGE_PAIR Hooks1[] = {
    { 0xfc28, 0x00fe }, { 0xfc2a, 0x4a14 }, { 0xfc2c, 0x2360 }, { 0xfc2e, 0x14a4 },
    { 0xfc30, 0x415e }, { 0xfc32, 0x41e4 }, { 0xfc34, 0x4280 }, { 0xfc36, 0x234a },
    { 0xfc48, 0x00ff }
  };
  STATIC CONST RGE_PAIR Hooks2[] = {
    { 0xfc28, 0x00fe }, { 0xfc2a, 0x55de }, { 0xfc2c, 0x14a4 }, { 0xfc2e, 0x4176 },
    { 0xfc30, 0x41fc }, { 0xfc32, 0x4298 }, { 0xfc3a, 0x234a }, { 0xfc48, 0x023f }
  };
  CONST RGE_PAIR *Code  = First ? Mac1 : Mac2;
  CONST RGE_PAIR *Hooks = First ? Hooks1 : Hooks2;
  UINTN          Count  = First ? ARRAY_SIZE (Mac1) : ARRAY_SIZE (Mac2);
  UINTN          Index;
  BOOLEAN        Match  = TRUE;

  // Disable all breakpoints before changing MCU memory.
  OcpWrite (Io, MAC_OCP, 0xfc48, 0);
  for (Index = 0xfc28; Index < 0xfc48; Index += 2) {
    OcpWrite (Io, MAC_OCP, (UINT16)Index, 0);
  }

  Stall (Io, 3000);
  OcpWrite (Io, MAC_OCP, 0xfc26, 0);
  OcpUpdate (Io, MAC_OCP, 0xe446, 3, 2);
  for (Index = 0; Index < 4; Index++) {
    if (OcpRead (Io, MAC_OCP, (UINT16)(0xf9f8 + Index * 2)) != Code[Count - 4 + Index].Value) {
      Match = FALSE;
    }
  }

  OcpUpdate (Io, MAC_OCP, 0xe446, 3, 0);
  if (!Match) {
    for (Index = 0; (Index < Count) && (Io->Status == RETURN_SUCCESS); Index++) {
      if (Index == 256) {
        OcpUpdate (Io, MAC_OCP, 0xe446, 3, 1);
      }

      OcpWrite (Io, MAC_OCP, Code[Index].Reg, Code[Index].Value);
    }

    OcpUpdate (Io, MAC_OCP, 0xe446, 3, 2);
    for (Index = 0; Index < 4; Index++) {
      OcpWrite (Io, MAC_OCP, (UINT16)(0xf9fe - Index * 2), Code[Count - 1 - Index].Value);
    }

    for (Index = 0; Index < 4; Index++) {
      Check (Io, OcpRead (Io, MAC_OCP, (UINT16)(0xf9f8 + Index * 2)) == Code[Count - 4 + Index].Value);
    }

    OcpUpdate (Io, MAC_OCP, 0xe446, 3, 0);
  }

  OcpWrite (Io, MAC_OCP, 0xfc26, 0x8000);
  Count = First ? ARRAY_SIZE (Hooks1) : ARRAY_SIZE (Hooks2);
  for (Index = 0; Index < Count; Index++) {
    OcpWrite (Io, MAC_OCP, Hooks[Index].Reg, Hooks[Index].Value);
  }
}

STATIC
VOID
ChipInit (
  RGE_IO *Io,
  BOOLEAN First
  )
{
  // OpenBSD rge_exit_oob, FIFO thresholds for MTU 1500.
  OcpWrite (Io, MAC_OCP, 0xc0bc, 0x00ff);
  Reset (Io);
  Update (Io, MCU_COMMAND, 1, 0x80, 0);
  OcpUpdate (Io, MAC_OCP, 0xe8de, 0x4000, 0);
  Poll (Io, 0xd2, 2, 0x0200, 0x0200, 10, 100);
  OcpWrite (Io, MAC_OCP, 0xc0aa, 0x107c);
  OcpWrite (Io, MAC_OCP, 0xc0a6, (14447 + 1500) >> 4);
  OcpWrite (Io, MAC_OCP, 0xc01e, 0x5555);
  Poll (Io, 0xd2, 2, 0x0200, 0x0200, 10, 100);
  if ((OcpRead (Io, MAC_OCP, 0xd42c) & 0x0100) != 0) {
    PhyWait (Io, 0xa420, 7, 2, 100, 1000);
    OcpUpdate (Io, MAC_OCP, 0xd42c, 0x0100, 0);
    OcpUpdate (Io, PHY_OCP, 0xa466, 1, 0);
    OcpUpdate (Io, PHY_OCP, 0xa468, 0x000a, 0);
  }

  Update (Io, 0x6f, 1, 0, 0xc0);
  OcpWrite (Io, PHY_OCP, MII_CONTROL, 0x1000);
  PhyWait (Io, 0xa420, 7, 3, 100, 1000);
  OcpUpdate (Io, MAC_OCP, 0xd40a, 0x0010, 0);
  MacCode (Io, First);
  Reset (Io);
}

STATIC
VOID
Patch (
  RGE_IO *Io,
  BOOLEAN Enable
  )
{
  OcpUpdate (Io, PHY_OCP, 0xb820, 0x0010, Enable ? 0x0010 : 0);
  PhyWait (Io, 0xb800, 0x0040, Enable ? 0x0040 : 0, 1000, 100);
}

STATIC
VOID
PhyCode (
  RGE_IO *Io,
  BOOLEAN First
  )
{
  CONST RGE_PAIR *Code    = First ? Phy1 : Phy2;
  UINTN          Count   = First ? ARRAY_SIZE (Phy1) : ARRAY_SIZE (Phy2);
  UINT16         Version = First ? 0x0033 : 0x0060;
  UINTN          Index;

  OcpWrite (Io, PHY_OCP, 0xa436, 0x801e);
  if (OcpRead (Io, PHY_OCP, 0xa438) == Version) {
    return;
  }

  Patch (Io, TRUE);
  for (Index = 0; (Index < Count) && (Io->Status == RETURN_SUCCESS); Index++) {
    if (First && (Index == 6989)) {
      Patch (Io, FALSE);
      Patch (Io, TRUE);
    }

    OcpWrite (Io, PHY_OCP, Code[Index].Reg, Code[Index].Value);
  }

  Patch (Io, FALSE);
  OcpWrite (Io, PHY_OCP, 0xa436, 0x801e);
  OcpWrite (Io, PHY_OCP, 0xa438, Version);
  OcpWrite (Io, PHY_OCP, 0xa436, 0x801e);
  Check (Io, OcpRead (Io, PHY_OCP, 0xa438) == Version);
}

STATIC
VOID
Tune (
  RGE_IO           *Io,
  CONST RGE_TUNING *Table,
  UINTN            Count
  )
{
  UINTN Index;

  for (Index = 0; (Index < Count) && (Io->Status == RETURN_SUCCESS); Index++) {
    if (Table[Index].Clear == MAX_UINT16) {
      OcpWrite (Io, PHY_OCP, Table[Index].Reg, Table[Index].Set);
    } else {
      OcpUpdate (Io, PHY_OCP, Table[Index].Reg, Table[Index].Clear, Table[Index].Set);
    }
  }
}

STATIC
VOID
PhyTune (
  RGE_IO *Io,
  BOOLEAN First
  )
{
  PhyCode (Io, First);
  if (First) {
    Tune (Io, Tune1, ARRAY_SIZE (Tune1));
    Patch (Io, TRUE);
    Tune (Io, Tune1Patch, ARRAY_SIZE (Tune1Patch));
    Patch (Io, FALSE);
    Tune (Io, Tune1After, ARRAY_SIZE (Tune1After));
  } else {
    Tune (Io, Tune2, ARRAY_SIZE (Tune2));
  }
}

STATIC
VOID
PhyInit (
  RGE_IO *Io,
  BOOLEAN First
  )
{
  OcpUpdate (Io, PHY_OCP, MII_ADVERTISE, 0x01e0, 0);
  OcpUpdate (Io, PHY_OCP, MII_GIGABIT, 0x0300, 0);
  OcpUpdate (Io, PHY_OCP, 0xa5d4, 0x0180, 0);
  OcpWrite (Io, PHY_OCP, MII_CONTROL, 0x9200);
  PhyWait (Io, MII_CONTROL, 0x8000, 0, 2500, 1000);

  PhyTune (Io, First);

  // Disable EEE and advanced EEE for polled operation.
  OcpUpdate (Io, PHY_OCP, 0xa5b4, 0x8000, 0);
  OcpUpdate (Io, MAC_OCP, 0xe040, 0x0003, 0);
  OcpUpdate (Io, PHY_OCP, 0xa5d0, 0x0006, 0);
  OcpUpdate (Io, PHY_OCP, 0xa6d4, 0x0003, 0);
  OcpUpdate (Io, PHY_OCP, 0xa6d8, 0x0010, 0);
  OcpUpdate (Io, PHY_OCP, 0xa428, 0x0080, 0);
  OcpUpdate (Io, PHY_OCP, 0xa4a2, 0x0200, 0);
  OcpUpdate (Io, MAC_OCP, 0xe052, 0x0001, 0);
  OcpUpdate (Io, PHY_OCP, 0xa442, 0x3000, 0);
  OcpUpdate (Io, PHY_OCP, 0xa430, 0x8000, 0);
}

STATIC
VOID
Ring (
  RGE_IO *Io,
  UINT32 Offset,
  UINT64 Address
  )
{
  Write (Io, Offset, 4, (UINT32)Address);
  Write (Io, Offset + 4, 4, (UINT32)(Address >> 32));
  Check (Io, Read (Io, Offset, 4) == (UINT32)Address);
  Check (Io, Read (Io, Offset + 4, 4) == (UINT32)(Address >> 32));
}

STATIC
VOID
Configure (
  RGE_IO      *Io,
  UINT64      Tx,
  UINT64      Rx,
  CONST UINT8 Mac[6]
  )
{
  UINT32 Lo = Mac[0] | (Mac[1] << 8) | (Mac[2] << 16) | ((UINT32)Mac[3] << 24);
  UINT16 Hi = (UINT16)(Mac[4] | (Mac[5] << 8));
  UINT32 Index;

  Write (Io, 0, 4, Lo);
  Write (Io, 4, 4, Hi);
  Check (Io, Read (Io, 0, 4) == Lo);
  Check (Io, Read (Io, 4, 2) == Hi);
  Write (Io, 0x6048, 2, 1500 + 14 + 32);
  Ring (Io, 0xe4, Rx);
  Ring (Io, 0x20, Tx);

  // One queue. No RX filters until SNP requests them. Disable RSS,
  // use V2 descriptors in both directions and keep FCS in the RX buffer.
  Write (Io, RX_CONFIG, 4, 0x40200d00);
  Write (Io, TX_CONFIG, 4, 0x03000700);
  Write (Io, 0x4500, 4, 0);
  Update (Io, 0x4800, 2, 0x001c, 0);
  Update (Io, 0x52, 1, 0x10, 0);
  OcpWrite (Io, MAC_OCP, 0xc140, 0xffff);
  OcpWrite (Io, MAC_OCP, 0xc142, 0xffff);
  OcpUpdate (Io, MAC_OCP, 0xeb58, 3, 2);
  Update (Io, 0xd8, 1, 1, 2);

  OcpUpdate (Io, MAC_OCP, 0xe614, 0x0700, 0x0300);
  OcpUpdate (Io, MAC_OCP, 0xe63e, 0x0c00, 0);
  OcpUpdate (Io, MAC_OCP, 0xe63e, 0x0030, 0x0020);
  OcpUpdate (Io, MAC_OCP, 0xc0b4, 1, 0);
  OcpUpdate (Io, MAC_OCP, 0xc0b4, 0, 1);
  OcpUpdate (Io, MAC_OCP, 0xc0b4, 0, 0x000c);
  OcpUpdate (Io, MAC_OCP, 0xeb6a, 0x00ff, 0x0033);
  OcpUpdate (Io, MAC_OCP, 0xeb50, 0x03e0, 0x0040);
  OcpUpdate (Io, MAC_OCP, 0xe056, 0x00f0, 0);
  Write (Io, 0x57, 1, 0x10);
  OcpUpdate (Io, MAC_OCP, 0xe040, 0x1000, 0);
  OcpUpdate (Io, MAC_OCP, 0xea1c, 0x0003, 0x0001);
  OcpWrite (Io, MAC_OCP, 0xe0c0, 0x4000);
  OcpUpdate (Io, MAC_OCP, 0xe052, 0, 0x0060);
  OcpUpdate (Io, MAC_OCP, 0xe052, 0x0088, 0);
  OcpUpdate (Io, MAC_OCP, 0xd430, 0x0fff, 0x045f);
  Update (Io, 0xd0, 1, 0, 0xc0);
  Update (Io, RX_DV_GATE, 1, 0, 0x40);
  OcpUpdate (Io, MAC_OCP, 0xe080, 0x0002, 0);
  OcpUpdate (Io, MAC_OCP, 0xea1c, 0x0304, 0);
  OcpUpdate (Io, MAC_OCP, 0xeb54, 0, 1);
  Stall (Io, 1);
  OcpUpdate (Io, MAC_OCP, 0xeb54, 1, 0);
  Update (Io, 0x1880, 2, 0x0030, 0);

  // Polling only. Do not inherit an interrupt moderation mode.
  Update (Io, 0x34, 1, 0x17, 0);
  for (Index = 0; Index < 32; Index++) {
    Write (Io, 0x0a00 + Index * 4, 4, 0);
  }

  Write (Io, 0x7a, 2, 0);
  OcpUpdate (Io, MAC_OCP, 0xc0ac, 0, 0x1f80);
  OcpWrite (Io, MAC_OCP, 0xe098, 0xc302);
  OcpUpdate (Io, MAC_OCP, 0xe032, 3, 0);
  OcpUpdate (Io, MAC_OCP, 0xe092, 0x00ff, 0);
  Update (Io, 0xe0, 2, 0x0020, 0);
  Write (Io, 0xda, 2, 0x8000 | (1500 + 14 + 4 + 4));
  Update (Io, RX_DV_GATE, 1, 0x08, 0);
  Check (Io, (Read (Io, RX_CONFIG, 4) & (0x01000000 | RX_FILTERS)) == 0);
  Check (Io, (Read (Io, 0xd8, 1) & 3) == 2);
  Check (Io, (OcpRead (Io, MAC_OCP, 0xeb58) & 3) == 2);
  Check (Io, (Read (Io, TX_CONFIG, 4) & 0x40) == 0); // No TX no-close.
  Check (Io, (Read (Io, 0x4800, 2) & 0x001c) == 0);
}

RETURN_STATUS
RgeInit (
  RGE_HW      *Hw,
  UINT64      Tx,
  UINT64      Rx,
  CONST UINT8 Mac[6]
  )
{
  RGE_IO Io   = Begin (Hw);
  RGE_IO Lock = Begin (Hw);
  UINT32 Config;
  BOOLEAN First;

  if ((Io.Status != RETURN_SUCCESS) || (Mac == NULL) || ((Mac[0] & 1) != 0) ||
      (((Tx | Rx) & (RGE_ALIGN - 1)) != 0) ||
      (Tx > MAX_UINT64 - (RGE_TX_COUNT * 16 - 1)) ||
      (Rx > MAX_UINT64 - (RGE_RX_COUNT * 16 - 1)) ||
      ((Tx <= Rx) ? (Rx - Tx < RGE_TX_COUNT * 16) : (Tx - Rx < RGE_RX_COUNT * 16))) {
    return RETURN_INVALID_PARAMETER;
  }

  First = Hw->Revision == RGE_R26_1;
  Chip (&Io);
  ChipInit (&Io, First);
  PhyInit (&Io, First);
  Config = Read (&Io, EE_COMMAND, 1) & ~CONFIG_WRITE;
  if (Io.Status != RETURN_SUCCESS) {
    return Io.Status;
  }

  Write (&Io, EE_COMMAND, 1, Config | CONFIG_WRITE);
  Check (&Io, (Read (&Io, EE_COMMAND, 1) & CONFIG_WRITE) == CONFIG_WRITE);
  Configure (&Io, Tx, Rx, Mac);
  Write (&Lock, EE_COMMAND, 1, Config);
  Check (&Lock, (Read (&Lock, EE_COMMAND, 1) & CONFIG_WRITE) == 0);
  if (Io.Status != RETURN_SUCCESS) {
    return Io.Status;
  }

  if (Lock.Status != RETURN_SUCCESS) {
    return Lock.Status;
  }

  // Disable Gigabit Lite, advertise copper modes and restart negotiation.
  Stall (&Io, 10);
  OcpUpdate (&Io, PHY_OCP, 0xa428, 0x0200, 0);
  OcpUpdate (&Io, PHY_OCP, 0xa5ea, 7, 0);
  OcpWrite (&Io, PHY_OCP, MII_ADVERTISE, 0x0de0);
  OcpWrite (&Io, PHY_OCP, MII_GIGABIT, 0x0300);
  OcpUpdate (&Io, PHY_OCP, 0xa5d4, 0, 0x0180);
  OcpWrite (&Io, PHY_OCP, MII_CONTROL, 0x9200);
  PhyWait (&Io, MII_CONTROL, 0x8000, 0, 2500, 1000);
  Chip (&Io);
  Check (&Io, (Read (&Io, COMMAND, 1) & (STOP_REQUEST | RESET | TX_RX)) == 0);
  return Io.Status;
}

RETURN_STATUS
RgeStart (
  RGE_HW *Hw
  )
{
  RGE_IO Io = Begin (Hw);

  Chip (&Io);
  Write (&Io, COMMAND, 1, TX_RX);
  Check (&Io, (Read (&Io, COMMAND, 1) & (STOP_REQUEST | RESET | TX_RX)) == TX_RX);
  return Io.Status;
}

RETURN_STATUS
RgeFilters (
  RGE_HW  *Hw,
  BOOLEAN Unicast,
  BOOLEAN Broadcast,
  BOOLEAN AllMulticast
  )
{
  RGE_IO Io = Begin (Hw);
  UINT32 Hash = AllMulticast ? MAX_UINT32 : 0;
  UINT32 Mask = (Unicast ? 2U : 0) | (Broadcast ? 8U : 0) | (AllMulticast ? 4U : 0);

  Chip (&Io);
  Write (&Io, 8, 4, Hash);
  Write (&Io, 12, 4, Hash);
  Update (&Io, RX_CONFIG, 4, RX_FILTERS, Mask);
  Check (&Io, (Read (&Io, RX_CONFIG, 4) & RX_FILTERS) == Mask);
  return Io.Status;
}

RETURN_STATUS
RgeLink (
  RGE_HW  *Hw,
  BOOLEAN *Up
  )
{
  RGE_IO Io = Begin (Hw);
  UINT32 Value;

  if (Up == NULL) {
    return RETURN_INVALID_PARAMETER;
  }

  *Up = FALSE;
  Value = Read (&Io, 0x6c, 2);
  Check (&Io, Value != MAX_UINT16);
  if (Io.Status == RETURN_SUCCESS) {
    *Up = (Value & 2) != 0;
  }

  return Io.Status;
}

RETURN_STATUS
RgeKick (
  RGE_HW *Hw
  )
{
  RGE_IO Io = Begin (Hw);

  Write (&Io, 0x90, 2, 1);
  return Io.Status;
}
