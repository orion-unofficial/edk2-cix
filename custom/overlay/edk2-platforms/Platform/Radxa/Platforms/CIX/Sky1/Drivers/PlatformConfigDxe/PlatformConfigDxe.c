/** @file
*
*  Copyright 2024 Radxa Computer (Shenzhen) Co., Ltd. All Rights Reserved.
*  Copyright 2023 Cix Technology (Shanghai) Co., Ltd. All Rights Reserved.
*  Copyright (c) 2017, Linaro, Ltd. All rights reserved.
*
*  SPDX-License-Identifier: BSD-2-Clause-Patent
*
**/

#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/PcdLib.h>
#include <Library/PrintLib.h>
#include <Library/UefiLib.h>
#include <Protocol/HiiConfigRouting.h>
#include <Protocol/OrionDdrSetup.h>
#include <Library/DebugLib.h>
#include <Library/DevicePathLib.h>
#include <Library/HiiLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiDriverEntryPoint.h>
#include <Library/UefiRuntimeServicesTableLib.h>

#include <OrionX86OpRomSetup.h>
#include "PlatformConfigDxe.h"

extern  UINT8  PlatformConfigHiiBin[];
extern  UINT8  PlatformConfigDxeStrings[];

typedef struct {
  VENDOR_DEVICE_PATH          VendorDevicePath;
  EFI_DEVICE_PATH_PROTOCOL    End;
} HII_VENDOR_DEVICE_PATH;

STATIC HII_VENDOR_DEVICE_PATH  mPlatformConfigDxeVendorDevicePath = {
  {
    {
      HARDWARE_DEVICE_PATH,
      HW_VENDOR_DP,
      {
        (UINT8)(sizeof (VENDOR_DEVICE_PATH)),
        (UINT8)((sizeof (VENDOR_DEVICE_PATH)) >> 8)
      }
    },
    PLATFORM_CONFIG_FORMSET_GUID
  },
  {
    END_DEVICE_PATH_TYPE,
    END_ENTIRE_DEVICE_PATH_SUBTYPE,
    {
      (UINT8)(END_DEVICE_PATH_LENGTH),
      (UINT8)((END_DEVICE_PATH_LENGTH) >> 8)
    }
  }
};

STATIC EFI_HANDLE  mPlatformConfigHandle;

//
// A separate buffer varstore lets the first explicit Save create the
// preference. The generic EFI varstore router requires an existing variable.
// Neither reading Setup nor discarding edits writes a default.
//
STATIC
EFI_STATUS
OrionOpRomConfig (
  IN  CONST EFI_STRING  Config,
  OUT EFI_STRING        *Progress,
  OUT EFI_STRING        *Results OPTIONAL
  )
{
  EFI_HII_CONFIG_ROUTING_PROTOCOL  *Routing;
  EFI_STATUS                       Status;
  ORION_X86_OPROM_DATA_V1          Current;
  ORION_X86_OPROM_DATA_V1          Updated;
  EFI_STRING                       FullRequest;
  EFI_STRING                       FullProgress;
  UINTN                            Size;

  Status = gBS->LocateProtocol (&gEfiHiiConfigRoutingProtocolGuid, NULL, (VOID **)&Routing);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  Status = ReadOrionX86OpRomSetup (&Current);
  if (Status == EFI_NOT_FOUND) {
    Current.Enable = 1;
  } else if (EFI_ERROR (Status)) {
    return Status;
  }

  if (Results != NULL) {
    if (StrStr (Config, L"&OFFSET=") != NULL) {
      return Routing->BlockToConfig (Routing, Config, (UINT8 *)&Current, sizeof (Current), Results, Progress);
    }

    Size        = StrSize (Config) + sizeof (L"&OFFSET=0000&WIDTH=0000");
    FullRequest = AllocatePool (Size);
    if (FullRequest == NULL) {
      return EFI_OUT_OF_RESOURCES;
    }

    UnicodeSPrint (FullRequest, Size, L"%s&OFFSET=0000&WIDTH=%04x", Config, (UINT32)sizeof (Current));
    Status = Routing->BlockToConfig (Routing, FullRequest, (UINT8 *)&Current, sizeof (Current), Results, &FullProgress);
    FreePool (FullRequest);
  } else {
    Size           = sizeof (Updated);
    Updated.Enable = MAX_UINT8;
    Status         = Routing->ConfigToBlock (Routing, Config, (UINT8 *)&Updated, &Size, Progress);
    if (EFI_ERROR (Status)) {
      return Status;
    }

    *Progress = Config;
    if (Updated.Enable > 1) {
      return EFI_INVALID_PARAMETER;
    }

    if (Updated.Enable != Current.Enable) {
      Status = gRT->SetVariable (
                      ORION_X86_OPROM_VAR,
                      &mOrionX86OpRomGuid,
                      ORION_X86_OPROM_ATTRIBUTES,
                      sizeof (Updated),
                      &Updated
                      );
      if (EFI_ERROR (Status)) {
        return Status;
      }

      Status = ReadOrionX86OpRomSetup (&Current);
      if (EFI_ERROR (Status) || (Current.Enable != Updated.Enable)) {
        return EFI_DEVICE_ERROR;
      }
    }
  }

  if (!EFI_ERROR (Status)) {
    *Progress = Config + StrLen (Config);
  }

  return Status;
}

