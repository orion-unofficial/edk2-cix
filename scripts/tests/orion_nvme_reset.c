// Host services for the CIX DriverBinding and reset callback. Included by
// test_orion_nvme_handoff.py after the common PCI/MMIO fixture.
EFI_DRIVER_BINDING_PROTOCOL gNvmExpressDriverBinding;
EFI_NVM_EXPRESS_PASS_THRU_MODE gEfiNvmExpressPassThruMode;
EFI_DRIVER_SUPPORTED_EFI_VERSION_PROTOCOL gNvmExpressDriverSupportedEfiVersion;
EFI_GUID gEfiResetNotificationProtocolGuid, gEfiPciIoProtocolGuid, gEfiDevicePathProtocolGuid;
EFI_GUID gEfiNvmExpressPassThruProtocolGuid, gEfiDriverBindingProtocolGuid;
EFI_GUID gEfiComponentNameProtocolGuid, gEfiComponentName2ProtocolGuid, gEfiDriverSupportedEfiVersionProtocolGuid;

static EFI_RESET_SYSTEM callback;
static unsigned bound, fail, registrations, removals, unloads, closed, stalls;
static NVME_DEVICE_PRIVATE_DATA child;
EFI_GUID gEfiBlockIoProtocolGuid, gEfiBlockIo2ProtocolGuid, gEfiDiskInfoProtocolGuid, gEfiStorageSecurityCommandProtocolGuid;
static EFI_NVM_EXPRESS_PASS_THRU_PROTOCOL foreign;
enum {
  ABSENT=1, REGISTER, UNREGISTER, DISCOVERY, INFO, NO_OPENS, WRONG_AGENT,
  WRONG_HANDLE, CHILD, GET, FOREIGN, INSTALL, UNINSTALL, DISCONNECT, NO_STOP, PCI, ATTRS, SHORT_MAP
};
#define IMAGE (&gNvmExpressDriverBinding)
static unsigned bit(EFI_HANDLE h) { assert(h==&a || h==&b); return h==&a ? 1 : 2; }
static EFI_TPL EFIAPI raise(EFI_TPL newTpl) {
  EFI_TPL old=tpl; assert(newTpl>=old); tpl=newTpl; return old;
}
static VOID EFIAPI restore(EFI_TPL old) { assert(old<=tpl); tpl=old; }
EFI_TPL EFIAPI EfiGetCurrentTpl(VOID) { return tpl; }

