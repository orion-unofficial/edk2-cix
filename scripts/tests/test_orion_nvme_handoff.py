#!/usr/bin/env python3
"""Compile the CIX NVMe overlay and exercise its actual event against fake EFI I/O."""

from contextlib import contextmanager
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

from reconstruction_common import resolve_ref
from tests.test_firmware_acpi_runtime import ROOT

DRIVER = "edk2-platforms/Platform/CIX/Sky1/Drivers/NvmExpressDxe"
VENDOR = "src/" + DRIVER
OVERLAY = "custom/overlay/" + DRIVER


@contextmanager
def sources(tmp):
    if os.environ.get("SOURCE_TEST_ROOT"):
        yield Path(os.environ["SOURCE_TEST_ROOT"])
        return
    ref = resolve_ref(ROOT, os.environ.get("SOURCE_TEST_REF", "source/unofficial/1.3/current"))
    paths = (VENDOR, OVERLAY, "src/edk2/MdePkg/Include", "src/edk2/ArmPkg/Include")
    with subprocess.Popen(["git", "-C", str(ROOT), "archive", ref, *paths],
                          stdout=subprocess.PIPE) as archive:
        subprocess.run(["tar", "-xf", "-", "-C", tmp], stdin=archive.stdout, check=True)
        if archive.wait():
            raise AssertionError("cannot export NVMe source and EDK2 headers")
    yield tmp


class NvmeHandoffTests(unittest.TestCase):
    def test_binding_and_handoff(self):
        with tempfile.TemporaryDirectory(prefix="orion-nvme-") as directory:
            tmp = Path(directory)
            with sources(tmp) as src:
                driver = src / OVERLAY
                mde = src / "src/edk2/MdePkg/Include"
                cc = ["cc", "-std=gnu11", "-fshort-wchar", "-fno-builtin", "-Wall", "-Werror",
                      "-Wno-unused-but-set-variable", "-DMDEPKG_NDEBUG", "-I" + str(driver),
                      "-I" + str(mde), "-I" + str(mde / "AArch64"),
                      "-I" + str(src / "src/edk2/ArmPkg/Include")]
                inf = (driver / "NvmExpressDxe.inf").read_text()
                self.assertIn("OrionNvmeHandoff.c", inf)
                self.assertIn("gCixTokenSpaceGuid.PcdCustomFirmwareFixesEnable", inf)
                source = (driver / "NvmExpress.c").read_text()
                # Run the full Start, Stop and Unload bodies with the real notification code.
                begin = source.index("EFI_STATUS\nEFIAPI\nNvmExpressDriverBindingStart (")
                end = source.index("/**\n  The entry point for Nvm Express driver", begin)
                child = source.index("EFI_STATUS\nUnregisterNvmeNamespace (")
                child_end = source.index("\n}", child) + 2
                (tmp / "binding.inc").write_text(source[child:child_end] + "\n" + source[begin:end])
                stop = source[source.index("NvmExpressDriverBindingStop ("):]
                self.assertLess(stop.index("OrionNvmeDisarmHandoff"), stop.index("FreePool (Private);"))
                self.assertIn("OrionNvmeArmHandoff (Private);", stop)
                self.assertEqual((driver / "NvmExpressHci.c").read_bytes(),
                                 (src / VENDOR / "NvmExpressHci.c").read_bytes())

                def preprocess(path):
                    result = subprocess.check_output(cc + ["-E", "-P", "-include", "Uefi.h", "-include", "Library/PcdLib.h",
                                                           "-D_PCD_VALUE_PcdCustomFirmwareFixesEnable=0U",
                                                           str(path)])
                    return result.split()

                self.assertEqual(preprocess(driver / "NvmExpress.c"), preprocess(src / VENDOR / "NvmExpress.c"))
                self.assertNotIn(b"OrionNvmeExitBootServices", preprocess(driver / "OrionNvmeHandoff.c"))
                cc.append("-D_PCD_VALUE_PcdCustomFirmwareFixesEnable=1U")
                subprocess.run(cc + ["-fsyntax-only", str(driver / "NvmExpress.c")], check=True)
                (tmp / "test.c").write_text(HARNESS + Path(__file__).with_name("orion_nvme_reset.c").read_text())
                subprocess.run(cc + [str(tmp / "test.c"), "-o", str(tmp / "test")], check=True)
                subprocess.run([str(tmp / "test")], check=True, timeout=10)