#define ORION_SETUP_ATTRIBUTES  (EFI_VARIABLE_NON_VOLATILE | EFI_VARIABLE_BOOTSERVICE_ACCESS)

#ifdef ORION_SETUP_PREFERENCES
#include "OrionSetupPreferences.h"
#endif

STATIC
EFI_STATUS
LoadOrionSetup (
  OUT PLATFORM_SETUP_DATA               *Setup,
  OUT PLATFORM_SETUP_DATA               *Original OPTIONAL,
  OUT ORION_DDR_SNAPSHOT                *Snapshot,
  OUT ORION_DDR_SETUP_PROTOCOL          **Ddr,
  OUT EFI_HII_CONFIG_ROUTING_PROTOCOL   **Routing
  )
{
  EFI_STATUS  Status;
  UINTN       Size;
  UINT32      Attributes;

  Size = sizeof (*Setup);
  Status = gRT->GetVariable (PLATFORM_SETUP_VAR, &gPlatformSetupVariableGuid, &Attributes, &Size, Setup);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  if ((Size != sizeof (*Setup)) || (Attributes != ORION_SETUP_ATTRIBUTES)) {
    return EFI_COMPROMISED_DATA;
  }

  Status = gBS->LocateProtocol (&gEfiHiiConfigRoutingProtocolGuid, NULL, (VOID **)Routing);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  Status = gBS->LocateProtocol (&gOrionDdrSetupProtocolGuid, NULL, (VOID **)Ddr);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  // Validated SPI is authoritative for DDR. Never replay stale Setup data on boot
  // or on a save of unrelated settings. The next explicit save reconciles the
  // variable if a previous write reached BSET but the variable update failed.
  if (Original != NULL) {
    CopyMem (Original, Setup, sizeof (*Setup));
  }
  return (*Ddr)->Load (Setup, Size, Snapshot);
}