static EFI_STATUS EFIAPI add(EFI_RESET_NOTIFICATION_PROTOCOL *this, EFI_RESET_SYSTEM f) {
  registrations++;
  if (fail==REGISTER) return EFI_OUT_OF_RESOURCES;
  assert(!callback); callback=f; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI removeReset(EFI_RESET_NOTIFICATION_PROTOCOL *this, EFI_RESET_SYSTEM f) {
  assert(callback==f); removals++;
  if (fail==UNREGISTER) return EFI_INVALID_PARAMETER;
  callback=NULL; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI find(EFI_GUID *guid,VOID *key,VOID **result) {
  static EFI_RESET_NOTIFICATION_PROTOCOL provider={add, removeReset};
  assert(guid==&gEfiResetNotificationProtocolGuid && !key);
  if (fail==ABSENT) return EFI_NOT_FOUND;
  *result=&provider; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI handles(EFI_LOCATE_SEARCH_TYPE type, EFI_GUID *g, VOID *key,
                                 UINTN *n, EFI_HANDLE **out) {
  assert(g==&gEfiNvmExpressPassThruProtocolGuid && type==ByProtocol && !key);
  if (fail==DISCOVERY) return EFI_OUT_OF_RESOURCES;
  if (!bound) return EFI_NOT_FOUND;
  *out=malloc(2*sizeof(EFI_HANDLE)); pools++; *n=0;
  if (bound&1) (*out)[(*n)++]=&a;
  if (bound&2) (*out)[(*n)++]=&b;
  if (resetting && !depth++) callback(EfiResetWarm,0,0,NULL);
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI info(EFI_HANDLE h, EFI_GUID *g, EFI_OPEN_PROTOCOL_INFORMATION_ENTRY **out, UINTN *n) {
  assert(g==&gEfiPciIoProtocolGuid && tpl==TPL_CALLBACK && resetting);
  if (fail==INFO) return EFI_OUT_OF_RESOURCES;
  *out=calloc(1,sizeof(**out)); pools++;
  *n=fail==NO_OPENS ? 0 : 1;
  (*out)->AgentHandle=fail==WRONG_AGENT ? NULL : IMAGE;
  (*out)->ControllerHandle=fail==WRONG_HANDLE ? NULL : h;
  (*out)->Attributes=fail==CHILD ? EFI_OPEN_PROTOCOL_BY_CHILD_CONTROLLER : EFI_OPEN_PROTOCOL_BY_DRIVER;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI openProtocol(EFI_HANDLE h, EFI_GUID *g, VOID **out,
                                      EFI_HANDLE agent, EFI_HANDLE ctrl, UINT32 flags) {
  FIXTURE *x=h;
  if (h==&child && g==&gEfiBlockIoProtocolGuid) { *out=&child.BlockIo; return EFI_SUCCESS; }
  if (g==&gEfiPciIoProtocolGuid && fail==PCI) return EFI_ACCESS_DENIED;
  if (g==&gEfiNvmExpressPassThruProtocolGuid) {
    assert(flags==EFI_OPEN_PROTOCOL_GET_PROTOCOL);
    if (!(bound&bit(h)) || fail==GET) return EFI_NOT_FOUND;
    *out=fail==FOREIGN ? &foreign : &x->Controller.Private.Passthru;
    return EFI_SUCCESS;
  }
  assert(flags==EFI_OPEN_PROTOCOL_BY_DRIVER && agent==IMAGE && ctrl==h);
  *out=g==&gEfiPciIoProtocolGuid ? (VOID *)&x->Pci : h;
  return (bound&bit(h)) ? EFI_ALREADY_STARTED : EFI_SUCCESS;
}
static EFI_STATUS EFIAPI closeProtocol(EFI_HANDLE h, EFI_GUID *g, EFI_HANDLE agent, EFI_HANDLE ctrl) {
  assert(h==ctrl && agent==IMAGE); closed++; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI install(EFI_HANDLE *h,...) {
  if (fail==INSTALL) return EFI_OUT_OF_RESOURCES;
  bound|=bit(*h); return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI uninstall(EFI_HANDLE h,...) {
  if (h==IMAGE) { assert(!callback && !bound); unloads++; return EFI_SUCCESS; }
  if (fail==UNINSTALL) return EFI_ACCESS_DENIED;
  bound&=~bit(h); return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI release(VOID *p) { FreePool(p); return EFI_SUCCESS; }
static EFI_STATUS EFIAPI timer(EFI_EVENT e, EFI_TIMER_DELAY d, UINT64 interval) { return EFI_SUCCESS; }
static EFI_STATUS EFIAPI attrs(EFI_PCI_IO_PROTOCOL *p, EFI_PCI_IO_PROTOCOL_ATTRIBUTE_OPERATION op,
                                UINT64 mask, UINT64 *out) { return fail==ATTRS ? EFI_DEVICE_ERROR : EFI_SUCCESS; }
static EFI_STATUS EFIAPI buffer(EFI_PCI_IO_PROTOCOL *p, EFI_ALLOCATE_TYPE type, EFI_MEMORY_TYPE mem,
                                 UINTN pages, VOID **out, UINT64 flags) { *out=p; return EFI_SUCCESS; }
static EFI_STATUS EFIAPI map(EFI_PCI_IO_PROTOCOL *p, EFI_PCI_IO_PROTOCOL_OPERATION op,
                             VOID *ptr, UINTN *size, EFI_PHYSICAL_ADDRESS *addr, VOID **mapping) {
  if (fail==SHORT_MAP) *size-=4096;
  *addr=0x410000000ULL; *mapping=p; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI unmap(EFI_PCI_IO_PROTOCOL *p, VOID *m) { assert(m==p); return EFI_SUCCESS; }
static EFI_STATUS EFIAPI releaseBuffer(EFI_PCI_IO_PROTOCOL *p, UINTN pages, VOID *ptr) {
  assert(ptr==p && pages==6); return EFI_SUCCESS;
}
VOID *EFIAPI AllocateZeroPool(UINTN size) {
  assert(size==sizeof(binding->Controller)); return &binding->Controller;
}
UINT64 EFIAPI MultU64x32(UINT64 x, UINT32 y) { return x*y; }
VOID *EFIAPI CopyMem(VOID *p, CONST VOID *q, UINTN size) { return memcpy(p,q,size); }
LIST_ENTRY *EFIAPI InitializeListHead(LIST_ENTRY *p) { p->ForwardLink=p->BackLink=p; return p; }
BOOLEAN EFIAPI IsDevicePathEnd(CONST VOID *p) { return TRUE; }
EFI_STATUS EFIAPI NvmExpressPassThru(EFI_NVM_EXPRESS_PASS_THRU_PROTOCOL *p, UINT32 id,
                                     EFI_NVM_EXPRESS_PASS_THRU_COMMAND_PACKET *cmd, EFI_EVENT e) {
  assert(0); return EFI_UNSUPPORTED;
}
EFI_STATUS EFIAPI NvmExpressGetNamespace(EFI_NVM_EXPRESS_PASS_THRU_PROTOCOL *p,
                                        EFI_DEVICE_PATH_PROTOCOL *path, UINT32 *id) { return EFI_UNSUPPORTED; }
EFI_STATUS EFIAPI NvmExpressGetNextNamespace(EFI_NVM_EXPRESS_PASS_THRU_PROTOCOL *p,
                                            UINT32 *id) { return EFI_NOT_FOUND; }
EFI_STATUS EFIAPI NvmExpressBuildDevicePath(EFI_NVM_EXPRESS_PASS_THRU_PROTOCOL *p,
                                           UINT32 id, EFI_DEVICE_PATH_PROTOCOL **path) { return EFI_UNSUPPORTED; }
EFI_STATUS NvmeControllerInit(NVME_CONTROLLER_PRIVATE_DATA *p) { p->ControllerData=(VOID *)binding; return EFI_SUCCESS; }
static EFI_STATUS DiscoverAllNamespaces(NVME_CONTROLLER_PRIVATE_DATA *p) { return EFI_SUCCESS; }
static EFI_STATUS EnumerateNvmeDevNamespace(NVME_CONTROLLER_PRIVATE_DATA *p, UINT32 id) { return EFI_SUCCESS; }
EFI_STATUS EFIAPI FreeUnicodeStringTable(EFI_UNICODE_STRING_TABLE *t) { assert(0); return EFI_SUCCESS; }
static EFI_STATUS EFIAPI stall(UINTN us) {
  assert(us==100 && ++stalls<=50000); return EFI_SUCCESS;
}
static VOID EFIAPI ProcessAsyncTaskList(EFI_EVENT e, VOID *ctx) { assert(0); }

#include "binding.inc"

static EFI_STATUS start(FIXTURE *x) {
  binding=x;
  if (!(bound&bit(x))) {
    init(x);
    x->Pci.Attributes=attrs; x->Pci.AllocateBuffer=buffer; x->Pci.Map=map;
    x->Pci.Unmap=unmap; x->Pci.FreeBuffer=releaseBuffer;
  }
  return NvmExpressDriverBindingStart(IMAGE,x,NULL);
}
static EFI_STATUS stop(FIXTURE *x) {
  binding=x;
  return NvmExpressDriverBindingStop(IMAGE,x,0,NULL);
}
static EFI_STATUS EFIAPI disconnect(EFI_HANDLE h, EFI_HANDLE driver, EFI_HANDLE child) {
  assert(driver==IMAGE && !child);
  if (fail==DISCONNECT) return EFI_DEVICE_ERROR;
  if (fail==NO_STOP) return EFI_SUCCESS;
  return stop(h);
}
static void reset(EFI_RESET_TYPE type) {
  EFI_TPL old=tpl;
  assert(callback);
  resetting=1; depth=0; callback(type,0,0,NULL); resetting=0;
  assert(old==tpl && !pools && depth<=1);
}
static void resetTests(void) {
  bs.LocateProtocol=find; bs.LocateHandleBuffer=handles; bs.OpenProtocolInformation=info;
  bs.OpenProtocol=openProtocol; bs.CloseProtocol=closeProtocol; bs.FreePool=release;
  bs.RaiseTPL=raise; bs.RestoreTPL=restore; bs.SetTimer=timer;
  bs.InstallMultipleProtocolInterfaces=install; bs.UninstallMultipleProtocolInterfaces=uninstall;
  bs.DisconnectController=disconnect;
  bs.Stall=stall;
  IMAGE->DriverBindingHandle=IMAGE;
  fail=PCI; assert(EFI_ERROR(start(&a)) && closed==1);
  fail=ATTRS; assert(EFI_ERROR(start(&a)) && closed==3);
  fail=SHORT_MAP; assert(EFI_ERROR(start(&a)) && closed==5 && !mBindings);
  fail=INSTALL; assert(EFI_ERROR(start(&a)) && !bound && !registrations && !a.Notify);
  fail=ABSENT; assert(!start(&a) && !callback && a.Notify);
  assert(!stop(&a) && !removals);
  fail=REGISTER; assert(!start(&a) && !callback);
  fail=0; assert(!start(&b) && callback && registrations==2);
  assert(!start(&b) && registrations==2 && mBindings==2);
  unsigned original=closed;
  fail=GET; assert(EFI_ERROR(start(&a)) && closed==original);
  fail=FOREIGN; assert(EFI_ERROR(stop(&a)) && a.Notify && mBindings==2);
  fail=UNINSTALL; assert(EFI_ERROR(stop(&a)) && a.Notify && mBindings==2);
  fail=0; a.FailClose=1; assert(EFI_ERROR(stop(&a)) && a.Notify && mBindings==2); a.FailClose=0;
  for (fail=DISCOVERY;fail<=FOREIGN;fail++) reset(EfiResetWarm);
  fail=0; poolFail=1; reset(EfiResetCold); poolFail=0;
  tpl=TPL_NOTIFY; reset(EfiResetCold); tpl=TPL_HIGH_LEVEL; reset(EfiResetShutdown);
  assert(!a.ConfigReads && !b.ConfigReads);
  tpl=TPL_CALLBACK;
  a.Timeout=1; b.Timeout=1; reset(EfiResetShutdown);
  assert(!requested && !joined);
  assert(a.Delay==NVME_RESET_POLLS && !b.Delay && a.Writes==1 && b.Writes==1);
  assert(a.Header[1]==0x406 && b.Header[1]==0x406);
  a.Csts=9; b.Csts=9; reset(EfiResetCold); assert(a.Writes==1 && b.Writes==1);
  tpl=TPL_APPLICATION;
  assert(!stop(&b) && !removals);
  fail=UNREGISTER; assert(!stop(&a) && callback && removals==1);
  reset(EfiResetCold); assert(!depth);
  assert(EFI_ERROR(NvmExpressUnload(IMAGE)) && !unloads);
  fail=0; assert(!start(&a) && registrations==2);
  fail=DISCOVERY; assert(EFI_ERROR(NvmExpressUnload(IMAGE)) && callback && !unloads);
  for (fail=DISCONNECT; fail<=NO_STOP; fail++) assert(EFI_ERROR(NvmExpressUnload(IMAGE)) && !unloads && !pools);
  fail=0; assert(!NvmExpressUnload(IMAGE) && !callback && unloads==1 && !pools);
#define SKIP_RESET(change) do { assert(!start(&a)); change; reset(EfiResetCold); \
  assert(!a.Writes); assert(!stop(&a)); } while(0)
  SKIP_RESET(a.Header[0]=MAX_UINT32); SKIP_RESET(a.Header[1]=0); SKIP_RESET(a.Header[4]+=4096);
  SKIP_RESET(a.Queues[0]++); SKIP_RESET(a.FailRead=1); SKIP_RESET(a.Cc=0); SKIP_RESET(a.Csts=0);
  SKIP_RESET(a.Csts=3); SKIP_RESET(a.Csts=9); SKIP_RESET(a.Csts=MAX_UINT32);
  SKIP_RESET(a.Cc|=BIT15);
  for (int q=0;q<3;q++) {
    assert(!start(&a)); stalls=0;
    a.Controller.Private.SqTdbl[q].Sqt=1;
    reset(EfiResetWarm);
    assert(!a.ConfigReads && EFI_ERROR(stop(&a)) && a.Notify && stalls==50000);
    a.Controller.Private.SqTdbl[q].Sqt=0;
    assert(!stop(&a));
  }
  stalls=0;
  assert(!start(&a));
  NVME_CONTROLLER_PRIVATE_DATA *p=&a.Controller.Private;
  p->Signature=0; reset(EfiResetCold); p->Signature=NVME_CONTROLLER_PRIVATE_DATA_SIGNATURE;
  p->ControllerHandle=&b; reset(EfiResetCold); p->ControllerHandle=&a;
  p->DriverBindingHandle=&b; reset(EfiResetCold); p->DriverBindingHandle=IMAGE;
  EFI_HANDLE ns=&child;
  child.Signature=NVME_DEVICE_PRIVATE_DATA_SIGNATURE;
  assert(EFI_ERROR(NvmExpressDriverBindingStop(IMAGE,&a,1,&ns)) && stalls==50000 && a.Notify);
  stalls=0;
  p->AsyncPassThruQueue.ForwardLink=NULL; reset(EfiResetCold);
  assert(EFI_ERROR(stop(&a)) && stalls==50000 && a.Notify && callback && mBindings==1);
  InitializeListHead(&p->AsyncPassThruQueue);
  p->UnsubmittedSubtasks.ForwardLink=NULL; reset(EfiResetCold); InitializeListHead(&p->UnsubmittedSubtasks);
  assert(!a.Writes && !a.ConfigReads);
  a.FailWrite=1; reset(EfiResetCold); assert(a.Writes==1 && !a.Delay && !stop(&a));
  assert(!start(&a)); lateReadError=1; reset(EfiResetCold); lateReadError=0;
  assert(a.Writes==1 && !a.Delay && !stop(&a));
  assert(!start(&a)); a.Cc|=BIT14; a.Csts=5; delayed=1; reset(EfiResetWarm); delayed=0;
  assert(!requested && joined==1);
  assert(!a.Writes && a.Delay==2 && !stop(&a));
  assert(!start(&a)); assert(!start(&b));
  a.FailRead=1; reset(EfiResetShutdown);
  assert(!a.Writes && b.Writes==1 && b.Csts==9 && !stop(&b) && !stop(&a));
  assert(!start(&a)); reset(EfiResetPlatformSpecific); reset(EfiResetWarm);
  assert(a.Writes==1 && a.Csts==9 && !a.Delay);
  signalExit(&a);
  assert(a.Writes==1 && a.Header[1]==0x406 && !a.Delay && !pools);
  // The remaining fixture cases simulate fresh boots.
  mExiting=FALSE;
  assert(!stop(&a) && !callback);
}
