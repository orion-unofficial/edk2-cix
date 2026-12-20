// SPDX-License-Identifier: GPL-3.0-only
// Host execution of CIX PciBusDxe using EDK2 types. No physical I/O.
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MDEPKG_NDEBUG
static int hotplug;
#define _PCD_GET_MODE_BOOL_PcdPciBusHotplugDeviceSupport hotplug
#define _PCD_GET_MODE_BOOL_PcdPciBridgeIoAlignmentProbe 0
#define _PCD_GET_MODE_BOOL_PcdPciDegradeResourceForOptionRom 0
#define _PCD_GET_MODE_BOOL_PcdUnalignedPciIoEnable 0
#define _PCD_GET_MODE_BOOL_PcdSrIovSupport 0
#define _PCD_GET_MODE_BOOL_PcdAriSupport 0
#define _PCD_GET_MODE_BOOL_PcdMrIovSupport 0
#define _PCD_GET_MODE_BOOL_PcdPcieResizableBarSupport 0
#define _PCD_GET_MODE_32_PcdSrIovSystemPageSize 0
#define _PCD_GET_MODE_32_PcdMaximumLinkedListLength 0
static int fixes;
#define _PCD_VALUE_PcdCustomFirmwareFixesEnable fixes

#undef NULL
#include "PciBus.h"
#undef DEBUG_CODE
#undef REPORT_STATUS_CODE_WITH_EXTENDED_DATA
#undef REPORT_STATUS_CODE_WITH_DEVICE_PATH
#define DEBUG_CODE(code)
#define REPORT_STATUS_CODE_WITH_EXTENDED_DATA(...) ((void)0)
#define REPORT_STATUS_CODE_WITH_DEVICE_PATH(...) ((void)0)
#define PciRomAddImageMapping(...) abort()
#define ProcessOpRomImage(...) abort()
#define ContainEfiImage(...) FALSE
#define ResetPowerManagementFeature(...) ((void)0)
#define GetResourcePaddingForHpb(...) abort()
#define GetOpRomInfo(...) ((void)0)
#define InitializePciDriverOverrideInstance(...) ((void)0)
#define InitializePciLoadFile2(...) ((void)0)
#include "LinkedList.c"
#include "PciCommand.c"
#include "PciLib.c"
#include "PciResourceSupport.c"
#include "PciEnumerator.c"
#include "PciEnumeratorSupport.c"
#include "PciIo.c"
#include "PciDeviceSupport.c"

typedef EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL ROOT_IO;
typedef EFI_PCI_HOST_BRIDGE_RESOURCE_ALLOCATION_PROTOCOL HOST;
typedef EFI_ACPI_ADDRESS_SPACE_DESCRIPTOR DESC;
typedef EFI_PCI_ROOT_BRIDGE_IO_PROTOCOL_WIDTH WIDTH;
PCI_ROOT_BRIDGE_RESOURCE_APPETURE mPcieResourceAppeture[PCIE_MAX_ROOTBRIDGE];
EFI_PCI_PLATFORM_PROTOCOL *gPciPlatformProtocol;
EFI_PCI_OVERRIDE_PROTOCOL *gPciOverrideProtocol;
EFI_INCOMPATIBLE_PCI_DEVICE_SUPPORT_PROTOCOL *gIncompatiblePciDeviceSupport;
EDKII_DEVICE_SECURITY_PROTOCOL *mDeviceSecurityProtocol;
EDKII_IOMMU_PROTOCOL *mIoMmuProtocol;
EFI_DRIVER_BINDING_PROTOCOL gPciBusDriverBinding;
EFI_GUID gEfiPciRootBridgeIoProtocolGuid, gEfiPciHostBridgeResourceAllocationProtocolGuid;
EFI_GUID gEfiDevicePathProtocolGuid, gEfiPciIoProtocolGuid, gEfiLoadFile2ProtocolGuid;
EFI_GUID gEdkiiDeviceIdentifierTypePciGuid, gEfiIncompatiblePciDeviceSupportProtocolGuid;
EFI_GUID gEfiBusSpecificDriverOverrideProtocolGuid;
BOOLEAN gFullEnumeration = TRUE;
UINT64 gAllOne = MAX_UINT64, gAllZero;

