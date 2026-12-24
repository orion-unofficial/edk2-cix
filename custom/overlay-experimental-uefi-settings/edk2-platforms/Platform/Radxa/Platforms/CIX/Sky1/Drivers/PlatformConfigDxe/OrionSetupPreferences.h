/** @file
  Config access for the optional Orion Setup preferences.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#ifndef ORION_SETUP_PREFERENCES_H_
#define ORION_SETUP_PREFERENCES_H_

#include "../../../../../../CIX/Sky1/Include/OrionPcieSmmuSetup.h"
#include "../../Include/ExperimentalConsoleModeSetupVar.h"
#include "../../Include/ExperimentalPcieSrIovSetupVar.h"

// Each question edits only byte zero. Keep the existing EFI variable layouts.
typedef union {
  ORION_PCIE_SMMU_DATA_V1               Smmu;
  EXPERIMENTAL_CONSOLE_MODE_SETUP_DATA  Console;
  EXPERIMENTAL_PCIE_SRIOV_SETUP_DATA    Sriov;
  UINT8                                 Value;
} ORION_PREFERENCE_DATA;

typedef struct {
  EFI_GUID    Guid;
  CHAR16      *Name;
  UINTN       Size;
  UINT8       Default;
  UINT8       Maximum;
} ORION_PREFERENCE;

STATIC ORION_PREFERENCE  mOrionPreferences[] = {
  {
    ORION_PCIE_SMMU_SETUP_GUID, L"OrionPcieSmmuV1",
    sizeof (ORION_PCIE_SMMU_DATA_V1), 1, 1
  },
  {
    EXPERIMENTAL_CONSOLE_MODE_SETUP_VARIABLE_GUID, EXPERIMENTAL_CONSOLE_MODE_SETUP_VAR_NAME,
    sizeof (EXPERIMENTAL_CONSOLE_MODE_SETUP_DATA),
    EXPERIMENTAL_CONSOLE_TEXT_MODE_80X25, EXPERIMENTAL_CONSOLE_TEXT_MODE_100X31
  },
#ifdef ORION_SETUP_SRIOV
  {
    EXPERIMENTAL_PCIE_SRIOV_SETUP_VARIABLE_GUID, EXPERIMENTAL_PCIE_SRIOV_SETUP_VAR_NAME,
    sizeof (EXPERIMENTAL_PCIE_SRIOV_SETUP_DATA), 1, 1
  },
#endif
};

STATIC
EFI_STATUS
ReadOrionPreference (
  IN  ORION_PREFERENCE       *Preference,
  OUT ORION_PREFERENCE_DATA  *Data
  )
{
  EFI_STATUS  Status;
  UINTN       Size;
  UINT32      Attributes;

  ZeroMem (Data, sizeof (*Data));
  Size   = Preference->Size;
  Status = gRT->GetVariable (Preference->Name, &Preference->Guid, &Attributes, &Size, Data);
  if ((Status == EFI_BUFFER_TOO_SMALL) ||
      (!EFI_ERROR (Status) && ((Size != Preference->Size) || (Attributes != ORION_SETUP_ATTRIBUTES) ||
                               (Data->Value > Preference->Maximum))))
  {
    return EFI_COMPROMISED_DATA;
  }

  return Status;
}

// LoadStorage substitutes IFR defaults when extraction fails. Do not let
// those defaults overwrite retained settings on a later successful read.
// A fresh successful extraction clears the error for that store.
STATIC EFI_STATUS  mPreferenceLoadStatus[ARRAY_SIZE (mOrionPreferences)];
STATIC EFI_STATUS  mOpRomLoadStatus;

// PlatformSetupVar is submitted first. Detect unreadable or incompatible
// optional stores before committing an unrelated edit. Subsequent SetVariable
// failures remain independent and must still be reported by each route.
STATIC
EFI_STATUS
CheckOrionPreferences (
  VOID
  )
{
  ORION_PREFERENCE_DATA    Data;
  ORION_X86_OPROM_DATA_V1  OpRom;
  EFI_STATUS               Status;
  UINTN                    Index;

  for (Index = 0; Index < ARRAY_SIZE (mOrionPreferences); Index++) {
    if (EFI_ERROR (mPreferenceLoadStatus[Index])) {
      return mPreferenceLoadStatus[Index];
    }

    Status = ReadOrionPreference (&mOrionPreferences[Index], &Data);
    if (EFI_ERROR (Status) && (Status != EFI_NOT_FOUND)) {
      return Status;
    }
  }

  if (FixedPcdGetBool (PcdOrionX86OpRomSetupEnable)) {
    if (EFI_ERROR (mOpRomLoadStatus)) {
      return mOpRomLoadStatus;
    }

    Status = ReadOrionX86OpRomSetup (&OpRom);
    if (EFI_ERROR (Status) && (Status != EFI_NOT_FOUND)) {
      return Status;
    }
  }

  return EFI_SUCCESS;
}

// The browser submits unedited stores too. The generic EFI router requires
// an existing variable, so use a buffer store with the consumer's implicit
// default until the user actually changes that preference.
STATIC
EFI_STATUS
AccessOrionPreference (
  IN  ORION_PREFERENCE  *Preference,
  IN  CONST EFI_STRING  Config,
  OUT EFI_STRING        *Progress,
  OUT EFI_STRING        *Results OPTIONAL
  )
{
  EFI_HII_CONFIG_ROUTING_PROTOCOL  *Routing;
  EFI_STATUS                       Status;
  UINTN                            Size;
  ORION_PREFERENCE_DATA            Current;
  ORION_PREFERENCE_DATA            Updated;
  EFI_STRING                       FullRequest;
  EFI_STRING                       FullProgress;

  Status = gBS->LocateProtocol (&gEfiHiiConfigRoutingProtocolGuid, NULL, (VOID **)&Routing);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  Status = ReadOrionPreference (Preference, &Current);
  if (Status == EFI_NOT_FOUND) {
    Current.Value = Preference->Default;
  } else if (EFI_ERROR (Status)) {
    return Status;
  }

  if (Results != NULL) {
    if (StrStr (Config, L"&OFFSET=") != NULL) {
      return Routing->BlockToConfig (Routing, Config, (UINT8 *)&Current, Preference->Size, Results, Progress);
    }

    Size        = StrSize (Config) + sizeof (L"&OFFSET=0000&WIDTH=0000");
    FullRequest = AllocatePool (Size);
    if (FullRequest == NULL) {
      return EFI_OUT_OF_RESOURCES;
    }

    UnicodeSPrint (FullRequest, Size, L"%s&OFFSET=0000&WIDTH=%04x", Config, (UINT32)Preference->Size);
    Status = Routing->BlockToConfig (Routing, FullRequest, (UINT8 *)&Current, Preference->Size, Results, &FullProgress);
    FreePool (FullRequest);
    if (EFI_ERROR (Status)) {
      return Status;
    }
  } else {
    Size          = Preference->Size;
    Updated       = Current;
    Updated.Value = MAX_UINT8;
    Status        = Routing->ConfigToBlock (Routing, Config, (UINT8 *)&Updated, &Size, Progress);
    *Progress     = Config;
    if (EFI_ERROR (Status)) {
      return Status;
    }

    if ((Updated.Value > Preference->Maximum) ||
        (CompareMem ((UINT8 *)&Updated + 1, (UINT8 *)&Current + 1, Preference->Size - 1) != 0))
    {
      return EFI_INVALID_PARAMETER;
    }

    if (Updated.Value != Current.Value) {
      Status = gRT->SetVariable (Preference->Name, &Preference->Guid, ORION_SETUP_ATTRIBUTES, Preference->Size, &Updated);
      if (EFI_ERROR (Status)) {
        return Status;
      }

      Status = ReadOrionPreference (Preference, &Current);
      if (EFI_ERROR (Status) || (CompareMem (&Current, &Updated, Preference->Size) != 0)) {
        return EFI_DEVICE_ERROR;
      }

      EfiEventGroupSignal (&gSetupSaveVariableCallBackGuid);
    }
  }

  *Progress = Config + StrLen (Config);
  return EFI_SUCCESS;
}

STATIC
EFI_STATUS
OrionPreferenceConfig (
  IN  CONST EFI_STRING  Config,
  OUT EFI_STRING        *Progress,
  OUT EFI_STRING        *Results OPTIONAL
  )
{
  UINTN             Index;
  ORION_PREFERENCE  *Preference;

  for (Index = 0; Index < ARRAY_SIZE (mOrionPreferences); Index++) {
    Preference = &mOrionPreferences[Index];
    if (HiiIsConfigHdrMatch (Config, &Preference->Guid, Preference->Name)) {
      if (Results != NULL) {
        mPreferenceLoadStatus[Index] = AccessOrionPreference (Preference, Config, Progress, Results);
        return mPreferenceLoadStatus[Index];
      }

      if (EFI_ERROR (mPreferenceLoadStatus[Index])) {
        return mPreferenceLoadStatus[Index];
      }

      return AccessOrionPreference (Preference, Config, Progress, NULL);
    }
  }

  return EFI_NOT_FOUND;
}

#endif
