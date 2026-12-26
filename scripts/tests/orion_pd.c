// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host tests. No MMIO or physical bus access.
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#undef NULL
#include "PdDxe.h"

EFI_GUID gCixI2cDevicePathGuid, gCixPdProtocolGuid, gCixTypecPhyProtocolGuid;
EFI_GUID gEfiI2cMasterProtocolGuid;

#if O6N
static UINT8 buses[] = {5, 255, 255, 255}, addresses[] = {0x51, 255, 255, 255};
static UINT8 pins[] = {9, 255, 255, 255}, modes[] = {3, 4, 1, 4};
#else
static UINT8 buses[] = {1, 255, 1, 255}, addresses[] = {0x30, 255, 0x31, 255};
static UINT8 pins[] = {9, 255, 9, 255}, modes[] = {1, 4, 1, 4};
#endif
static UINT8 orientations[] = {1, 1, 1, 1};
#undef PcdGetPtr
#undef PcdGet8
#define PcdGet8(Token) 4
#define PcdGetPtr(Token) test_##Token
#define test_PcdPdDevI2cBuses buses
#define test_PcdPdDevI2cSlaveAddresses addresses
#define test_PcdPdDevAlertPins pins
#define test_PcdTypecPortDefaultModes modes
#define test_PcdTypecPortDefaultOrientations orientations
#if O6N
#include "Cs32g051PdLib.c"
#else
#include "Rts5453hPdLib.c"
#endif
#include "PdDxe.c"

static UINTN pools, transfers, reads, writes, switched, started, stopped, attempts;
static EFI_STATUS transfer_status;
static UINT8 flags, dp;
static int bad_gpio, fail_create, fail_arm, fail_install, fail_pool;
static CIX_FD_PROTOCOL *installed;
static EFI_I2C_MASTER_PROTOCOL master;
static I2C_DEVICE_PATH path;
static TYPEC_PHY_PROTOCOL phy;
static EFI_BOOT_SERVICES services;
EFI_BOOT_SERVICES *gBS = &services;

VOID *EFIAPI AllocatePool(UINTN n) {
  if (fail_pool && !--fail_pool) return NULL;
  ++pools;
  return calloc(1, n);
}
VOID *EFIAPI AllocateZeroPool(UINTN n) { return AllocatePool(n); }
VOID EFIAPI FreePool(VOID *p) { assert(p && pools); --pools; free(p); }
VOID *EFIAPI CopyMem(VOID *d, CONST VOID *s, UINTN n) { return memcpy(d, s, n); }
BOOLEAN EFIAPI CompareGuid(CONST GUID *a, CONST GUID *b) { return !memcmp(a, b, sizeof(*a)); }
VOID EFIAPI DebugPrint(UINTN level, CONST CHAR8 *fmt, ...) {}
BOOLEAN EFIAPI PostCodeEnabled(VOID) { return FALSE; }
UINT32 EFIAPI PostCode(POST_CODE_KEY x) { return x; }
UINTN EFIAPI MicroSecondDelay(UINTN n) { return n; }
EFI_DEVICE_PATH_PROTOCOL *EFIAPI DevicePathFromHandle(EFI_HANDLE h) {
  assert(h == &master);
  return &path.Vendor.Header;
}