HARNESS = r'''
#include <assert.h>
#include <string.h>
#include <stdlib.h>
#undef NULL
#include "NvmExpress.h"
#include <stdarg.h>
static unsigned requested, joined, confirmed, cleared;
static void capture(UINTN level, const char *fmt, ...) {
  if (level != DEBUG_INFO) return;
  if (strstr(fmt,"EN and BME clear")) { cleared++; return; }
  if (!strstr(fmt,"confirmed (SHST=2)")) return;
  if (strstr(fmt,"NVMe EBS")) { confirmed++; return; }
  va_list ap; va_start(ap,fmt); (void)va_arg(ap,UINT32);
  const char *kind=va_arg(ap,const char *);
  if (!strcmp(kind,"requested")) requested++;
  else { assert(!strcmp(kind,"joined")); joined++; }
  va_end(ap);
}
#undef DEBUG
#define DEBUG(x) capture x
#define CIX_RELEASE_LOGGING_DEBUG_LIB_H_
#include "OrionNvmeHandoff.c"

typedef struct {
  ORION_NVME_CONTROLLER Controller;
  EFI_PCI_IO_PROTOCOL Pci;
  EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL Root;
  EFI_ACPI_ADDRESS_SPACE_DESCRIPTOR Descriptor;
  EFI_EVENT_NOTIFY Notify;
  VOID *Context;
  UINT32 Header[6], Version, Cc, Csts;
  UINT64 Queues[2];
  UINTN Reads, Writes, Delay, ConfigReads;
  int FailEvent, FailClose, FailRead, FailWrite, Timeout, Detached, IgnoreBme;
} FIXTURE;

static FIXTURE a, b, *binding;
static int exiting, resetting, lateReadError, delayed, depth;
static EFI_TPL tpl = TPL_APPLICATION;
static unsigned pools, poolFail;
static void resetTests(void);
EFI_GUID gEfiPciRootBridgeIoProtocolGuid;

UINT64 EFIAPI LShiftU64(UINT64 n, UINTN shift) { return n << shift; }
BOOLEAN EFIAPI IsListEmpty(CONST LIST_ENTRY *head) { return head->ForwardLink == head; }
VOID *EFIAPI AllocatePool(UINTN bytes) {
  if (poolFail) return NULL;
  pools++;
  return malloc(bytes);
}
VOID EFIAPI FreePool(VOID *p) {
  assert(!exiting && p);
  if (p == &binding->Descriptor || p == &binding->Controller || p == binding) return;
  assert(pools); pools--; free(p);
}
UINTN EFIAPI MicroSecondDelay(UINTN us) {
  assert(us == 1000);
  if (resetting) {
    assert(tpl == TPL_CALLBACK && ++binding->Delay <= NVME_RESET_POLLS);
    if (delayed && binding->Delay == 2) binding->Csts=9;
  } else {
    assert(exiting && ++binding->Delay <= 10000);
  }
  return us;
}

static EFI_STATUS EFIAPI location(EFI_PCI_IO_PROTOCOL *p, UINTN *s, UINTN *bus, UINTN *d, UINTN *f) {
  assert(!exiting && p==&binding->Pci);
  *s=0; *bus=binding==&a ? 0x61 : 0x92; *d=1; *f=2; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI vendor(EFI_PCI_IO_PROTOCOL *p, EFI_PCI_IO_PROTOCOL_WIDTH w, UINT32 off, UINTN n, VOID *v) {
  assert(!exiting && p==&binding->Pci && w==EfiPciIoWidthUint32 && off==0 && n==1);
  *(UINT32 *)v=binding->Header[0]; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI bar(EFI_PCI_IO_PROTOCOL *p, UINT8 index, UINT64 *supported, VOID **out) {
  assert(!exiting && p==&binding->Pci && index==0 && !supported);
  *out=&binding->Descriptor; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI locate(EFI_GUID *g, EFI_DEVICE_PATH_PROTOCOL **path, EFI_HANDLE *h) {
  assert(!exiting && g==&gEfiPciRootBridgeIoProtocolGuid && *path==binding->Controller.Private.ParentDevicePath);
  *h=&binding->Root; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI handle(EFI_HANDLE h, EFI_GUID *g, VOID **out) {
  if (g==&gEfiComponentNameProtocolGuid || g==&gEfiComponentName2ProtocolGuid) return EFI_NOT_FOUND;
  assert(!exiting && g==&gEfiPciRootBridgeIoProtocolGuid && h==&binding->Root);
  *out=h; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI create(UINT32 type, EFI_TPL tpl, EFI_EVENT_NOTIFY notify, VOID *ctx, EFI_EVENT *out) {
  if (type==(EVT_TIMER | EVT_NOTIFY_SIGNAL)) {
    assert(tpl==TPL_NOTIFY); *out=&binding->Pci; return EFI_SUCCESS;
  }
  assert(!exiting && type==EVT_SIGNAL_EXIT_BOOT_SERVICES && tpl==TPL_NOTIFY && !binding->Notify);
  *out=(VOID *)1;
  if (binding->FailEvent) return EFI_OUT_OF_RESOURCES;
  binding->Notify=notify; binding->Context=ctx; *out=binding; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI closeEvent(EFI_EVENT ev) {
  if (ev==&binding->Pci) return EFI_SUCCESS;
  assert(!exiting && ev==binding && binding->Notify);
  if (binding->FailClose) return EFI_INVALID_PARAMETER;
  binding->Notify=NULL; return EFI_SUCCESS;
}
static EFI_BOOT_SERVICES bs = {
  .CreateEvent=create, .CloseEvent=closeEvent, .LocateDevicePath=locate, .HandleProtocol=handle
};
EFI_BOOT_SERVICES *gBS=&bs;

#define ROOT_ARGS EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL *r, EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL_WIDTH w, UINT64 addr, UINTN n, VOID *out
static UINT64 config(void) { return binding==&a ? 0x61010200 : 0x92010200; }
static EFI_STATUS EFIAPI cfgRead(ROOT_ARGS) {
  if (resetting) {
    assert(tpl==TPL_NOTIFY);
    binding=r==&a.Root ? &a : &b;
  }
  assert(r==&binding->Root);
  if (exiting || resetting) binding->ConfigReads++;
  if (addr==config()) {
    assert(w==EfiPciWidthUint32 && n==6);
    memcpy(out, binding->Header, 24);
  } else {
    assert(addr==config()+4 && w==EfiPciWidthUint16 && n==1);
    *(UINT16 *)out=(UINT16)binding->Header[1];
  }
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI cfgWrite(ROOT_ARGS) {
  assert(exiting && r==&binding->Root && addr==config()+4 && w==EfiPciWidthUint16 && n==1);
  assert(++binding->Writes==3 && *(UINT16 *)out==0x402 && !(binding->Csts & BIT0));
  if (!binding->IgnoreBme) binding->Header[1]=0x402;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI memRead(ROOT_ARGS) {
  if (resetting) binding=r==&a.Root ? &a : &b;
  FIXTURE *x=binding;
  assert(((UINTN)out & 3) == 0);
  assert((exiting || resetting) && r==&x->Root && w==EfiPciWidthUint32);
  if (resetting && tpl==TPL_CALLBACK && lateReadError) return EFI_DEVICE_ERROR;
  x->Reads++;
  if (x->FailRead) return EFI_DEVICE_ERROR;
  if (addr==x->Controller.Bar + NVME_ASQ_OFFSET) {
    assert(n==4); memcpy(out, x->Queues, 16); return EFI_SUCCESS;
  }
  assert(n==1);
  switch (addr-x->Controller.Bar) {
    case NVME_VER_OFFSET: memcpy(out, &x->Version, 4); break;
    case NVME_CC_OFFSET: memcpy(out, &x->Cc, 4); break;
    case NVME_CSTS_OFFSET: memcpy(out, &x->Csts, 4); break;
    default: assert(0);
  }
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI memWrite(ROOT_ARGS) {
  FIXTURE *x=binding;
  assert(((UINTN)out & 3) == 0);
  assert((exiting || (resetting && tpl==TPL_NOTIFY)) && r==&x->Root && w==EfiPciWidthUint32 && n==1 && addr==x->Controller.Bar+NVME_CC_OFFSET);
  memcpy(&x->Cc,out,4);
  x->Writes++;
  assert(x->Writes<=2 && x->Cc==(x->Writes==1 ? 0x460001U|BIT14 : 0x460000U|BIT14));
  if (x->FailWrite) return EFI_DEVICE_ERROR;
  if (x->Timeout!=(int)x->Writes) x->Csts = x->Writes==1 ? 9 : 0;
  if (x->Detached==(int)x->Writes) x->Header[0]=MAX_UINT32;
  return EFI_SUCCESS;
}

static void arm(FIXTURE *x) {
  binding=x;
  OrionNvmeArmHandoff(&x->Controller.Private);
}
static void init(FIXTURE *x) {
  memset(x,0,sizeof(*x));
  x->Pci.GetLocation=location; x->Pci.Pci.Read=vendor; x->Pci.GetBarAttributes=bar;
  x->Root.Pci.Read=cfgRead; x->Root.Pci.Write=cfgWrite;
  x->Root.Mem.Read=memRead; x->Root.Mem.Write=memWrite;
  x->Descriptor.Desc=ACPI_ADDRESS_SPACE_DESCRIPTOR; x->Descriptor.ResType=ACPI_ADDRESS_SPACE_TYPE_MEM;
  x->Descriptor.AddrRangeMin=x==&a ? 0x100000 : 0x100100000ULL;
  x->Descriptor.AddrTranslationOffset=0x200000;
  x->Descriptor.AddrLen=0x4000;
  x->Header[0]=0x12345678; x->Header[1]=0x406; x->Header[2]=0x01080203;
  x->Header[4]=x==&a ? 0x300000 : 0x300004; x->Header[5]=x==&a ? 0 : 1;
  x->Version=0x20000; x->Cc=0x460001; x->Csts=1;
  x->Queues[0]=0x410000000ULL; x->Queues[1]=x->Queues[0]+4096;
  NVME_CONTROLLER_PRIVATE_DATA *p=&x->Controller.Private;
  p->SqBufferPciAddr[0]=(VOID *)(UINTN)x->Queues[0];
  p->CqBufferPciAddr[0]=(VOID *)(UINTN)x->Queues[1];
  p->AsyncPassThruQueue.ForwardLink=&p->AsyncPassThruQueue;
  p->UnsubmittedSubtasks.ForwardLink=&p->UnsubmittedSubtasks;
  p->PciIo=&x->Pci;
}
static void signalExit(FIXTURE *x) {
  binding=x; exiting=1; gBS=NULL;
  x->Notify(x,x->Context);
  gBS=&bs; exiting=0;
}

#define SKIP(change) do { init(&a); arm(&a); change; signalExit(&a); assert(!a.Writes); } while (0)
int main(void) {
  resetTests();
  assert(requested==2 && joined==1 && !confirmed && !cleared);
  init(&a); init(&b); arm(&a); arm(&b);
  assert(a.Notify && b.Notify && a.Context!=b.Context);
  a.Notify(&b,a.Context); assert(!a.Controller.Attempted);
  signalExit(&b); assert(!a.Writes && b.Writes==3);
  signalExit(&a); signalExit(&a); assert(a.Writes==3 && a.ConfigReads==4);
  assert(confirmed==2 && cleared==2);

  init(&a); a.FailEvent=1; arm(&a); assert(!a.Controller.ExitEvent && !a.Notify);
  assert(!OrionNvmeDisarmHandoff(&a.Controller.Private));
  a.FailEvent=0; arm(&a); a.FailClose=1;
  assert(EFI_ERROR(OrionNvmeDisarmHandoff(&a.Controller.Private)) && a.Notify);
  a.FailClose=0; assert(!OrionNvmeDisarmHandoff(&a.Controller.Private) && !a.Notify);
  arm(&a); assert(a.Notify);
  init(&a); a.Header[4]+=4096; arm(&a); assert(!a.Notify);
  init(&a); a.Descriptor.AddrLen=16; arm(&a); assert(!a.Notify);
  SKIP(a.Header[0]++); SKIP(a.Header[2]=0); SKIP(a.Header[3]=BIT16);
  SKIP(a.Header[4]+=4096); SKIP(a.Header[1]=2); SKIP(a.Header[1]=4);
  assert(!a.Reads);
  SKIP(a.Controller.Private.AsyncPassThruQueue.ForwardLink=NULL);
  SKIP(a.Controller.Private.UnsubmittedSubtasks.ForwardLink=NULL);
  SKIP(a.Controller.Private.SqTdbl[0].Sqt=1);
  SKIP(a.Controller.Private.SqTdbl[1].Sqt=1);
  SKIP(a.Controller.Private.SqTdbl[2].Sqt=1);
  assert(!a.ConfigReads);
  SKIP(a.Csts=0); SKIP(a.Csts=3); SKIP(a.Csts=9); SKIP(a.Csts=MAX_UINT32);
  SKIP(a.Cc=0); SKIP(a.Cc|=BIT14); SKIP(a.Version=0); SKIP(a.FailRead=1);
  SKIP(a.Queues[0]++); SKIP(a.Queues[1]++);
  init(&a); arm(&a); a.FailWrite=1; signalExit(&a); assert(a.Writes==1);
  init(&a); arm(&a); a.Detached=1; signalExit(&a); assert(a.Writes==1);
  init(&a); arm(&a); a.Detached=2; signalExit(&a); assert(a.Writes==2);
  for (int i=1;i<=2;i++) {
    confirmed=cleared=0;
    init(&a); arm(&a); a.Timeout=i; signalExit(&a); signalExit(&a);
    assert(confirmed==(unsigned)(i==2) && !cleared);
    assert(a.Writes==(UINTN)i && a.Delay==10000 && a.Header[1]==0x406);
  }
  init(&a); arm(&a); a.IgnoreBme=1; exiting=1;
  assert(EFI_ERROR(QuiesceController(&a.Controller)));
  gBS=NULL;
  OrionNvmeReset(EfiResetCold,0,0,NULL);
  return 0;
}
'''
