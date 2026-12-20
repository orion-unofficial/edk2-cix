/** @file
  Quiesce only an idle NVMe controller still owned by this driver at reset or OS handoff.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include "NvmExpress.h"
#include "OrionNvmeHandoff.h"

#if FixedPcdGetBool (PcdCustomFirmwareFixesEnable)
#include <IndustryStandard/Acpi.h>
#include <Library/TimerLib.h>

#define NVME_HANDOFF_POLL_US  1000
#define NVME_HANDOFF_POLLS    10000
// Preserve the CIX reset allowance of 45 seconds, shared across controllers.
#define NVME_RESET_POLLS      (45000000 / NVME_HANDOFF_POLL_US)

STATIC UINTN    mBindings;
STATIC BOOLEAN  mRegistered;
STATIC BOOLEAN  mResetting;
STATIC BOOLEAN  mExiting;

// ArmPciCpuIo2Dxe requires DWORD-aligned transfer buffers. The industry
// standard NVME_CC and NVME_CSTS definitions themselves are packed.
typedef union {
  UINT32       Data;
  NVME_CC      Cc;
  NVME_CSTS    Csts;
} ORION_NVME_REGISTER;

// Use the same root bridge I/O operations as CIX PciIo, with the original
// device address. This avoids the allocating status-report path on I/O errors.
// No resource discovery, mapping, protocol opens or timer events at exit.
STATIC
EFI_STATUS
CheckEndpoint (
  IN  ORION_NVME_CONTROLLER  *Controller,
  OUT UINT16                 *Command
  )
{
  EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL  *Root;
  EFI_STATUS                       Status;
  UINT32                           Header[6];
  UINT64                           Bar;

  Root   = Controller->Root;
  Status = Root->Pci.Read (Root, EfiPciWidthUint32, Controller->Config, ARRAY_SIZE (Header), Header);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  // Type 0, NVMe, still decoding memory and allowed to master the bus.
  *Command = (UINT16)Header[1];
  if ((Header[0] != Controller->Id) || ((Header[2] >> 8) != 0x010802) ||
      (((Header[3] >> 16) & HEADER_LAYOUT_CODE) != HEADER_TYPE_DEVICE) ||
      (*Command == MAX_UINT16) || ((*Command & EFI_PCI_COMMAND_MEMORY_SPACE) == 0) ||
      ((*Command & EFI_PCI_COMMAND_BUS_MASTER) == 0))
  {
    return EFI_NOT_READY;
  }

  // Accept only 32-bit and 64-bit memory BARs at the original address.
  if (((Header[4] & 7) != 0) && ((Header[4] & 7) != BIT2)) {
    return EFI_UNSUPPORTED;
  }

  Bar = Header[4] & ~0xFU;
  if ((Header[4] & BIT2) != 0) {
    Bar |= LShiftU64 (Header[5], 32);
  }

  return (Bar == Controller->Bar) ? EFI_SUCCESS : EFI_DEVICE_ERROR;
}

STATIC
EFI_STATUS
WaitForController (
  IN     ORION_NVME_CONTROLLER  *Controller,
  IN     BOOLEAN                Shutdown,
  IN OUT UINTN                  *Remaining
  )
{
  EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL  *Root;
  EFI_STATUS                       Status;
  ORION_NVME_REGISTER              StatusReg;

  Root = Controller->Root;
  for (;;) {
    Status = Root->Mem.Read (Root, EfiPciWidthUint32, Controller->Bar + NVME_CSTS_OFFSET, 1, &StatusReg.Data);
    if (EFI_ERROR (Status)) {
      return Status;
    }

    if (StatusReg.Csts.Cfs || (StatusReg.Csts.Shst == 3)) {
      return EFI_DEVICE_ERROR;
    }

    if (Shutdown) {
      if (!StatusReg.Csts.Rdy) {
        return EFI_DEVICE_ERROR;
      }

      if (StatusReg.Csts.Shst == NVME_CSTS_SHST_SHUTDOWN_COMPLETED) {
        return EFI_SUCCESS;
      }
    } else if (!StatusReg.Csts.Rdy) {
      return EFI_SUCCESS;
    }

    if (*Remaining == 0) {
      return EFI_TIMEOUT;
    }

    --*Remaining;
    MicroSecondDelay (NVME_HANDOFF_POLL_US);
  }
}

BOOLEAN
OrionNvmeQueuesIdle (
  IN NVME_CONTROLLER_PRIVATE_DATA  *Private
  )
{
  // The synchronous queues have two entries each. Also check the async tail
  // in case request bookkeeping failed after writing the submission doorbell.
  return (BOOLEAN)(IsListEmpty (&Private->AsyncPassThruQueue) &&
                   IsListEmpty (&Private->UnsubmittedSubtasks) &&
                   (Private->SqTdbl[0].Sqt == Private->CqHdbl[0].Cqh) &&
                   (Private->SqTdbl[1].Sqt == Private->CqHdbl[1].Cqh) &&
                   (Private->SqTdbl[2].Sqt == Private->AsyncSqHead));
}

STATIC
EFI_STATUS
RequestShutdown (
  IN ORION_NVME_CONTROLLER  *Controller,
  IN BOOLEAN                Reset
  )
{
  EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL  *Root;
  NVME_CONTROLLER_PRIVATE_DATA     *Private;
  EFI_STATUS                       Status;
  UINT64                           Bar;
  UINT64                           Queues[2];
  UINT32                           Version;
  ORION_NVME_REGISTER              ConfigReg;
  ORION_NVME_REGISTER              StatusReg;
  UINT16                           Command;

  Private = &Controller->Private;
  Root    = Controller->Root;
  Bar     = Controller->Bar;

  // Never wait on, cancel or signal a firmware request.
  if (!OrionNvmeQueuesIdle (Private)) {
    return EFI_NOT_READY;
  }

  Status = CheckEndpoint (Controller, &Command);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  // Require the exact admin queues programmed by NvmeControllerInit.
  if (EFI_ERROR (Root->Mem.Read (Root, EfiPciWidthUint32, Bar + NVME_VER_OFFSET, 1, &Version)) ||
      (((Version >> 16) != 1) && ((Version >> 16) != 2)) ||
      EFI_ERROR (Root->Mem.Read (Root, EfiPciWidthUint32, Bar + NVME_CC_OFFSET, 1, &ConfigReg.Data)) ||
      !ConfigReg.Cc.En || (!Reset && (ConfigReg.Cc.Shn != 0)) ||
      EFI_ERROR (Root->Mem.Read (Root, EfiPciWidthUint32, Bar + NVME_CSTS_OFFSET, 1, &StatusReg.Data)) ||
      !StatusReg.Csts.Rdy || StatusReg.Csts.Cfs || (!Reset && (StatusReg.Csts.Shst != 0)) ||
      EFI_ERROR (Root->Mem.Read (Root, EfiPciWidthUint32, Bar + NVME_ASQ_OFFSET, 4, Queues)) ||
      (Queues[0] != (UINTN)Private->SqBufferPciAddr[0]) ||
      (Queues[1] != (UINTN)Private->CqBufferPciAddr[0]))
  {
    return EFI_NOT_READY;
  }

#if !defined (MDEPKG_NDEBUG) || defined (CIX_RELEASE_LOGGING_DEBUG_LIB_H_)
  // Diagnostic only. Defer printing until every eligible drive has been notified.
  Controller->JoinedShutdown = (BOOLEAN)(ConfigReg.Cc.Shn == NVME_CC_SHN_NORMAL_SHUTDOWN);
#endif

  // Only reset may join an existing normal shutdown. Never rewrite SHN
  // or infer permission to disable a controller from someone else's request.
  if (Reset && (ConfigReg.Cc.Shn == NVME_CC_SHN_NORMAL_SHUTDOWN) &&
      (StatusReg.Csts.Shst <= NVME_CSTS_SHST_SHUTDOWN_OCCURRING))
  {
    return EFI_SUCCESS;
  }

  if ((ConfigReg.Cc.Shn != 0) || (StatusReg.Csts.Shst != 0)) {
    return EFI_NOT_READY;
  }

  ConfigReg.Cc.Shn = NVME_CC_SHN_NORMAL_SHUTDOWN;
  return Root->Mem.Write (Root, EfiPciWidthUint32, Bar + NVME_CC_OFFSET, 1, &ConfigReg.Data);
}

STATIC
EFI_STATUS
QuiesceController (
  IN ORION_NVME_CONTROLLER  *Controller
  )
{
  EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL  *Root;
  EFI_STATUS                       Status;
  ORION_NVME_REGISTER              ConfigReg;
  UINT64                           Bar;
  UINT16                           Command;
  UINT16                           ReadBack;
  UINTN                            Remaining;

  Root   = Controller->Root;
  Bar    = Controller->Bar;
  Status = RequestShutdown (Controller, FALSE);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  // Share a ten-second polling budget across both transitions. Do not
  // escalate a timeout or failed read to a reset or a bus-master change.
  Remaining = NVME_HANDOFF_POLLS;
  Status    = WaitForController (Controller, TRUE, &Remaining);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  DEBUG ((DEBUG_INFO, "NVMe EBS PCI %08x: normal shutdown confirmed (SHST=2)\n", (UINT32)Controller->Config));

  Status = CheckEndpoint (Controller, &Command);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  if (EFI_ERROR (Root->Mem.Read (Root, EfiPciWidthUint32, Bar + NVME_CC_OFFSET, 1, &ConfigReg.Data)) ||
      !ConfigReg.Cc.En || (ConfigReg.Cc.Shn != NVME_CC_SHN_NORMAL_SHUTDOWN))
  {
    return EFI_DEVICE_ERROR;
  }

  ConfigReg.Cc.En = 0;
  Status          = Root->Mem.Write (Root, EfiPciWidthUint32, Bar + NVME_CC_OFFSET, 1, &ConfigReg.Data);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  Status = WaitForController (Controller, FALSE, &Remaining);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  // Only the endpoint's 16-bit Command register, never a bridge or PCI Status.
  Status = CheckEndpoint (Controller, &Command);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  Command &= ~EFI_PCI_COMMAND_BUS_MASTER;
  Status   = Root->Pci.Write (Root, EfiPciWidthUint16, Controller->Config + PCI_COMMAND_OFFSET, 1, &Command);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  Status = Root->Pci.Read (Root, EfiPciWidthUint16, Controller->Config + PCI_COMMAND_OFFSET, 1, &ReadBack);
  return (EFI_ERROR (Status) || (ReadBack != Command)) ? EFI_DEVICE_ERROR : EFI_SUCCESS;
}

STATIC
VOID
EFIAPI
OrionNvmeExitBootServices (
  IN EFI_EVENT  Event,
  IN VOID       *Context
  )
{
  ORION_NVME_CONTROLLER  *Controller;
  EFI_STATUS             Status;

  Controller = Context;
  if ((Event != Controller->ExitEvent) || Controller->Attempted) {
    return;
  }

  mExiting              = TRUE;
  Controller->Attempted = TRUE;
  Status                = QuiesceController (Controller);
  if (EFI_ERROR (Status)) {
    DEBUG ((DEBUG_WARN, "NVMe EBS PCI %08x: handoff incomplete (%r)\n", (UINT32)Controller->Config, Status));
  } else {
    DEBUG ((DEBUG_INFO, "NVMe EBS PCI %08x: EN and BME clear\n", (UINT32)Controller->Config));
  }
}

STATIC
EFI_STATUS
PrepareController (
  IN ORION_NVME_CONTROLLER  *Controller
  )
{
  EFI_STATUS                         Status;
  EFI_PCI_IO_PROTOCOL                *Pci;
  EFI_DEVICE_PATH_PROTOCOL           *Path;
  EFI_HANDLE                         Handle;
  EFI_ACPI_ADDRESS_SPACE_DESCRIPTOR  *Descriptor;
  UINTN                              Segment;
  UINTN                              Bus;
  UINTN                              Device;
  UINTN                              Function;
  UINT16                             Command;

  Pci    = Controller->Private.PciIo;
  Status = Pci->GetLocation (Pci, &Segment, &Bus, &Device, &Function);
  if (EFI_ERROR (Status) || (Segment != 0) || (Bus > 255) || (Device > 31) || (Function > 7)) {
    return EFI_UNSUPPORTED;
  }

  Controller->Config = EFI_PCI_ADDRESS (Bus, Device, Function, 0);
  Path               = Controller->Private.ParentDevicePath;
  Status             = gBS->LocateDevicePath (&gEfiPciRootBridgeIoProtocolGuid, &Path, &Handle);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  Status = gBS->HandleProtocol (Handle, &gEfiPciRootBridgeIoProtocolGuid, (VOID **)&Controller->Root);
  if (EFI_ERROR (Status) || (Controller->Root->SegmentNumber != Segment)) {
    return EFI_UNSUPPORTED;
  }

  Status = Pci->Pci.Read (Pci, EfiPciIoWidthUint32, PCI_VENDOR_ID_OFFSET, 1, &Controller->Id);
  if (EFI_ERROR (Status) || ((UINT16)Controller->Id == MAX_UINT16) || ((UINT16)Controller->Id == 0)) {
    return EFI_DEVICE_ERROR;
  }

  // CIX PciIo reports host addresses. RootBridgeIo expects PCI addresses.
  Status = Pci->GetBarAttributes (Pci, NVME_BAR, NULL, (VOID **)&Descriptor);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  if ((Descriptor->Desc != ACPI_ADDRESS_SPACE_DESCRIPTOR) ||
      (Descriptor->ResType != ACPI_ADDRESS_SPACE_TYPE_MEM) ||
      (Descriptor->AddrLen < NVME_ACQ_OFFSET + sizeof (UINT64)))
  {
    FreePool (Descriptor);
    return EFI_UNSUPPORTED;
  }

  Controller->Bar = Descriptor->AddrRangeMin + Descriptor->AddrTranslationOffset;
  FreePool (Descriptor);
  if ((Controller->Bar == 0) || ((Controller->Bar & EFI_PAGE_MASK) != 0)) {
    return EFI_UNSUPPORTED;
  }

  return CheckEndpoint (Controller, &Command);
}

VOID
OrionNvmeArmHandoff (
  IN NVME_CONTROLLER_PRIVATE_DATA  *Private
  )
{
  ORION_NVME_CONTROLLER  *Controller;
  EFI_STATUS             Status;
  EFI_EVENT              Event;

  Controller           = (ORION_NVME_CONTROLLER *)Private;
  Status               = PrepareController (Controller);
  Controller->Prepared = (BOOLEAN)!EFI_ERROR (Status);
  if (!EFI_ERROR (Status)) {
    Status = gBS->CreateEvent (
                    EVT_SIGNAL_EXIT_BOOT_SERVICES,
                    TPL_NOTIFY,
                    OrionNvmeExitBootServices,
                    Controller,
                    &Event
                    );
    if (!EFI_ERROR (Status)) {
      Controller->ExitEvent = Event;
      return;
    }
  }

  DEBUG ((DEBUG_WARN, "NVMe EBS PCI %08x: handoff unavailable (%r)\n", (UINT32)Controller->Config, Status));
}

EFI_STATUS
OrionNvmeDisarmHandoff (
  IN NVME_CONTROLLER_PRIVATE_DATA  *Private
  )
{
  ORION_NVME_CONTROLLER  *Controller;
  EFI_STATUS             Status;

  Controller = (ORION_NVME_CONTROLLER *)Private;
  if (mResetting) {
    return EFI_ACCESS_DENIED;
  }

  if (Controller->ExitEvent != NULL) {
    Status = gBS->CloseEvent (Controller->ExitEvent);
    if (EFI_ERROR (Status)) {
      return Status;
    }

    Controller->ExitEvent = NULL;
  }

  Controller->Prepared = FALSE;
  return EFI_SUCCESS;
}

BOOLEAN
OrionNvmeOwnsPassThru (
  IN EFI_HANDLE                         Handle,
  IN EFI_NVM_EXPRESS_PASS_THRU_PROTOCOL  *PassThru
  )
{
  NVME_CONTROLLER_PRIVATE_DATA  *Private;

  // A pass-through protocol can belong to another image. Never apply CR
  // to an arbitrary interface, even on a PCI handle we have opened.
  if ((PassThru == NULL) || (PassThru->PassThru != NvmExpressPassThru)) {
    return FALSE;
  }

  Private = BASE_CR (PassThru, NVME_CONTROLLER_PRIVATE_DATA, Passthru);
  return (BOOLEAN)((Private->Signature == NVME_CONTROLLER_PRIVATE_DATA_SIGNATURE) &&
                   (Private->ControllerHandle == Handle) &&
                   (Private->DriverBindingHandle == gNvmExpressDriverBinding.DriverBindingHandle) &&
                   (PassThru->Mode == &Private->PassThruMode));
}

STATIC
ORION_NVME_CONTROLLER *
ResetTarget (
  IN EFI_HANDLE  Handle
  )
{
  EFI_OPEN_PROTOCOL_INFORMATION_ENTRY  *Info;
  EFI_NVM_EXPRESS_PASS_THRU_PROTOCOL   *PassThru;
  NVME_CONTROLLER_PRIVATE_DATA         *Private;
  ORION_NVME_CONTROLLER                *Controller;
  EFI_STATUS                           Status;
  UINTN                                Index;
  UINTN                                Count;
  BOOLEAN                              Owned;

  Info   = NULL;
  Owned  = FALSE;
  Status = gBS->OpenProtocolInformation (Handle, &gEfiPciIoProtocolGuid, &Info, &Count);
  if (EFI_ERROR (Status)) {
    return NULL;
  }

  for (Index = 0; Index < Count; Index++) {
    if (((Info[Index].Attributes & EFI_OPEN_PROTOCOL_BY_DRIVER) != 0) &&
        (Info[Index].AgentHandle == gNvmExpressDriverBinding.DriverBindingHandle) &&
        (Info[Index].ControllerHandle == Handle))
    {
      Owned = TRUE;
      break;
    }
  }

  if (Info != NULL) {
    FreePool (Info);
  }

  if (!Owned) {
    return NULL;
  }

  Status = gBS->OpenProtocol (
                  Handle,
                  &gEfiNvmExpressPassThruProtocolGuid,
                  (VOID **)&PassThru,
                  NULL,
                  NULL,
                  EFI_OPEN_PROTOCOL_GET_PROTOCOL
                  );
  if (EFI_ERROR (Status) || !OrionNvmeOwnsPassThru (Handle, PassThru)) {
    return NULL;
  }

  Private    = NVME_CONTROLLER_PRIVATE_DATA_FROM_PASS_THRU (PassThru);
  Controller = (ORION_NVME_CONTROLLER *)Private;
  return (Controller->Prepared && !Controller->Attempted) ? Controller : NULL;
}

// ResetSystemRuntimeDxe invokes this synchronously before platform reset.
// Discovery is boot-only. Keep binding changes masked at TPL_CALLBACK and
// exclude the TPL_NOTIFY queue timer only during the idle check and SHN write.
STATIC
VOID
EFIAPI
OrionNvmeReset (
  IN EFI_RESET_TYPE  ResetType,
  IN EFI_STATUS      ResetStatus,
  IN UINTN           DataSize,
  IN VOID            *ResetData OPTIONAL
  )
{
  EFI_TPL                OldTpl;
  EFI_TPL                QueueTpl;
  EFI_STATUS             Status;
  EFI_HANDLE             *Handles;
  ORION_NVME_CONTROLLER  *Controller;
  ORION_NVME_CONTROLLER  **Pending;
  UINTN                  Count;
  UINTN                  Index;
  UINTN                  Issued;
  UINTN                  Remaining;

  if (mExiting || mResetting || (mBindings == 0) || (EfiGetCurrentTpl () > TPL_CALLBACK)) {
    return;
  }

  OldTpl     = gBS->RaiseTPL (TPL_CALLBACK);
  mResetting = TRUE;
  Status     = gBS->LocateHandleBuffer (
                      ByProtocol,
                      &gEfiNvmExpressPassThruProtocolGuid,
                      NULL,
                      &Count,
                      &Handles
                      );
  if (EFI_ERROR (Status)) {
    DEBUG ((DEBUG_WARN, "NVMe reset: discovery failed (%r)\n", Status));
    goto Done;
  }

  // Only this invocation owns the work list. Notify every eligible drive
  // before waiting so a single unresponsive drive cannot starve the others.
  Pending = (Count > MAX_UINTN / sizeof (*Pending)) ? NULL : AllocatePool (Count * sizeof (*Pending));
  if (Pending != NULL) {
    Issued = 0;
    for (Index = 0; Index < Count; Index++) {
      Controller = ResetTarget (Handles[Index]);
      if (Controller == NULL) {
        continue;
      }

      QueueTpl = gBS->RaiseTPL (TPL_NOTIFY);
      Status   = RequestShutdown (Controller, TRUE);
      gBS->RestoreTPL (QueueTpl);
      if (!EFI_ERROR (Status)) {
        Pending[Issued++] = Controller;
      } else {
        DEBUG ((DEBUG_WARN, "NVMe reset PCI %08x: SHN skipped (%r)\n", (UINT32)Controller->Config, Status));
      }
    }

    Remaining = NVME_RESET_POLLS;
    for (Index = 0; Index < Issued; Index++) {
      Status = WaitForController (Pending[Index], TRUE, &Remaining);
      if (EFI_ERROR (Status)) {
        DEBUG ((DEBUG_WARN, "NVMe reset PCI %08x: normal shutdown %a, incomplete (%r)\n",
                (UINT32)Pending[Index]->Config, Pending[Index]->JoinedShutdown ? "joined" : "requested", Status));
      } else {
        DEBUG ((DEBUG_INFO, "NVMe reset PCI %08x: normal shutdown %a, confirmed (SHST=2)\n",
                (UINT32)Pending[Index]->Config, Pending[Index]->JoinedShutdown ? "joined" : "requested"));
      }
    }

    FreePool (Pending);
  } else {
    DEBUG ((DEBUG_WARN, "NVMe reset: no memory for shutdown requests\n"));
  }

  FreePool (Handles);
Done:
  mResetting = FALSE;
  gBS->RestoreTPL (OldTpl);
}

VOID
OrionNvmeBindingStarted (
  VOID
  )
{
  EFI_RESET_NOTIFICATION_PROTOCOL  *Notify;
  EFI_STATUS                       Status;

  // Registration can fail independently of a successful controller start.
  // Retry on the next binding without double-registering on namespace starts.
  mBindings++;
  if (!mRegistered) {
    Status = gBS->LocateProtocol (&gEfiResetNotificationProtocolGuid, NULL, (VOID **)&Notify);
    if (!EFI_ERROR (Status)) {
      Status      = Notify->RegisterResetNotify (Notify, OrionNvmeReset);
      mRegistered = (BOOLEAN)((Status == EFI_SUCCESS) || (Status == EFI_ALREADY_STARTED));
      if (!mRegistered) {
        DEBUG ((DEBUG_WARN, "NVMe reset notification unavailable (%r)\n", Status));
      }
    }
  }
}

EFI_STATUS
OrionNvmePrepareUnload (
  VOID
  )
{
  EFI_RESET_NOTIFICATION_PROTOCOL  *Notify;
  EFI_STATUS                       Status;

  if (mResetting || (mBindings != 0)) {
    return EFI_ACCESS_DENIED;
  }

  if (!mRegistered) {
    return EFI_SUCCESS;
  }

  Status = gBS->LocateProtocol (&gEfiResetNotificationProtocolGuid, NULL, (VOID **)&Notify);
  if (!EFI_ERROR (Status)) {
    Status = Notify->UnregisterResetNotify (Notify, OrionNvmeReset);
    if (!EFI_ERROR (Status)) {
      mRegistered = FALSE;
    }
  }

  return Status;
}

VOID
OrionNvmeBindingStopped (
  VOID
  )
{
  EFI_STATUS  Status;

  ASSERT (mBindings != 0);
  if (mBindings == 0) {
    return;
  }

  mBindings--;
  if (mBindings == 0) {
    // The binding is already gone. Keep the image resident on failure
    // and retry unregistration before uninstalling its entry points.
    Status = OrionNvmePrepareUnload ();
    if (EFI_ERROR (Status)) {
      DEBUG ((DEBUG_WARN, "NVMe reset notification retained (%r)\n", Status));
    }
  }
}
#endif