// Verify firmware pool ownership, then reclaim the vendor control's leaked
// synthetic-root children between cases.
static VOID *allocations[128];
static UINTN outstanding;
VOID *EFIAPI AllocateZeroPool(UINTN n) {
  assert(outstanding < ARRAY_SIZE(allocations));
  return allocations[outstanding++] = calloc(1, n);
}
VOID EFIAPI FreePool(VOID *p) {
  for (UINTN i = 0; i < outstanding; i++) {
    if (allocations[i] == p) {
      free(p);
      allocations[i] = allocations[--outstanding];
      return;
    }
  }
  abort();
}
static void check_pool(void) {
  if (fixes) assert(!outstanding);
  while (outstanding) FreePool(allocations[outstanding - 1]);
}
VOID *EFIAPI ZeroMem(VOID *p, UINTN n) { return memset(p, 0, n); }
VOID *EFIAPI CopyMem(VOID *d, CONST VOID *s, UINTN n) { return memcpy(d, s, n); }
UINT64 EFIAPI LShiftU64(UINT64 v, UINTN n) { return v << n; }
UINT64 EFIAPI RShiftU64(UINT64 v, UINTN n) { return v >> n; }
EFI_GUID *EFIAPI CopyGuid(EFI_GUID *d, CONST EFI_GUID *s) { return memcpy(d, s, sizeof(*d)); }
EFI_STATUS LoadOpRomImage(PCI_IO_DEVICE *d, UINT64 a) { abort(); }
EFI_DEVICE_PATH_PROTOCOL *EFIAPI AppendDevicePathNode(CONST EFI_DEVICE_PATH_PROTOCOL *p,
                                                     CONST EFI_DEVICE_PATH_PROTOCOL *n) {
  return AllocateZeroPool(sizeof(*p));
}
static EFI_TPL EFIAPI raise_tpl(EFI_TPL level) { return TPL_APPLICATION; }
static VOID EFIAPI restore_tpl(EFI_TPL level) {}
static EFI_STATUS EFIAPI locate(EFI_GUID *guid, VOID *registration, VOID **out) { return EFI_NOT_FOUND; }
static EFI_STATUS EFIAPI install(EFI_HANDLE *h, ...) { *h = h; return EFI_SUCCESS; }
static EFI_STATUS EFIAPI open_protocol(EFI_HANDLE h, EFI_GUID *guid, VOID **interface,
                                       EFI_HANDLE a, EFI_HANDLE child, UINT32 attributes) {
  if (guid != &gEfiPciRootBridgeIoProtocolGuid) return EFI_UNSUPPORTED;
  *interface = h;
  return EFI_SUCCESS;
}
static EFI_BOOT_SERVICES services = {
  .RaiseTPL = raise_tpl, .RestoreTPL = restore_tpl, .LocateProtocol = locate,
  .InstallMultipleProtocolInterfaces = install, .OpenProtocol = open_protocol
};
EFI_BOOT_SERVICES *gBS = &services;

EFI_DEVICE_PATH_PROTOCOL *EFIAPI NextDevicePathNode(CONST VOID *n) { abort(); }
BOOLEAN EFIAPI IsDevicePathEnd(CONST VOID *n) { abort(); }
UINT16 EFIAPI SetDevicePathNodeLength(VOID *n, UINTN len) { return len; }
INTN EFIAPI HighBitSet32(UINT32 x) { return x ? 31 - __builtin_clz(x) : -1; }
EFI_PCI_HOT_PLUG_INIT_PROTOCOL *gPciHotPlugInit;

