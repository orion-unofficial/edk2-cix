/** @file
  Translate Orion Setup to the CIX SE's existing BSET record.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include "FirmwareUpdate.h"
#include <PlatformSetupVar.h>
#include <Protocol/OrionDdrSetup.h>

#define CDCB_OFFSET      0x20
#define CDCB_HEADER      0x40
#define CDCB_BLOCK_HEAD  0x10
#define CDCB_BSET_ID     0x1007
#define CDCB_FEAT_ID     0x1002
#define CDCB_CONF_ID     0x1001
#define DDR_AUTO         0xff
#define NO_SELECTOR      MAX_UINT16

typedef struct {
  UINT16    Offset;
  UINT16    Selector;
  UINT8     BsetOffset;
  UINT8     Min;
  UINT8     Max;
  UINT8     PriorityMode;
} DDR_FIELD;

#define DDR_FIELD_ENTRY(Member, Flash, Low, High, Mode) \
  { OFFSET_OF (PLATFORM_SETUP_DATA, Member), NO_SELECTOR, (Flash), (Low), (High), (Mode) }

#define DDR_OVERRIDE_ENTRY(Member, Flash, High, Mode) \
  { OFFSET_OF (PLATFORM_SETUP_DATA, Member), OFFSET_OF (PLATFORM_SETUP_DATA, Member ## Override), \
    (Flash), 0, (High), (Mode) }

// BSET keeps the inactive priority group's bytes. A cleared manual selector
// writes the corresponding Auto sentinel without disturbing the FEAT default.
STATIC CONST DDR_FIELD  mFields[] = {
  DDR_FIELD_ENTRY (WckAlwaysOn,      0x12, 0,  1, DDR_AUTO),
  DDR_FIELD_ENTRY (DataMask,         0x13, 0,  1, DDR_AUTO),
  DDR_FIELD_ENTRY (RfmEn,            0x14, 0,  1, DDR_AUTO),
  DDR_FIELD_ENTRY (AutoPrechargeEn,  0x15, 0,  1, DDR_AUTO),
  DDR_FIELD_ENTRY (PbrEn,            0x16, 0,  1, DDR_AUTO),
  DDR_FIELD_ENTRY (PortPriority,     0x17, 0,  1, DDR_AUTO),
  DDR_OVERRIDE_ENTRY (BdwP0,         0x18,   100, 1),
  DDR_OVERRIDE_ENTRY (BdwP1,         0x19,   100, 1),
  DDR_FIELD_ENTRY (MbistEn,          0x1a, 0,  2, DDR_AUTO),
  DDR_FIELD_ENTRY (MbistMode,        0x1b, 0,  3, DDR_AUTO),
  DDR_FIELD_ENTRY (MemEyeScan,       0x1c, 0,  1, DDR_AUTO),
  DDR_FIELD_ENTRY (MemBreakPoint,    0x1d, 0,  1, DDR_AUTO),
  DDR_FIELD_ENTRY (MemHarvesting,    0x1e, 1, 15, DDR_AUTO),
  DDR_FIELD_ENTRY (MemWrLEcc,        0x1f, 0,  1, DDR_AUTO),
  DDR_FIELD_ENTRY (MemRdLEcc,        0x20, 0,  1, DDR_AUTO),
  DDR_OVERRIDE_ENTRY (MemRPriorityP0, 0x21,   7, 0),
  DDR_OVERRIDE_ENTRY (MemWPriorityP0, 0x22,   7, 0),
  DDR_FIELD_ENTRY (MemBdwOvflowP0,    0x23, 0,  1, 1),
  DDR_OVERRIDE_ENTRY (MemRPriorityP1, 0x24,   7, 0),
  DDR_OVERRIDE_ENTRY (MemWPriorityP1, 0x25,   7, 0),
  DDR_FIELD_ENTRY (MemBdwOvflowP1,    0x26, 0,  1, 1),
  DDR_FIELD_ENTRY (MemWrDbi,         0x29, 0,  1, DDR_AUTO),
  DDR_FIELD_ENTRY (MemRdDbi,         0x2a, 0,  1, DDR_AUTO),
  DDR_FIELD_ENTRY (MemIEcc,          0x2b, 0,  1, DDR_AUTO),
};

STATIC BOOLEAN  mWriteIndeterminate;

STATIC
UINT16
ReadWord (
  IN CONST UINT8  *Bytes
  )
{
  return (UINT16)(Bytes[0] | (Bytes[1] << 8));
}

STATIC
UINT8
SumBytes (
  IN CONST UINT8  *Bytes,
  IN UINTN        Count
  )
{
  UINT8  Sum;

  Sum = 0;
  while (Count-- != 0) {
    Sum += *Bytes++;
  }
  return Sum;
}

STATIC
EFI_STATUS
FindBset (
  IN  CONST UINT8  *Sector,
  IN  UINTN        Length,
  OUT UINT16       *BsetOffset
  )
{
  CONST UINT8  *Header;
  CONST UINT8  *Block;
  UINTN        DirectoryEnd;
  UINTN        Total;
  UINTN        Index;
  UINTN        Other;
  UINTN        Start;
  UINTN        End;
  UINTN        Span;
  UINTN        Previous;
  UINTN        PreviousSpan;
  UINTN        Byte;
  UINT16       Id;
  UINT16       Major;
  UINT16       Minor;
  UINT32       FeatureHash;
  BOOLEAN      HasFeature;

  *BsetOffset = 0;
  if ((Length < CDCB_OFFSET + CDCB_HEADER) || (Length > SIZE_4KB)) {
    return EFI_COMPROMISED_DATA;
  }
  Header = Sector + CDCB_OFFSET;
  if (CompareMem (Header, "CDCB", 4) != 0) {
    return EFI_COMPROMISED_DATA;
  }
  Major = ReadWord (Header + 8);
  Minor = ReadWord (Header + 10);
  if (!(((Major == 1) && (Minor == 6)) || ((Major == 2) && (Minor == 0)))) {
    return EFI_UNSUPPORTED;
  }
  Total = ReadWord (Header + 0x12);
  DirectoryEnd = CDCB_HEADER + Header[0xe] * 4;
  if ((ReadWord (Header + 0xc) != CDCB_HEADER) || (Header[0x10] != CDCB_HEADER) ||
      (DirectoryEnd > Total) || (Total > Length - CDCB_OFFSET) ||
      (SumBytes (Header, CDCB_HEADER) != 0xff)) {
    return EFI_COMPROMISED_DATA;
  }
  FeatureHash = 5381;
  HasFeature = FALSE;
  for (Index = CDCB_HEADER; Index < DirectoryEnd; Index += 4) {
    Id = ReadWord (Header + Index);
    Start = ReadWord (Header + Index + 2);
    if ((Start < DirectoryEnd) || ((Start & 15) != 0) || (Start > Total) ||
        (Total - Start < CDCB_BLOCK_HEAD)) {
      return EFI_COMPROMISED_DATA;
    }
    Block = Header + Start;
    Span = ReadWord (Block + 8);
    End = Start + ((Span + 15) & ~(UINTN)15);
    if ((Span < CDCB_BLOCK_HEAD) || (End > Total) || (Block[11] != 0) ||
        (SumBytes (Block, Span) != 0xff)) {
      return EFI_COMPROMISED_DATA;
    }
    for (Other = CDCB_HEADER; Other < Index; Other += 4) {
      Previous = ReadWord (Header + Other + 2);
      PreviousSpan = (ReadWord (Header + Previous + 8) + 15) & ~(UINTN)15;
      if ((Start < Previous + PreviousSpan) && (Previous < End)) {
        return EFI_COMPROMISED_DATA;
      }
    }
    if (Id == CDCB_BSET_ID) {
      if ((*BsetOffset != 0) || (Span != ORION_DDR_BSET_SIZE) ||
          (ReadWord (Block + 12) != 0xffff) || (CompareMem (Block, "BSET", 4) != 0)) {
        return EFI_COMPROMISED_DATA;
      }
      *BsetOffset = (UINT16)(CDCB_OFFSET + Start);
    } else if (Id == CDCB_FEAT_ID) {
      if ((Span != 0x2c) || (CompareMem (Block, "FEAT", 4) != 0)) {
        return EFI_COMPROMISED_DATA;
      }
      HasFeature = TRUE;
      for (Byte = Start; Byte < End; Byte++) {
        FeatureHash = FeatureHash * 33 + Header[Byte];
      }
    } else if ((Id == CDCB_CONF_ID) && ((Span != 0x18) || (CompareMem (Block, "CONF", 4) != 0))) {
      return EFI_COMPROMISED_DATA;
    }
  }
  if ((*BsetOffset == 0) || !HasFeature || (FeatureHash != ReadUnaligned32 ((CONST UINT32 *)(Sector + 0xc)))) {
    return EFI_COMPROMISED_DATA;
  }
  return EFI_SUCCESS;
}

STATIC
VOID
ImportBset (
  IN     CONST UINT8  *Bset,
  IN OUT UINT8        *Setup
  )
{
  UINTN            Index;
  UINT8            Value;
  CONST DDR_FIELD  *Field;

  CopyMem (Setup + OFFSET_OF (PLATFORM_SETUP_DATA, MemFreq), Bset + 0x10, sizeof (UINT16));
  for (Index = 0; Index < ARRAY_SIZE (mFields); Index++) {
    Field = &mFields[Index];
    Value = Bset[Field->BsetOffset];
    if (Field->Selector == NO_SELECTOR) {
      Setup[Field->Offset] = Value;
    } else {
      Setup[Field->Selector] = (UINT8)(Value != DDR_AUTO);
      if (Value != DDR_AUTO) {
        Setup[Field->Offset] = Value;
      }
    }
  }
}

STATIC
EFI_STATUS
ExportBset (
  IN     CONST PLATFORM_SETUP_DATA  *Setup,
  IN OUT UINT8                      *Bset
  )
{
  STATIC CONST UINT16  Frequencies[] = { 800, 1067, 1375, 1600, 1867, 2133, 2400, 2750, 3000, 3200, 0xffff };
  CONST UINT8          *Bytes;
  CONST DDR_FIELD      *Field;
  UINTN                Index;
  UINT16               Frequency;
  UINT8                Value;

  Bytes = (CONST UINT8 *)Setup;
  Frequency = ReadWord (Bytes + OFFSET_OF (PLATFORM_SETUP_DATA, MemFreq));
  if (Frequency != ReadWord (Bset + 0x10)) {
    for (Index = 0; Index < ARRAY_SIZE (Frequencies); Index++) {
      if (Frequency == Frequencies[Index]) {
        break;
      }
    }
    if (Index == ARRAY_SIZE (Frequencies)) {
      return EFI_INVALID_PARAMETER;
    }
    CopyMem (Bset + 0x10, Bytes + OFFSET_OF (PLATFORM_SETUP_DATA, MemFreq), sizeof (UINT16));
  }
  for (Index = 0; Index < ARRAY_SIZE (mFields); Index++) {
    Field = &mFields[Index];
    if ((Field->PriorityMode != DDR_AUTO) && (Field->PriorityMode != Setup->PortPriority)) {
      continue;
    }
    Value = Bytes[Field->Offset];
    if (Field->Selector != NO_SELECTOR) {
      if (Bytes[Field->Selector] > 1) {
        return EFI_INVALID_PARAMETER;
      }
      if (Bytes[Field->Selector] == 0) {
        Value = DDR_AUTO;
      }
    }
    if ((Value != Bset[Field->BsetOffset]) && (Value != DDR_AUTO) &&
        ((Value < Field->Min) || (Value > Field->Max))) {
      return EFI_INVALID_PARAMETER;
    }
    Bset[Field->BsetOffset] = Value;
  }
  Bset[10] = 0;
  Bset[10] = (UINT8)(0xff - SumBytes (Bset, ORION_DDR_BSET_SIZE));
  return EFI_SUCCESS;
}

STATIC
EFI_STATUS
ReadSector (
  OUT UINT8               *Sector,
  OUT ORION_DDR_SNAPSHOT  *Snapshot
  )
{
  EFI_STATUS  Status;
  UINT16      Result;

  Result = CixLocateDdrConfigSector (&Snapshot->Address, &Snapshot->Length);
  if (Result != ((FIRMWARE_TYPE_MEM_CONF << 8) | FIRMWARE_RET_SUCCESS)) {
    DEBUG ((DEBUG_ERROR, "DDR: SPI directory status %04x\n", Result));
    return EFI_DEVICE_ERROR;
  }
  Status = CixFlashReadWrapper (Snapshot->Address, SIZE_4KB, Sector);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  Status = FindBset (Sector, Snapshot->Length, &Snapshot->BlockOffset);
  if (!EFI_ERROR (Status)) {
    CopyMem (Snapshot->Bset, Sector + Snapshot->BlockOffset, sizeof (Snapshot->Bset));
  }
  return Status;
}

STATIC
EFI_STATUS
EFIAPI
LoadDdrSetup (
  IN OUT VOID                *Setup,
  IN     UINTN               SetupSize,
  OUT    ORION_DDR_SNAPSHOT  *Snapshot
  )
{
  UINT8       *Sector;
  EFI_STATUS  Status;

  if ((Setup == NULL) || (Snapshot == NULL) || (SetupSize != sizeof (PLATFORM_SETUP_DATA))) {
    return EFI_INVALID_PARAMETER;
  }

  Sector = AllocatePool (SIZE_4KB);
  if (Sector == NULL) {
    return EFI_OUT_OF_RESOURCES;
  }
  Status = ReadSector (Sector, Snapshot);
  if (!EFI_ERROR (Status)) {
    ImportBset (Snapshot->Bset, Setup);
  }
  FreePool (Sector);
  return Status;
}

STATIC
EFI_STATUS
EFIAPI
StoreDdrSetup (
  IN  CONST VOID                *Setup,
  IN  UINTN                     SetupSize,
  IN  CONST ORION_DDR_SNAPSHOT  *Snapshot,
  OUT ORION_DDR_WRITE_STATE     *State
  )
{
  ORION_DDR_SNAPSHOT  Current;
  UINT8               *Old;
  UINT8               *New;
  UINT8               *Readback;
  UINT8               Result;
  EFI_STATUS          Status;

  if (State == NULL) {
    return EFI_INVALID_PARAMETER;
  }
  *State = OrionDdrUnchanged;
  if ((Setup == NULL) || (Snapshot == NULL) || (SetupSize != sizeof (PLATFORM_SETUP_DATA))) {
    return EFI_INVALID_PARAMETER;
  }
  if (mWriteIndeterminate) {
    *State = OrionDdrIndeterminate;
    return EFI_ABORTED;
  }

  Old = AllocatePool (3 * SIZE_4KB);
  if (Old == NULL) {
    return EFI_OUT_OF_RESOURCES;
  }
  New = Old + SIZE_4KB;
  Readback = New + SIZE_4KB;
  Status = ReadSector (Old, &Current);
  if (EFI_ERROR (Status)) {
    goto Done;
  }
  if ((Current.Address != Snapshot->Address) || (Current.Length != Snapshot->Length) ||
      (Current.BlockOffset != Snapshot->BlockOffset) ||
      (CompareMem (Current.Bset, Snapshot->Bset, sizeof (Current.Bset)) != 0)) {
    Status = EFI_MEDIA_CHANGED;
    goto Done;
  }

  CopyMem (New, Old, SIZE_4KB);
  Status = ExportBset (Setup, New + Current.BlockOffset);
  if (EFI_ERROR (Status) || (CompareMem (New, Old, SIZE_4KB) == 0)) {
    goto Done;
  }

  Result = CixFlashWriteWrapper (FIRMWARE_TYPE_MEM_CONF, New, SIZE_4KB, 0, Current.Address);
  Status = CixFlashReadWrapper (Current.Address, SIZE_4KB, Readback);
  if (EFI_ERROR (Status)) {
    *State = OrionDdrIndeterminate;
  } else if (CompareMem (Readback, New, SIZE_4KB) == 0) {
    *State = OrionDdrVerifiedNew;
  } else if (CompareMem (Readback, Old, SIZE_4KB) != 0) {
    *State = OrionDdrIndeterminate;
  }
  if (*State == OrionDdrIndeterminate) {
    mWriteIndeterminate = TRUE;
  }
  if ((Result != FIRMWARE_RET_SUCCESS) || (*State != OrionDdrVerifiedNew)) {
    DEBUG ((DEBUG_ERROR, "DDR: flash write status %02x, readback %r, state %u\n", Result, Status, *State));
    Status = EFI_DEVICE_ERROR;
  }

Done:
  FreePool (Old);
  return Status;
}

ORION_DDR_SETUP_PROTOCOL  gOrionDdrSetup = { LoadDdrSetup, StoreDdrSetup };