STATIC
EFI_STATUS
ExtractOrionSetup (
  IN  CONST EFI_STRING  Request,
  OUT EFI_STRING        *Progress,
  OUT EFI_STRING        *Results
  )
{
  EFI_STATUS                       Status;
  PLATFORM_SETUP_DATA              Setup;
  ORION_DDR_SNAPSHOT                Snapshot;
  ORION_DDR_SETUP_PROTOCOL          *Ddr;
  EFI_HII_CONFIG_ROUTING_PROTOCOL   *Routing;
  EFI_STRING                       Header;
  EFI_STRING                       FullRequest;
  EFI_STRING                       FullProgress;
  UINTN                            Size;

  Status = LoadOrionSetup (&Setup, NULL, &Snapshot, &Ddr, &Routing);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  if ((Request != NULL) && (StrStr (Request, L"&OFFSET=") != NULL)) {
    return Routing->BlockToConfig (Routing, Request, (UINT8 *)&Setup, sizeof (Setup), Results, Progress);
  }

  Header = HiiConstructConfigHdr (&gPlatformSetupVariableGuid, PLATFORM_SETUP_VAR, mPlatformConfigHandle);
  if (Header == NULL) {
    return EFI_OUT_OF_RESOURCES;
  }
  Size = StrSize (Header) + sizeof (L"&OFFSET=0000&WIDTH=0000");
  FullRequest = AllocatePool (Size);
  if (FullRequest == NULL) {
    FreePool (Header);
    return EFI_OUT_OF_RESOURCES;
  }
  UnicodeSPrint (FullRequest, Size, L"%s&OFFSET=0000&WIDTH=%04x", Header, (UINT32)sizeof (Setup));
  Status = Routing->BlockToConfig (Routing, FullRequest, (UINT8 *)&Setup, sizeof (Setup), Results, &FullProgress);
  if (!EFI_ERROR (Status) && (Request != NULL)) {
    *Progress = Request + StrLen (Request);
  }
  FreePool (FullRequest);
  FreePool (Header);
  return Status;
}

STATIC
EFI_STATUS
CommitOrionSetup (
  IN  CONST EFI_STRING  Configuration,
  OUT EFI_STRING        *Progress
  )
{
  EFI_STATUS                       Status;
  PLATFORM_SETUP_DATA              Setup;
  PLATFORM_SETUP_DATA              Readback;
  PLATFORM_SETUP_DATA              Original;
  ORION_DDR_SNAPSHOT                Snapshot;
  ORION_DDR_SETUP_PROTOCOL          *Ddr;
  ORION_DDR_WRITE_STATE             State;
  EFI_HII_CONFIG_ROUTING_PROTOCOL   *Routing;
  UINTN                            Size;
  UINT32                           Attributes;

  Status = LoadOrionSetup (&Setup, &Original, &Snapshot, &Ddr, &Routing);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  Size = sizeof (Setup);
  Status = Routing->ConfigToBlock (Routing, Configuration, (UINT8 *)&Setup, &Size, Progress);
  // This storage is committed as a unit. A parse or persistence failure must
  // leave the browser's saved buffer and reset-required flags untouched.
  *Progress = Configuration;
  if (EFI_ERROR (Status)) {
    return Status;
  }
#ifdef ORION_SETUP_PREFERENCES
  Status = CheckOrionPreferences ();
  if (EFI_ERROR (Status)) {
    return Status;
  }
#endif
  Status = Ddr->Store (&Setup, sizeof (Setup), &Snapshot, &State);
  if (EFI_ERROR (Status)) {
    DEBUG ((DEBUG_ERROR, "DDR: save failed: %r (SPI state %u)\n", Status, State));
    return Status;
  }

  Size = sizeof (Readback);
  Status = gRT->GetVariable (PLATFORM_SETUP_VAR, &gPlatformSetupVariableGuid, &Attributes, &Size, &Readback);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  if ((Size != sizeof (Readback)) || (Attributes != ORION_SETUP_ATTRIBUTES)) {
    return EFI_COMPROMISED_DATA;
  }
  if (CompareMem (&Setup, &Readback, sizeof (Setup)) != 0) {
    if (CompareMem (&Original, &Readback, sizeof (Original)) != 0) {
      return EFI_MEDIA_CHANGED;
    }
    Status = gRT->SetVariable (PLATFORM_SETUP_VAR, &gPlatformSetupVariableGuid,
                               ORION_SETUP_ATTRIBUTES, sizeof (Setup), &Setup);
    if (EFI_ERROR (Status)) {
      DEBUG ((DEBUG_ERROR, "DDR: Setup variable save failed: %r (SPI state %u)\n", Status, State));
      return Status;
    }

    Size = sizeof (Readback);
    Status = gRT->GetVariable (PLATFORM_SETUP_VAR, &gPlatformSetupVariableGuid, &Attributes, &Size, &Readback);
    if (EFI_ERROR (Status)) {
      return Status;
    }
    if ((Size != sizeof (Readback)) || (Attributes != ORION_SETUP_ATTRIBUTES) ||
        (CompareMem (&Setup, &Readback, sizeof (Setup)) != 0)) {
      return EFI_DEVICE_ERROR;
    }
  }

  *Progress = Configuration + StrLen (Configuration);
  // Preserve the other vendor Setup listeners after both stores are verified.
  EfiEventGroupSignal (&gSetupSaveVariableCallBackGuid);
  return EFI_SUCCESS;
}