// A PPB at c0:00, then a mixed NIC, I/O-only endpoint and NVMe at c1:00..02.
// Probe writes read back implementation masks. There is no port I/O backend.
enum { PPB, NIC, LEGACY, NVME, COUNT };
static UINT8 cfg[COUNT][256];
static UINT32 bars[COUNT][6];
static int io_probes, io_assignments, io_enables, bad_command;
static int slot(UINT64 a) {
  unsigned bus = a >> 24, dev = (a >> 16) & 255;
  if (bus == 0xc0 && !dev) return PPB;
  if (bus == 0xc1 && dev < 3) return 1 + dev;
  return -1;
}
static EFI_STATUS EFIAPI read_config(ROOT_IO *io, WIDTH w, UINT64 a, UINTN count, VOID *p) {
  int id = slot(a);
  if (id < 0) return EFI_NOT_FOUND;
  memcpy(p, cfg[id] + (a & 255), count << w);
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI write_config(ROOT_IO *io, WIDTH w, UINT64 a, UINTN count, VOID *p) {
  int id = slot(a);
  UINTN off = a & 255;
  UINT32 value = 0;
  assert(id >= 0 && count == 1 && w <= EfiPciWidthUint32);
  memcpy(&value, p, 1u << w);
  if (off == PCI_COMMAND_OFFSET) {
    if (value & EFI_PCI_COMMAND_IO_SPACE) io_enables++;
    if (bad_command && id == NIC) return EFI_DEVICE_ERROR;
  }
  if (w == EfiPciWidthUint32 && off >= 0x10 && off < (id == PPB ? 0x18 : 0x28)) {
    UINT32 mask = bars[id][(off - 0x10) / 4];
    if (off == 0x10 && (id == NIC || id == LEGACY)) {
      if (value == MAX_UINT32) io_probes++;
      else if (value != 1) io_assignments++;
    }
    value = (value & mask) | (mask & 1);
  }
  memcpy(cfg[id] + off, &value, 1u << w);
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI attributes(ROOT_IO *io, UINT64 *supported, UINT64 *attrs) {
  *supported = *attrs = EFI_PCI_ATTRIBUTE_VGA_MEMORY;
  return EFI_SUCCESS;
}
static DESC resources[6];
static UINTN mem_size;
static EFI_STATUS EFIAPI configuration(ROOT_IO *io, VOID **out) {
  *out = resources;
  return EFI_SUCCESS;
}
static UINT32 reg;
static EFI_STATUS EFIAPI read_mem(ROOT_IO *io, WIDTH w, UINT64 a, UINTN count, VOID *p) {
  assert(a == 0x60000010 && count == 1 && w == EfiPciWidthUint32);
  memcpy(p, &reg, sizeof(reg));
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI write_mem(ROOT_IO *io, WIDTH w, UINT64 a, UINTN count, VOID *p) {
  assert(a == 0x60000010 && count == 1 && w == EfiPciWidthUint32);
  memcpy(&reg, p, sizeof(reg));
  return EFI_SUCCESS;
}
static ROOT_IO io = {
  .Pci = {read_config, write_config}, .GetAttributes = attributes,
  .Configuration = configuration, .Mem = {read_mem, write_mem}
};

// Exercise the selected EDK2 host driver's address scan with the retained
// platform table. Only GCD allocation itself is simulated here.
#include <PiDxe.h>
static BOOLEAN reserved;
static EFI_STATUS EFIAPI reserve(EFI_GCD_ALLOCATE_TYPE type, EFI_GCD_MEMORY_TYPE memory,
                                UINTN alignment, UINT64 length, EFI_PHYSICAL_ADDRESS *base,
                                EFI_HANDLE image, EFI_HANDLE device) {
  assert(type == EfiGcdAllocateAddress && memory == EfiGcdMemoryTypeMemoryMappedIo);
  assert((*base & ((1ULL << alignment) - 1)) == 0 && length == (1ULL << alignment));
  if (reserved) return EFI_NOT_FOUND;
  reserved = TRUE;
  return EFI_SUCCESS;
}
static EFI_DXE_SERVICES services_dxe = {.AllocateMemorySpace = reserve};
static EFI_DXE_SERVICES *gDS = &services_dxe;
EFI_HANDLE gImageHandle;
#include "AllocateResource.inc"

static void platform_windows(void) {
  assert(fread(mPcieResourceAppeture, sizeof(mPcieResourceAppeture), 1, stdin) == 1);
  assert(fgetc(stdin) == EOF);
  fixes = 1;
  for (UINTN i = 0; i < PCIE_MAX_ROOTBRIDGE; i++) {
    PCI_ROOT_BRIDGE_RESOURCE_APPETURE *p = &mPcieResourceAppeture[i];
    assert(OrionRootHasNoIo(0, p->BusBase) && !OrionRootHasNoIo(1, p->BusBase));
    UINT64 end = p->Mem + p->MemSize - 1;
    UINTN align = i == 0 ? 29 : i < 3 ? 28 : 27;
    reserved = FALSE;
    assert(AllocateResource(TRUE, p->MemSize, align, p->Mem + SIZE_2MB, end) == MAX_UINT64);
    assert(!reserved);
    assert(AllocateResource(TRUE, p->MemSize, align, p->Mem, end) == p->Mem);
    assert(reserved);
    assert(AllocateResource(TRUE, p->MemSize, align, p->PMem, end) == MAX_UINT64);
  }
}

static UINTN submissions, mem_requests, io_requests;
enum fail_mode { NONE, NO_IO, NO_MEM, SUBMIT };
static enum fail_mode fail;
static EFI_STATUS EFIAPI next_root(HOST *h, EFI_HANDLE *handle) {
  if (*handle) return EFI_NOT_FOUND;
  *handle = &io;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI submit(HOST *h, EFI_HANDLE handle, VOID *configuration) {
  DESC *d = configuration;
  assert(handle == &io && ++submissions <= 4);
  mem_requests = io_requests = 0;
  UINTN i = 0;
  for (; d->Desc == ACPI_ADDRESS_SPACE_DESCRIPTOR; ++d, ++i) {
    assert(i < 5);
    resources[i] = *d;
    if (d->ResType == ACPI_ADDRESS_SPACE_TYPE_IO) {
      io_requests++;
      assert(d->AddrLen == SIZE_4KB && d->AddrRangeMax == SIZE_4KB - 1);
      resources[i].AddrRangeMin = 0x8000;
      if (fail == NO_IO) resources[i].AddrTranslationOffset = MAX_UINT64 - 1; // PciHostResource.h PCI_RESOURCE_LESS
    } else {
      mem_requests++;
      assert(d->ResType == ACPI_ADDRESS_SPACE_TYPE_MEM && d->AddrSpaceGranularity == 32);
      assert(d->AddrLen == mem_size && d->AddrRangeMax == mem_size - 1);
      resources[i].AddrRangeMin = 0x60000000;
      if (fail == NO_MEM) resources[i].AddrTranslationOffset = MAX_UINT64 - 1; // PciHostResource.h PCI_RESOURCE_LESS
    }
  }
  assert(d->Desc == ACPI_END_TAG_DESCRIPTOR);
  resources[i].Desc = ACPI_END_TAG_DESCRIPTOR;
  return fail == SUBMIT ? EFI_DEVICE_ERROR : EFI_SUCCESS;
}
static EFI_STATUS EFIAPI phase(HOST *h, EFI_PCI_HOST_BRIDGE_RESOURCE_ALLOCATION_PHASE p) {
  if (p == EfiPciHostBridgeAllocateResources &&
      ((fail == NO_IO && io_requests) || (fail == NO_MEM && mem_requests)))
    return EFI_OUT_OF_RESOURCES;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI proposed(HOST *h, EFI_HANDLE handle, VOID **out) {
  *out = AllocateZeroPool(sizeof(resources));
  memcpy(*out, resources, sizeof(resources));
  return EFI_SUCCESS;
}
static HOST host = {
  .NotifyPhase = phase, .GetNextRootBridge = next_root,
  .SubmitResources = submit, .GetProposedResources = proposed
};

static PCI_IO_DEVICE root;
static PCI_IO_DEVICE *child(PCI_IO_DEVICE *bridge, UINT8 dev) {
  for (LIST_ENTRY *p = bridge->ChildList.ForwardLink; p != &bridge->ChildList; p = p->ForwardLink) {
    PCI_IO_DEVICE *d = PCI_IO_DEVICE_FROM_LINK(p);
    if (d->DeviceNumber == dev) return d;
  }
  abort();
}
static void collect(void) {
  memset(&root, 0, sizeof(root));
  root.Signature = PCI_IO_DEVICE_SIGNATURE;
  root.PciRootBridgeIo = root.Handle = &io;
  root.Decodes = EFI_BRIDGE_MEM32_DECODE_SUPPORTED | EFI_BRIDGE_IO16_DECODE_SUPPORTED;
  InitializePciIoInstance(&root);
  InitializeListHead(&root.ChildList);
  InitializePciDevicePool();
  InsertRootBridge(&root);
  assert(PciPciDeviceInfoCollector(&root, 0xc0) == EFI_SUCCESS);
}

// Reproduce the packaged RTL8126 UNDI's Supported & 0x8700, then its
// opportunistic COMMAND |= 5 and bus-master readback (RVA 266c..2744).
static void exercise_nic(EFI_PCI_IO_PROTOCOL *pci) {
  UINT64 saved, supported, current;
  UINT16 command;
  assert(pci->Attributes(pci, EfiPciIoAttributeOperationGet, 0, &saved) == EFI_SUCCESS);
  assert(pci->Attributes(pci, EfiPciIoAttributeOperationSupported, 0, &supported) == EFI_SUCCESS);
  bad_command = 1;
  assert(pci->Attributes(pci, EfiPciIoAttributeOperationEnable, supported & 0x8700, NULL) == EFI_DEVICE_ERROR);
  assert(pci->Attributes(pci, EfiPciIoAttributeOperationGet, 0, &current) == EFI_SUCCESS && saved == current);
  bad_command = 0;
  assert(pci->Attributes(pci, EfiPciIoAttributeOperationEnable, supported & 0x8700, NULL) == EFI_SUCCESS);
  assert(pci->Pci.Read(pci, EfiPciIoWidthUint16, 4, 1, &command) == EFI_SUCCESS && (command & 7) == 6);
  command |= 5;
  assert(pci->Pci.Write(pci, EfiPciIoWidthUint16, 4, 1, &command) == EFI_UNSUPPORTED);
  assert(pci->Pci.Read(pci, EfiPciIoWidthUint16, 4, 1, &command) == EFI_SUCCESS && (command & 7) == 6);
  assert(pci->Pci.Write(pci, EfiPciIoWidthUint16, 4, 1, &command) == EFI_SUCCESS);
  UINT8 overlap[8] = {0, 0, 0, 0, 1};
  assert(pci->Pci.Write(pci, EfiPciIoWidthUint8, 0, 5, overlap) == EFI_UNSUPPORTED);
  assert(pci->Pci.Write(pci, EfiPciIoWidthUint32, 2, 1, overlap + 2) == EFI_UNSUPPORTED);
  assert(pci->Pci.Write(pci, EfiPciIoWidthUint64, 0, 1, overlap) == EFI_UNSUPPORTED);
  assert(pci->Pci.Write(pci, EfiPciIoWidthFifoUint16, 4, 3, overlap) == EFI_UNSUPPORTED);
  assert(pci->Pci.Write(pci, EfiPciIoWidthFillUint8, 0, 5, overlap + 4) == EFI_UNSUPPORTED);
  assert(pci->Pci.Write(pci, EfiPciIoWidthUint16, 4, 1, NULL) == EFI_INVALID_PARAMETER);
  assert(pci->Pci.Write(pci, EfiPciIoWidthFifoUint32, 4, (MAX_UINTN >> 2) + 2, overlap) == EFI_UNSUPPORTED);
  DESC *bar;
  assert(pci->GetBarAttributes(pci, 2, NULL, (VOID **)&bar) == EFI_SUCCESS);
  assert(bar->AddrRangeMin == 0x60000000 && bar->AddrLen == 0x10000);
  FreePool(bar);
  UINT32 value = 0x1729;
  assert(pci->Mem.Write(pci, EfiPciIoWidthUint32, 2, 0x10, 1, &value) == EFI_SUCCESS);
  value = 0;
  assert(pci->Mem.Read(pci, EfiPciIoWidthUint32, 2, 0x10, 1, &value) == EFI_SUCCESS && value == 0x1729);
  assert(pci->Attributes(pci, EfiPciIoAttributeOperationDisable, EFI_PCI_DEVICE_ENABLE, NULL) == EFI_SUCCESS);
  assert(pci->Attributes(pci, EfiPciIoAttributeOperationSet, saved, NULL) == EFI_SUCCESS);
  assert(pci->Attributes(pci, EfiPciIoAttributeOperationGet, 0, &current) == EFI_SUCCESS && saved == current);
}

static void setup(int corrections, int routed, enum fail_mode failure) {
  mem_size = SIZE_1MB;
  memset(cfg, 0, sizeof(cfg));
  cfg[PPB][0xe] = HEADER_TYPE_PCI_TO_PCI_BRIDGE;
  cfg[PPB][0x19] = 0xc1;
  cfg[NIC][0x10] = cfg[LEGACY][0x10] = 1;
  bars[NIC][0] = 0xffffff01;          // 32-bit I/O BAR0
  bars[NIC][2] = 0xffff0000;          // 64 KiB MMIO BAR2
  bars[LEGACY][0] = 0x0000ff01;       // 16-bit I/O only
  bars[NVME][0] = 0xffffc000;         // 16 KiB MMIO only
  fail = failure;
  fixes = corrections;
  mPcieResourceAppeture[0].BusBase = 0xc0;
  mPcieResourceAppeture[0].IoBase = routed ? 0x8000 : 0;
  mPcieResourceAppeture[0].IoSize = routed ? SIZE_4KB : 0;
  io_probes = io_assignments = io_enables = submissions = mem_requests = io_requests = 0;
}

static void run(int corrections, int routed, enum fail_mode failure) {
  setup(corrections, routed, failure);
  gFullEnumeration = TRUE;
  collect();
  PCI_IO_DEVICE *bridge = child(&root, 0), *nic = child(bridge, 0);
  PCI_IO_DEVICE *legacy = child(bridge, 1), *nvme = child(bridge, 2);
  int absent = corrections && !routed;
  assert(root.NoIoAperture == absent && bridge->NoIoAperture == absent && nic->NoIoAperture == absent);
  assert(io_probes == 2 && !io_assignments);
  assert(nic->PciBar[0].BarType == PciBarTypeIo32 && nic->PciBar[0].Length == 256);
  assert(legacy->PciBar[0].BarType == PciBarTypeIo16 && legacy->PciBar[0].Length == 256);
  PCI_BAR saved = nic->PciBar[0];

  // Firmware padding cannot synthesize an I/O route either.
  DESC *padding = AllocateZeroPool(2 * sizeof(DESC));
  padding[0].Desc = ACPI_ADDRESS_SPACE_DESCRIPTOR;
  padding[0].ResType = ACPI_ADDRESS_SPACE_TYPE_IO;
  padding[0].AddrLen = 256;
  padding[1].Desc = ACPI_END_TAG_DESCRIPTOR;
  bridge->ResourcePaddingDescriptors = padding;

  EFI_STATUS status = PciHostBridgeResourceAllocator(&host);
  if (failure == SUBMIT || SKIP_UNSATISFIED || failure == NONE) {
    assert(mem_requests == 1 && io_requests == !absent && submissions == 1);
  }
  if (failure != NONE) {
    assert(status == (failure == SUBMIT ? EFI_DEVICE_ERROR : EFI_SUCCESS));
    assert(!nic->Allocated && !io_assignments);
    if (failure == SUBMIT || SKIP_UNSATISFIED) {
      assert(!nvme->Allocated);
    } else {
      // Radxa 1.2 retries after dropping affected endpoints. 1.3 skips the root.
      assert(submissions > 1 && nvme->Allocated == (failure == NO_IO));
      assert(child(bridge, failure == NO_IO ? 2 : 1) == (failure == NO_IO ? nvme : legacy));
      FreePciDevice(nic);
      FreePciDevice(failure == NO_IO ? legacy : nvme);
    }
    DestroyPciDeviceTree(&root);
    check_pool();
    return;
  }
  assert(status == EFI_SUCCESS && bridge->Allocated && nic->Allocated && nvme->Allocated);
  assert(nic->PciBar[2].BaseAddress == 0x60000000 && nvme->PciBar[0].BaseAddress == 0x60010000);
  assert(cfg[NIC][0x1b] == 0x60 && cfg[NVME][0x12] == 1);
  assert(cfg[PPB][0x21] == 0x60 && cfg[PPB][0x23] == 0x60);
  assert(PciHostBridgeDeviceAttribute(&host) == EFI_SUCCESS);
  assert(StartPciDevices(&io) == EFI_SUCCESS);
  assert(nic->Registered && nvme->Registered && legacy->Registered == !absent);
  EFI_PCI_IO_PROTOCOL *pci = &nic->PciIo;
  UINT64 supported;
  assert(pci->Attributes(pci, EfiPciIoAttributeOperationSupported, 0, &supported) == EFI_SUCCESS);
  assert((supported & EFI_PCI_IO_ATTRIBUTE_MEMORY) && !!(supported & EFI_PCI_IO_ATTRIBUTE_IO) == !absent);
  if (absent) exercise_nic(pci);
  assert(pci->Attributes(pci, EfiPciIoAttributeOperationEnable, EFI_PCI_DEVICE_ENABLE, NULL) == EFI_SUCCESS);
  assert(cfg[NIC][PCI_COMMAND_OFFSET] & EFI_PCI_COMMAND_MEMORY_SPACE);
  if (absent) {
    assert(!memcmp(&saved, &nic->PciBar[0], sizeof(saved)));
    assert(!io_assignments && !io_enables && cfg[PPB][0x1c] > cfg[PPB][0x1d]);
    assert(pci->Attributes(pci, EfiPciIoAttributeOperationEnable, EFI_PCI_IO_ATTRIBUTE_IO, NULL) == EFI_UNSUPPORTED);
    assert(pci->GetBarAttributes(pci, 0, &supported, NULL) == EFI_UNSUPPORTED);
    UINT32 value = 0;
    assert(pci->Io.Read(pci, EfiPciIoWidthUint32, 0, 0, 1, &value) == EFI_UNSUPPORTED);
    assert(pci->Io.Write(pci, EfiPciIoWidthUint32, EFI_PCI_IO_PASS_THROUGH_BAR, 0, 1, &value) == EFI_UNSUPPORTED);
    // Reconnection cannot turn a device with only I/O into a usable one.
    DestroyPciDeviceTree(&root);
    gFullEnumeration = FALSE;
    collect();
    bridge = child(&root, 0);
    assert(!child(bridge, 1)->Allocated && child(bridge, 0)->Allocated);
    cfg[NIC][PCI_COMMAND_OFFSET] |= EFI_PCI_COMMAND_IO_SPACE;
    bad_command = 1;
    assert(DetermineDeviceAttribute(&root) == EFI_DEVICE_ERROR);
    bad_command = 0;
    assert(DetermineDeviceAttribute(&root) == EFI_SUCCESS);
    assert(!(cfg[NIC][PCI_COMMAND_OFFSET] & EFI_PCI_COMMAND_IO_SPACE) && !io_enables);
    assert((cfg[NIC][PCI_COMMAND_OFFSET] & 7) == 6);
    // A previously skipped root may have unassigned MMIO BARs too.
    DestroyPciDeviceTree(&root);
    cfg[NIC][0x1b] = 0;
    collect();
    bridge = child(&root, 0);
    assert(!child(bridge, 0)->Allocated && !child(bridge, 1)->Allocated && child(bridge, 2)->Allocated);
  } else {
    assert(io_assignments == 2 && io_enables && cfg[PPB][0x1c] == 0x80);
  }
  DestroyPciDeviceTree(&root);
  check_pool();
}
// A single naturally aligned BAR can consume the complete advertised
// 512 MiB x8 aperture. The other endpoint has no BARs and remains visible.
static void full_window(void) {
  setup(1, 0, NONE);
  mem_size = SIZE_512MB;
  bars[NIC][2] = 0xe0000000;
  bars[NVME][0] = 0;
  gFullEnumeration = TRUE;
  collect();
  PCI_IO_DEVICE *bridge = child(&root, 0), *nic = child(bridge, 0);
  assert(PciHostBridgeResourceAllocator(&host) == EFI_SUCCESS);
  assert(mem_requests == 1 && !io_requests && submissions == 1);
  assert(bridge->Allocated && nic->Allocated);
  assert(nic->PciBar[2].BaseAddress == 0x60000000 && nic->PciBar[2].Length == mem_size);
  assert(cfg[NIC][0x1b] == 0x60 && cfg[PPB][0x21] == 0x60 && cfg[PPB][0x23] == 0x7f);
  assert(PciHostBridgeDeviceAttribute(&host) == EFI_SUCCESS);
  assert(StartPciDevices(&io) == EFI_SUCCESS);
  assert(nic->Registered && !child(bridge, 1)->Registered && child(bridge, 2)->Registered);
  assert(!io_enables && !io_assignments);
  DestroyPciDeviceTree(&root);
  check_pool();
}
// Direct CPU port calls (including emulated option ROMs) bypass PciIo.
static UINT64 translation, accessed;
#define _PCD_GET_MODE_64_PcdPciIoTranslation translation
#include "ArmPciCpuIo2Dxe.c"
EFI_GUID gEfiCpuIo2ProtocolGuid;
#define STUB_MMIO(n) \
  UINT##n EFIAPI MmioRead##n(UINTN p) { accessed = p; return 0; } \
  UINT##n EFIAPI MmioWrite##n(UINTN p, UINT##n value) { accessed = p; return value; }
STUB_MMIO(8)
STUB_MMIO(16)
STUB_MMIO(32)
STUB_MMIO(64)

static void cpu_ports(void) {
  EFI_CPU_IO2_PROTOCOL *cpu = &mCpuIo2;
  UINT32 v = 0;
  fixes = 1;
  accessed = MAX_UINT64;
  assert(cpu->Io.Read(cpu, EfiCpuIoWidthUint32, 0, 1, &v) == EFI_UNSUPPORTED);
  assert(cpu->Io.Write(cpu, EfiCpuIoWidthUint8, 0xffff, 1, &v) == EFI_UNSUPPORTED);
  assert(cpu->Io.Write(cpu, EfiCpuIoWidthFifoUint32, 0x1000, 1, &v) == EFI_UNSUPPORTED);
  assert(accessed == MAX_UINT64);
  assert(cpu->Mem.Read(cpu, EfiCpuIoWidthUint32, 0x60000000, 1, &v) == EFI_SUCCESS);
  assert(accessed == 0x60000000);
  fixes = 0;
  assert(cpu->Io.Write(cpu, EfiCpuIoWidthUint8, 0xffff, 1, &v) == EFI_SUCCESS);
  assert(accessed == 0xffff);
  fixes = 1;
  translation = 0x100000;
  assert(cpu->Io.Read(cpu, EfiCpuIoWidthUint32, 0x1000, 1, &v) == EFI_SUCCESS);
  assert(accessed == translation + 0x1000);
  assert(cpu->Io.Read(cpu, EfiCpuIoWidthUint32, 0x10000, 1, &v) == EFI_UNSUPPORTED);
}

int main(void) {
  platform_windows();
  cpu_ports();
  hotplug = !SKIP_UNSATISFIED;
  run(1, 0, NONE);
  run(1, 1, NONE);
  run(0, 0, NONE);
  run(0, 0, NO_IO);    // prior failure if requests meet a missing aperture
  run(1, 1, NO_IO);    // real I/O exhaustion must retain failure semantics
  run(1, 0, NO_MEM);   // same for MMIO
  run(1, 0, SUBMIT);
  full_window();
  return 0;
}