static EFI_STATUS EFIAPI locate(EFI_LOCATE_SEARCH_TYPE type, EFI_GUID *guid, VOID *key,
                                UINTN *n, EFI_HANDLE **list) {
  assert(type == ByProtocol && (guid == &gEfiI2cMasterProtocolGuid || guid == &gCixTypecPhyProtocolGuid));
  *list = AllocatePool(sizeof(EFI_HANDLE));
  if (!*list) return EFI_OUT_OF_RESOURCES;
  *n = 1;
  **list = guid == &gEfiI2cMasterProtocolGuid ? (VOID *)&master : (VOID *)&phy;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI handle(EFI_HANDLE h, EFI_GUID *guid, VOID **out) {
  *out = h;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI install(EFI_HANDLE *h, EFI_GUID *g, EFI_INTERFACE_TYPE t, VOID *p) {
  assert(g == &gCixPdProtocolGuid);
  if (fail_install) return EFI_DEVICE_ERROR;
  installed = p;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI request(CONST EFI_I2C_MASTER_PROTOCOL *bus, UINTN addr,
                                 EFI_I2C_REQUEST_PACKET *p, EFI_EVENT e, EFI_STATUS *s) {
  EFI_I2C_OPERATION *op = p->Operation;
  assert(bus == &master && !e && !s && (addr == addresses[0] || (!O6N && addr == 0x31)));
  ++transfers;
  assert(!op[0].Flags);
  if (p->OperationCount == 2) {
    assert(op[0].LengthInBytes == 1 && op[0].Buffer[0] == 0x5f);
    assert(op[1].Flags == I2C_FLAG_READ && op[1].LengthInBytes == 6);
    ++reads;
    if (!EFI_ERROR(transfer_status)) {
      UINT8 data[6] = {5, flags, dp, 0, 0, 0};
      CopyMem(op[1].Buffer, data, 6);
    }
  } else {
    assert(p->OperationCount == 1 && op[0].LengthInBytes == 4);
    assert(op[0].Buffer[0] == 0x50 && op[0].Buffer[1] == 2);
    ++writes;
  }
  return transfer_status;
}
EFI_STATUS EFIAPI GpioGet(UINT32 pin, IO_INOUT_VALUE_SEL *value) {
  assert(pin == 9);
  *value = INOUT_LOW;
  return bad_gpio ? EFI_DEVICE_ERROR : EFI_SUCCESS;
}
EFI_STATUS EFIAPI RedriverSetConf(UINT8 port, TYPEC_MODE mode, TYPEC_ORIENTATION orientation) {
  return EFI_UNSUPPORTED;
}
static UINT8 EFIAPI index_of(CONST TYPEC_PHY_PROTOCOL *p) { return 0; }
static TYPEC_ORIENTATION direction;
static TYPEC_MODE mux;
static EFI_STATUS EFIAPI flip(CONST TYPEC_PHY_PROTOCOL *p, TYPEC_ORIENTATION value) {
  ++switched;
  direction = value;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI select_mode(CONST TYPEC_PHY_PROTOCOL *p, TYPEC_MODE value) {
  mux = value;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI start(CONST TYPEC_PHY_PROTOCOL *p) { ++started; return EFI_SUCCESS; }
static EFI_STATUS EFIAPI stop(CONST TYPEC_PHY_PROTOCOL *p) { ++stopped; return EFI_SUCCESS; }

typedef struct {
  EFI_EVENT_NOTIFY notify;
  VOID *context;
  BOOLEAN armed;
} EVENT;
static EVENT alert, second, delayed;
static EFI_STATUS EFIAPI create(UINT32 type, EFI_TPL tpl, EFI_EVENT_NOTIFY fn, VOID *p, EFI_EVENT *out) {
  EVENT *e = fn == PdAlertTimerCallback ? &alert : &delayed;
  assert(type == (EVT_NOTIFY_SIGNAL | EVT_TIMER) && tpl == TPL_CALLBACK);
  if (e == &alert && alert.notify) e = &second;
  assert(!e->notify);
  if (fail_create == 1 || (fail_create == 2 && e == &second)) return EFI_OUT_OF_RESOURCES;
  e->notify = fn;
  e->context = p;
  *out = e;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI arm(EFI_EVENT event, EFI_TIMER_DELAY kind, UINT64 delay) {
  EVENT *e = event;
  ++attempts;
  assert((e == &alert || e == &second || e == &delayed) && e->notify && kind == TimerRelative);
  assert(delay == (e == &delayed ? 1000000 : 100000));
  if (fail_arm == 1 || (fail_arm == 2 && e == &second)) return EFI_DEVICE_ERROR;
  e->armed = TRUE;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI close_event(EFI_EVENT event) {
  EVENT *e = event;
  assert(e->notify);
  memset(e, 0, sizeof(*e));
  return EFI_SUCCESS;
}
static void fire(EVENT *e) {
  assert(e->armed);
  e->armed = FALSE;
  e->notify(e, e->context);
}
static void check_state(TYPEC_MODE expected, TYPEC_ORIENTATION orient) {
  TYPEC_PORT_STATE st;
  UINTN old = transfers;
  assert(installed && installed->GetPortState(0, &st) == EFI_SUCCESS);
  assert(st.Mode == expected && st.Orientation == orient && transfers == old);
  assert(direction == orient && mux == expected);
}

int main(void) {
  services.LocateHandleBuffer = locate;
  services.HandleProtocol = handle;
  services.InstallProtocolInterface = install;
  services.CreateEvent = create;
  services.SetTimer = arm;
  services.CloseEvent = close_event;
  path.Vendor.Header.Type = HARDWARE_DEVICE_PATH;
  path.Vendor.Header.SubType = HW_VENDOR_DP;
  path.Bus = buses[0];
  master.StartRequest = request;
  phy.GetPhyControlIndex = index_of;
  phy.TypecSwitchSet = flip;
  phy.TypecMuxSet = select_mode;
  phy.U3phyInit = start;
  phy.U3phyExit = stop;
  transfer_status = EFI_NO_RESPONSE;
#ifdef ORION_FIRMWARE_FIXES
  fail_pool = 1;
  assert(PdDxeEntryPoint(NULL, NULL) == EFI_OUT_OF_RESOURCES && !installed && !pools);
  fail_install = 1;
  assert(PdDxeEntryPoint(NULL, NULL) == EFI_DEVICE_ERROR && !installed && !pools);
  fail_install = 0;
  for (int fault = 0; fault < 2; ++fault) {
    fail_create = fault == 0;
    fail_arm = fault == 1;
    attempts = 0;
    assert(PdDxeEntryPoint(NULL, NULL) == EFI_SUCCESS && installed);
    assert(!alert.notify && pools == 1 && attempts == (UINTN)fail_arm);
    check_state(modes[0], TYPEC_ORIENTATION_NORMAL);
    installed = NULL;
    FreePool(mPdDevList);
    mPdDevList = NULL;
  }
  fail_create = fail_arm = 0;
#if !O6N
  // Both real ports share an alert. Split the lines to exercise a partial
  // start and prove the first callback retains a live context and protocol.
  pins[2] = 10;
  for (int fault = 0; fault < 2; ++fault) {
    fail_create = fault == 0 ? 2 : 0;
    fail_arm = fault == 1 ? 2 : 0;
    assert(PdDxeEntryPoint(NULL, NULL) == EFI_SUCCESS && installed);
    assert(alert.armed && !second.notify && pools == 2);
    check_state(modes[0], TYPEC_ORIENTATION_NORMAL);
    UINTN before = reads;
    fire(&alert);
    assert(reads == before + 2 && alert.armed && !second.notify && pools == 2);
    fail_arm = 1;
    fire(&alert);
    assert(!alert.notify && !second.notify && pools == 1);
    check_state(modes[0], TYPEC_ORIENTATION_NORMAL);
    installed = NULL;
    FreePool(mPdDevList);
    mPdDevList = NULL;
  }
  pins[2] = 9;
  fail_create = fail_arm = 0;
#endif
  UINT8 cmd = 0x5f, data[6];
  fail_pool = 1;
  assert(I2C_Block_Read(&master, addresses[0], &cmd, 1, data, 6) == EFI_OUT_OF_RESOURCES);
  fail_pool = 1;
  assert(I2C_Block_Write(&master, addresses[0], &cmd, 1) == EFI_OUT_OF_RESOURCES);
#endif
  reads = writes = switched = 0;
  assert(PdDxeEntryPoint(NULL, NULL) == EFI_SUCCESS && installed && alert.armed && !second.notify);
  assert(switched == 1 && reads == (O6N ? 2 : 4) && writes == (O6N ? 1 : 2));
  check_state(modes[0], TYPEC_ORIENTATION_NORMAL);
  assert(installed->SetPhyReadyForAlertIRQ(0) == EFI_SUCCESS);
  UINTN initial = pools;
#ifdef ORION_FIRMWARE_FIXES
  fail_pool = 1;
  assert(RegisterAlertTimerCallback() == EFI_OUT_OF_RESOURCES && pools == initial);
  bad_gpio = 1;
  UINTN saved = transfers;
  fire(&alert);
  assert(saved == transfers && alert.armed);
  bad_gpio = 0;
#endif
  transfer_status = EFI_SUCCESS;
  flags = BIT5 | BIT1;
  fire(&alert);
  check_state(TYPEC_STATE_USB, TYPEC_ORIENTATION_REVERSE);
  fire(&delayed);
  assert(started == 1 && !stopped && pools == initial);
  transfer_status = EFI_TIMEOUT;
  fire(&alert);
  check_state(TYPEC_STATE_USB, TYPEC_ORIENTATION_REVERSE);
  assert(!delayed.armed && switched == 2);
  transfer_status = EFI_SUCCESS;
  flags = 0;
  dp = BIT0;
  fire(&alert);
  check_state(TYPEC_DP_STATE_E, TYPEC_ORIENTATION_NORMAL);
  fire(&delayed);
  assert(stopped == 1 && pools == initial);
#ifdef ORION_FIRMWARE_FIXES
  TYPEC_PORT_STATE state = {TYPEC_ORIENTATION_NORMAL, TYPEC_STATE_USB};
  fail_create = 1;
  assert(UpdateTypecPhy(0, TRUE, state) == EFI_OUT_OF_RESOURCES && !delayed.notify);
  fail_create = 0;
  fail_arm = 1;
  assert(UpdateTypecPhy(0, TRUE, state) == EFI_DEVICE_ERROR && !delayed.notify);
  fail_arm = 0;
  fail_pool = 2;
  assert(UpdateTypecPhy(0, TRUE, state) == EFI_OUT_OF_RESOURCES && pools == initial);
  bad_gpio = fail_arm = 1;
  fire(&alert);
  assert(!alert.notify && pools == 1);
#else
  FreePool(((ALERT_INTR_INFO *)alert.context)->ConnectIdxs);
  FreePool(alert.context);
#endif
  FreePool(mPdDevList);
  assert(!pools);
  return 0;
}