STATIC
EFI_STATUS
RouteOrionSetup (
  IN  CONST EFI_STRING  Configuration,
  OUT EFI_STRING        *Progress
  )
{
  STATIC BOOLEAN  InProgress;
  EFI_STATUS      Status;

  if (InProgress) {
    return EFI_ALREADY_STARTED;
  }
  InProgress = TRUE;
  Status = CommitOrionSetup (Configuration, Progress);
  InProgress = FALSE;
  return Status;
}

/**
  This function allows a caller to extract the current configuration for one
  or more named elements from the target driver.


  @param This            Points to the EFI_HII_CONFIG_ACCESS_PROTOCOL.
  @param Request         A null-terminated Unicode string in <ConfigRequest> format.
  @param Progress        On return, points to a character in the Request string.
                         Points to the string's null terminator if request was successful.
                         Points to the most recent '&' before the first failing name/value
                         pair (or the beginning of the string if the failure is in the
                         first name/value pair) if the request was not successful.
  @param Results         A null-terminated Unicode string in <ConfigAltResp> format which
                         has all values filled in for the names in the Request string.
                         String to be allocated by the called function.

  @retval  EFI_SUCCESS            The Results is filled with the requested values.
  @retval  EFI_OUT_OF_RESOURCES   Not enough memory to store the results.
  @retval  EFI_INVALID_PARAMETER  Request is illegal syntax, or unknown name.
  @retval  EFI_NOT_FOUND          Routing data doesn't match any storage in this driver.

**/
EFI_STATUS
EFIAPI
PlatformConfigExtractConfig (
  IN  CONST EFI_HII_CONFIG_ACCESS_PROTOCOL  *This,
  IN  CONST EFI_STRING                      Request,
  OUT EFI_STRING                            *Progress,
  OUT EFI_STRING                            *Results
  )
{
  if ((Progress == NULL) || (Results == NULL)) {
    return EFI_INVALID_PARAMETER;
  }

  DEBUG ((DEBUG_INFO, "%a: Request = %s.\n", __FUNCTION__, Request));

  *Progress = Request;
  if (FixedPcdGetBool (PcdCustomFirmwareFixesEnable) &&
      FixedPcdGetBool (PcdOrionX86OpRomSetupEnable) && (Request != NULL) &&
      HiiIsConfigHdrMatch (Request, &mOrionX86OpRomGuid, ORION_X86_OPROM_VAR))
  {
#ifdef ORION_SETUP_PREFERENCES
    mOpRomLoadStatus = OrionOpRomConfig (Request, Progress, Results);
    return mOpRomLoadStatus;
#else
    return OrionOpRomConfig (Request, Progress, Results);
#endif
  }

  if (FixedPcdGetBool (PcdCustomFirmwareFixesEnable) &&
      ((Request == NULL) || HiiIsConfigHdrMatch (Request, &gPlatformSetupVariableGuid, PLATFORM_SETUP_VAR))) {
    return ExtractOrionSetup (Request, Progress, Results);
  }
#ifdef ORION_SETUP_PREFERENCES
  if (FixedPcdGetBool (PcdCustomFirmwareFixesEnable) && (Request != NULL)) {
    return OrionPreferenceConfig (Request, Progress, Results);
  }
#endif
  return EFI_NOT_FOUND;
}

/**
  This function processes the results of changes in configuration.

  @param This            Points to the EFI_HII_CONFIG_ACCESS_PROTOCOL.
  @param Configuration   A null-terminated Unicode string in <ConfigResp> format.
  @param Progress        A pointer to a string filled in with the offset of the most
                         recent '&' before the first failing name/value pair (or the
                         beginning of the string if the failure is in the first
                         name/value pair) or the terminating NULL if all was successful.

  @retval  EFI_SUCCESS            The Results is processed successfully.
  @retval  EFI_INVALID_PARAMETER  Configuration is NULL.
  @retval  EFI_NOT_FOUND          Routing data doesn't match any storage in this driver.

**/
EFI_STATUS
EFIAPI
PlatformConfigRouteConfig (
  IN  CONST EFI_HII_CONFIG_ACCESS_PROTOCOL  *This,
  IN  CONST EFI_STRING                      Configuration,
  OUT EFI_STRING                            *Progress
  )
{
  if (Progress == NULL) {
    return EFI_INVALID_PARAMETER;
  }

  *Progress = Configuration;

  if (Configuration == NULL) {
    return EFI_INVALID_PARAMETER;
  }

  if (FixedPcdGetBool (PcdCustomFirmwareFixesEnable) &&
      FixedPcdGetBool (PcdOrionX86OpRomSetupEnable) &&
      HiiIsConfigHdrMatch (Configuration, &mOrionX86OpRomGuid, ORION_X86_OPROM_VAR))
  {
#ifdef ORION_SETUP_PREFERENCES
    if (EFI_ERROR (mOpRomLoadStatus)) {
      return mOpRomLoadStatus;
    }
#endif
    return OrionOpRomConfig (Configuration, Progress, NULL);
  }

  if (FixedPcdGetBool (PcdCustomFirmwareFixesEnable) &&
      HiiIsConfigHdrMatch (Configuration, &gPlatformSetupVariableGuid, PLATFORM_SETUP_VAR)) {
    return RouteOrionSetup (Configuration, Progress);
  }

  if (HiiIsConfigHdrMatch (Configuration, &gPlatformConfigFormSetGuid, COMPLIANCE_VAR)) {
    DEBUG ((DEBUG_INFO, "%a: COMPLIANCE_VAR won't be saved.\n", __FUNCTION__));
    return EFI_SUCCESS;
  }

#ifdef ORION_SETUP_PREFERENCES
  if (FixedPcdGetBool (PcdCustomFirmwareFixesEnable)) {
    return OrionPreferenceConfig (Configuration, Progress, NULL);
  }
#endif

  DEBUG ((DEBUG_INFO, "%a: Configuration = %s.\n", __FUNCTION__, Configuration));

  return EFI_NOT_FOUND;
}

/**
  This function is invoked if user selected a interactive opcode from Device Manager's
  Formset.

  @param This            Points to the EFI_HII_CONFIG_ACCESS_PROTOCOL.
  @param Action          Specifies the type of action taken by the browser.
  @param QuestionId      A unique value which is sent to the original exporting driver
                         so that it can identify the type of data to expect.
  @param Type            The type of value for the question.
  @param Value           A pointer to the data being sent to the original exporting driver.
  @param ActionRequest   On return, points to the action requested by the callback function.

  @retval  EFI_SUCCESS           The callback successfully handled the action.
  @retval  EFI_INVALID_PARAMETER The setup browser call this function with invalid parameters.
  @retval  EFI_UNSUPPORTED       The question or action is not handled by this callback.

**/
EFI_STATUS
EFIAPI
PlatformConfigCallback (
  IN  CONST EFI_HII_CONFIG_ACCESS_PROTOCOL  *This,
  IN  EFI_BROWSER_ACTION                    Action,
  IN  EFI_QUESTION_ID                       QuestionId,
  IN  UINT8                                 Type,
  IN  EFI_IFR_TYPE_VALUE                    *Value,
  OUT EFI_BROWSER_ACTION_REQUEST            *ActionRequest
  )
{
  NETWORK_STACK             NetworkStackVar;
  PLATFORM_SETUP_DATA       PlatformSetupVar;
  COMPLIANCE_VARSTORE_DATA  ComplianceVar;

  if ((Action != EFI_BROWSER_ACTION_CHANGED) &&
      (Action != EFI_BROWSER_ACTION_RETRIEVE)) {
    return EFI_UNSUPPORTED;
  }

  switch (QuestionId) {
    case KEY_ENABLE_NETWORK_STACK:
    case KEY_DISABLE_ACPI_CPPC:
    case KEY_DISABLE_SMALL_CORE:
    case KEY_ENABLE_ACPI_LPI0:
      break;
    default:
      return EFI_UNSUPPORTED;
  }

  if ((Value == NULL) || (ActionRequest == NULL) || (Type != EFI_IFR_TYPE_BOOLEAN)) {
    return EFI_INVALID_PARAMETER;
  }

  *ActionRequest = EFI_BROWSER_ACTION_REQUEST_NONE;

  switch (QuestionId) {
    case KEY_ENABLE_NETWORK_STACK:
      DEBUG ((DEBUG_INFO, "%a:  QuestionId = KEY_ENABLE_NETWORK_STACK\n", __FUNCTION__));
      switch (Action) {
        case EFI_BROWSER_ACTION_CHANGED:
          if (Value->b) {
            DEBUG ((DEBUG_INFO, "  Enable Network Stack\n"));
            if (!HiiGetBrowserData (&gEfiNetworkStackSetupGuid, NETWORK_STACK_VAR, sizeof (NetworkStackVar), (UINT8 *)&NetworkStackVar)) {
              return EFI_DEVICE_ERROR;
            }
            NetworkStackVar.Ipv4Pxe = 1;
            NetworkStackVar.Ipv6Pxe = 1;
            NetworkStackVar.Ipv4Http = 1;
            NetworkStackVar.Ipv6Http = 1;
            if (!HiiSetBrowserData (&gEfiNetworkStackSetupGuid, NETWORK_STACK_VAR, sizeof (NetworkStackVar), (UINT8 *)&NetworkStackVar, NULL)) {
              return EFI_DEVICE_ERROR;
            }
          }
          break;
        default:
          DEBUG ((DEBUG_INFO, "%a:  Unkown Action\n", __FUNCTION__));
          DEBUG ((DEBUG_INFO, "    Action = %u.\n", Action));
          return EFI_UNSUPPORTED;
          break;
      }
      break;
    case KEY_DISABLE_ACPI_CPPC:
      DEBUG ((DEBUG_INFO, "%a:  QuestionId = KEY_DISABLE_ACPI_CPPC\n", __FUNCTION__));
      if (!HiiGetBrowserData (&gPlatformSetupVariableGuid, PLATFORM_SETUP_VAR, sizeof (PlatformSetupVar), (UINT8 *)&PlatformSetupVar)) {
        return EFI_DEVICE_ERROR;
      }
      switch (Action) {
        case EFI_BROWSER_ACTION_RETRIEVE:
          Value->b = (PlatformSetupVar.CpuCppcType == 0);
          if (!HiiGetBrowserData (&gPlatformConfigFormSetGuid, COMPLIANCE_VAR, sizeof (ComplianceVar), (UINT8 *)&ComplianceVar)) {
            return EFI_DEVICE_ERROR;
          }
          ComplianceVar.DisableCPPC = Value->b;
          if (!HiiSetBrowserData (&gPlatformConfigFormSetGuid, COMPLIANCE_VAR, sizeof (ComplianceVar), (UINT8 *)&ComplianceVar, NULL)) {
            return EFI_DEVICE_ERROR;
          }
          break;
        case EFI_BROWSER_ACTION_CHANGED:
          DEBUG ((DEBUG_INFO, "  Adjust CpuCppcType\n"));
          PlatformSetupVar.CpuCppcType = (UINT8)(Value->b ? 0 : 1);
          if (!HiiSetBrowserData (&gPlatformSetupVariableGuid, PLATFORM_SETUP_VAR, sizeof (PlatformSetupVar), (UINT8 *)&PlatformSetupVar, NULL)) {
            return EFI_DEVICE_ERROR;
          }
          break;
        default:
          DEBUG ((DEBUG_INFO, "%a:  Unkown Action\n", __FUNCTION__));
          DEBUG ((DEBUG_INFO, "    Action = %u.\n", Action));
          return EFI_UNSUPPORTED;
          break;
      }
      break;
    case KEY_DISABLE_SMALL_CORE:
      DEBUG ((DEBUG_INFO, "%a:  QuestionId = KEY_DISABLE_SMALL_CORE\n", __FUNCTION__));
      if (!HiiGetBrowserData (&gPlatformSetupVariableGuid, PLATFORM_SETUP_VAR, sizeof (PlatformSetupVar), (UINT8 *)&PlatformSetupVar)) {
        return EFI_DEVICE_ERROR;
      }
      switch (Action) {
        case EFI_BROWSER_ACTION_RETRIEVE:
          Value->b = (PlatformSetupVar.CpuCoreEnable[2] == 0) &&
                     (PlatformSetupVar.CpuCoreEnable[3] == 0) &&
                     (PlatformSetupVar.CpuCoreEnable[4] == 0) &&
                     (PlatformSetupVar.CpuCoreEnable[5] == 0);
          if (!HiiGetBrowserData (&gPlatformConfigFormSetGuid, COMPLIANCE_VAR, sizeof (ComplianceVar), (UINT8 *)&ComplianceVar)) {
            return EFI_DEVICE_ERROR;
          }
          ComplianceVar.DisableSmallCores = Value->b;
          if (!HiiSetBrowserData (&gPlatformConfigFormSetGuid, COMPLIANCE_VAR, sizeof (ComplianceVar), (UINT8 *)&ComplianceVar, NULL)) {
            return EFI_DEVICE_ERROR;
          }
          break;
        case EFI_BROWSER_ACTION_CHANGED:
          DEBUG ((DEBUG_INFO, "  Adjust CpuCoreEnable\n"));
          PlatformSetupVar.CpuCoreEnable[2] = (Value->b ? 0 : 1);
          PlatformSetupVar.CpuCoreEnable[3] = (Value->b ? 0 : 1);
          PlatformSetupVar.CpuCoreEnable[4] = (Value->b ? 0 : 1);
          PlatformSetupVar.CpuCoreEnable[5] = (Value->b ? 0 : 1);
          if (!HiiSetBrowserData (&gPlatformSetupVariableGuid, PLATFORM_SETUP_VAR, sizeof (PlatformSetupVar), (UINT8 *)&PlatformSetupVar, NULL)) {
            return EFI_DEVICE_ERROR;
          }
          break;
        default:
          DEBUG ((DEBUG_INFO, "%a:  Unkown Action\n", __FUNCTION__));
          DEBUG ((DEBUG_INFO, "    Action = %u.\n", Action));
          return EFI_UNSUPPORTED;
          break;
      }
      break;
    case KEY_ENABLE_ACPI_LPI0:
      DEBUG ((DEBUG_INFO, "%a:  QuestionId = KEY_ENABLE_ACPI_LPI0\n", __FUNCTION__));
      if (!HiiGetBrowserData (&gPlatformSetupVariableGuid, PLATFORM_SETUP_VAR, sizeof (PlatformSetupVar), (UINT8 *)&PlatformSetupVar)) {
        return EFI_DEVICE_ERROR;
      }
      switch (Action) {
        case EFI_BROWSER_ACTION_RETRIEVE:
          Value->b = (PlatformSetupVar.CpuLpiState == 1);
          if (!HiiGetBrowserData (&gPlatformConfigFormSetGuid, COMPLIANCE_VAR, sizeof (ComplianceVar), (UINT8 *)&ComplianceVar)) {
            return EFI_DEVICE_ERROR;
          }
          ComplianceVar.EnableLPI0 = Value->b;
          if (!HiiSetBrowserData (&gPlatformConfigFormSetGuid, COMPLIANCE_VAR, sizeof (ComplianceVar), (UINT8 *)&ComplianceVar, NULL)) {
            return EFI_DEVICE_ERROR;
          }
          break;
        case EFI_BROWSER_ACTION_CHANGED:
          DEBUG ((DEBUG_INFO, "  Adjust CpuLpiState\n"));
          PlatformSetupVar.CpuLpiState = (UINT8)(Value->b ? 1 : FixedPcdGet8 (PcdAcpiCpuLpiState));
          if (!HiiSetBrowserData (&gPlatformSetupVariableGuid, PLATFORM_SETUP_VAR, sizeof (PlatformSetupVar), (UINT8 *)&PlatformSetupVar, NULL)) {
            return EFI_DEVICE_ERROR;
          }
          break;
        default:
          DEBUG ((DEBUG_INFO, "%a:  Unkown Action\n", __FUNCTION__));
          DEBUG ((DEBUG_INFO, "    Action = %u.\n", Action));
          return EFI_UNSUPPORTED;
          break;
      }
      break;
    default:
      DEBUG ((DEBUG_INFO, "%a:  Unkown Action\n", __FUNCTION__));
      DEBUG ((DEBUG_INFO, "    Action = %u.\n", Action));
      DEBUG ((DEBUG_INFO, "    QuestionId = 0x%x.\n", QuestionId));
      DEBUG ((DEBUG_INFO, "    Type = %u.\n", Type));
      DEBUG ((DEBUG_INFO, "    Value = 0x%x.\n", *Value));

      return EFI_UNSUPPORTED;
      break;
  }

  return EFI_SUCCESS;
}

STATIC EFI_HII_CONFIG_ACCESS_PROTOCOL mPlatformConfigDxeConfigAccessProtocol = {
  PlatformConfigExtractConfig,
  PlatformConfigRouteConfig,
  PlatformConfigCallback
};

STATIC
EFI_STATUS
InstallHiiPages (
  VOID
  )
{
  EFI_STATUS      Status;
  EFI_HII_HANDLE  HiiHandle;
  EFI_HANDLE      DriverHandle;

  DriverHandle = NULL;
  Status       = gBS->InstallMultipleProtocolInterfaces (
                        &DriverHandle,
                        &gEfiDevicePathProtocolGuid,
                        &mPlatformConfigDxeVendorDevicePath,
                        &gEfiHiiConfigAccessProtocolGuid,
                        &mPlatformConfigDxeConfigAccessProtocol,
                        NULL
                        );
  if (EFI_ERROR (Status)) {
    return Status;
  }

  mPlatformConfigHandle = DriverHandle;
  HiiHandle = HiiAddPackages (
                &gPlatformConfigFormSetGuid,
                DriverHandle,
                PlatformConfigDxeStrings,
                PlatformConfigHiiBin,
                NULL
                );

  if (HiiHandle == NULL) {
    mPlatformConfigHandle = NULL;
    gBS->UninstallMultipleProtocolInterfaces (
           DriverHandle,
           &gEfiDevicePathProtocolGuid,
           &mPlatformConfigDxeVendorDevicePath,
           &gEfiHiiConfigAccessProtocolGuid,
           &mPlatformConfigDxeConfigAccessProtocol,
           NULL
           );
    return EFI_OUT_OF_RESOURCES;
  }

  return EFI_SUCCESS;
}

/**
  The entry point for PlatformConfigDxe driver.

  @param[in] ImageHandle     The image handle of the driver.
  @param[in] SystemTable     The system table.

  @retval EFI_ALREADY_STARTED     The driver already exists in system.
  @retval EFI_OUT_OF_RESOURCES    Fail to execute entry point due to lack of
                                  resources.
  @retval EFI_SUCCESS             All the related protocols are installed on
                                  the driver.

**/
EFI_STATUS
EFIAPI
PlatformConfigDxeEntryPoint (
  IN EFI_HANDLE        ImageHandle,
  IN EFI_SYSTEM_TABLE  *SystemTable
  )
{
  return InstallHiiPages();
}
