/** @file
  Service shims for the reviewed DXE event and exit functions. The
  guest supplies SNP callbacks and key changes. The descriptor list is empty.
  SPDX-License-Identifier: BSD-2-Clause-Patent
**/
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

typedef uint64_t UINTN, EFI_STATUS;
typedef uint32_t UINT32;
typedef void *EFI_HANDLE;
typedef int EFI_BOOT_SERVICES;
typedef struct Entry { struct Entry *ForwardLink, *BackLink; } LIST_ENTRY;
typedef struct { LIST_ENTRY Link; unsigned Type; UINTN Start, End; } MEMORY_MAP;

#define IN
#define TRUE 1
#define FALSE 0
#define EFI_ERROR(x) ((x) != 0)
#define EFI_SUCCESS 0
#define EFI_INVALID_PARAMETER ((UINTN)0x8000000000000002ULL)
#define RUNTIME_PAGE_ALLOCATION_GRANULARITY 65536
#define IS_ALIGNED(n,a) (((n) & ((a)-1)) == 0)
#define CR(p,t,l,s) ((t *)((char *)(p) - offsetof(t,l)))
#define ASSERT assert
#define DEBUG(x)
#define REPORT_STATUS_CODE(a,b)
#define ZeroMem(p,n) memset(p,0,n)
#define CalculateEfiHdrCrc(p)
#define SaveAndSetDebugTimerInterrupt(x)
#define MemoryProtectionExitBootServicesCallback()

enum { EfiACPIReclaimMemory, EfiACPIMemoryNVS, EfiMaxMemoryType };
static LIST_ENTRY gMemoryMap = {&gMemoryMap};
static struct { int Runtime; } mMemoryTypeStatistics[EfiMaxMemoryType];
static int mExitBootServicesCalled, gMemoryMapTerminated, Locked;
static int gEfiEventBeforeExitBootServicesGuid = 1;
static int gEventExitBootServicesFailedGuid = 3, gEfiEventExitBootServicesGuid = 4;
static EFI_BOOT_SERVICES Services, *gBS;
static struct { void *BootServices, *ConIn, *ConsoleInHandle, *ConOut,
                      *ConsoleOutHandle, *StdErr, *StandardErrorHandle; } System, *gDxeCoreST = &System;
static struct { LIST_ENTRY EventHead; int AtRuntime; } Runtime, *gRuntime = &Runtime;
static UINTN mMemoryMapKey;
static UINTN (*Notify)(int);

static void CoreAcquireMemoryLock(void) { assert(!Locked); Locked = 1; }
static void CoreReleaseMemoryLock(void) { assert(Locked); Locked = 0; }

// Use the selected DXE's registration, queue, priority dispatch and group
// matching. Pool allocation, interrupts and the lock primitives are host shims.
#define OUT
#define CONST const
#define OPTIONAL
#define VOID void
#define EVT_NOTIFY_WAIT 0x100
#define EVT_NOTIFY_SIGNAL 0x200
#define EVT_TIMER 0x80000000
#define EVT_RUNTIME 0x40000000
#define EVT_SIGNAL_EXIT_BOOT_SERVICES 0x201
#define EVT_SIGNAL_VIRTUAL_ADDRESS_CHANGE 0x60000202
#define EVT_EXFLAG_EVENT_GROUP 1
#define EVENT_SIGNATURE 0x45564e54
#define TPL_APPLICATION 4
#define TPL_HIGH_LEVEL 31
#define VALID_TPL(n) ((n) <= TPL_HIGH_LEVEL)
#define EFI_OUT_OF_RESOURCES 9
#define CompareGuid(a,b) (*(a) == *(b))
#define CopyGuid(a,b) (*(a) = *(b))
#define IsZeroGuid(a) (*(a) == 0)
#define HighBitSet64(n) (63 - __builtin_clzll(n))
#define CoreSetInterruptState(x) ((void)0)
#define ASSERT_LOCKED(lock) assert(EventLocked)
#define IsListEmpty(h) ((h)->ForwardLink == (h))
#define InsertHeadList(h,e) InsertTailList((h)->ForwardLink,e)
typedef int EFI_GUID;
typedef UINTN EFI_TPL;
typedef intptr_t INTN;
typedef void *EFI_EVENT;
typedef void (*EFI_EVENT_NOTIFY)(EFI_EVENT, void *);
typedef struct {
  UINT32 Type, Signature, ExFlag, SignalCount;
  EFI_GUID EventGroup;
  EFI_TPL NotifyTpl;
  EFI_EVENT_NOTIFY NotifyFunction;
  void *NotifyContext;
  LIST_ENTRY NotifyLink, SignalLink;
  struct {
    UINT32 Type;
    EFI_TPL NotifyTpl;
    EFI_EVENT_NOTIFY NotifyFunction;
    void *NotifyContext;
    EFI_EVENT *Event;
    LIST_ENTRY Link;
  } RuntimeData;
} IEVENT;

static void InsertTailList(LIST_ENTRY *Head, LIST_ENTRY *Entry) {
  Entry->ForwardLink = Head;
  Entry->BackLink = Head->BackLink;
  Head->BackLink->ForwardLink = Entry;
  Head->BackLink = Entry;
}
static void RemoveEntryList(LIST_ENTRY *Entry) {
  Entry->BackLink->ForwardLink = Entry->ForwardLink;
  Entry->ForwardLink->BackLink = Entry->BackLink;
}

static LIST_ENTRY gEventSignalQueue, gEventQueue[TPL_HIGH_LEVEL+1];
static UINTN gEventPending, gEfiCurrentTpl = TPL_APPLICATION;
static int gIdleLoopEventGuid = 5, gEfiEventVirtualAddressChangeGuid = 6;
static struct { EFI_TPL OwnerTpl; } gEventQueueLock;
static int EventLocked;
static void CoreRestoreTpl(EFI_TPL NewTpl);
static void CoreAcquireEventLock(void) {
  assert(!EventLocked);
  EventLocked = 1;
  gEventQueueLock.OwnerTpl = gEfiCurrentTpl;
  gEfiCurrentTpl = TPL_HIGH_LEVEL;
}
static void CoreReleaseEventLock(void) {
  assert(EventLocked);
  EventLocked = 0;
  CoreRestoreTpl(gEventQueueLock.OwnerTpl);
}
static IEVENT Slots[3];
static UINTN Used;
static void *AllocateZeroPool(UINTN Size) {
  assert(Size == sizeof(IEVENT) && Used < 3);
  return &Slots[Used++];
}
#define AllocateRuntimeZeroPool(n) AllocateZeroPool(n)

static void TimerOff(void *Timer, int Period) {
  assert(!Period && !gMemoryMapTerminated);
  mMemoryMapKey = Notify(2);
}
static void InterruptOff(void *Cpu) { assert(gMemoryMapTerminated); }
static struct { void (*SetTimerPeriod)(void *, int); } Timer = {TimerOff}, *gTimer = &Timer;
static struct { void (*DisableInterrupt)(void *); } Cpu = {InterruptOff}, *gCpu = &Cpu;

#include "CoreFunctions.h"

static void Deliver(EFI_EVENT Event, void *Context) {
  int Phase = *(int *)Context;
  assert(!Locked && !EventLocked && gBS && gMemoryMapTerminated == (Phase == 4));
  assert(gEfiCurrentTpl == (Phase == 1 ? 8 : 16));
  mMemoryMapKey = Notify(Phase);
}

static void Register(void) {
  EFI_EVENT Event;
  assert(!gEventPending && gEfiCurrentTpl == TPL_APPLICATION);
  Used = 0;
  memset(Slots, 0, sizeof(Slots));
  gEventSignalQueue.ForwardLink = gEventSignalQueue.BackLink = &gEventSignalQueue;
  for (unsigned i = 0; i <= TPL_HIGH_LEVEL; i++)
    gEventQueue[i].ForwardLink = gEventQueue[i].BackLink = &gEventQueue[i];
  assert(!CoreCreateEventInternal(EVT_SIGNAL_EXIT_BOOT_SERVICES, 16, Deliver,
                                  &gEfiEventExitBootServicesGuid, NULL, &Event));
  assert(!CoreCreateEventInternal(EVT_NOTIFY_SIGNAL, 8, Deliver, &gEfiEventBeforeExitBootServicesGuid,
                                  &gEfiEventBeforeExitBootServicesGuid, &Event));
  assert(!CoreCreateEventInternal(EVT_NOTIFY_SIGNAL, 16, Deliver, &gEventExitBootServicesFailedGuid,
                                  &gEventExitBootServicesFailedGuid, &Event));
}

EFI_STATUS Attempt(UINTN Key, UINTN (*Callback)(int), int First) {
  if (First) {
    mExitBootServicesCalled = gMemoryMapTerminated = Runtime.AtRuntime = 0;
    gBS = &Services;
    System.BootServices = gBS;
    Register();
  }
  assert(gBS && !Runtime.AtRuntime && !gMemoryMapTerminated);
  Notify = Callback;
  EFI_STATUS Status = CoreExitBootServices(NULL, Key);
  assert(!Locked && Runtime.AtRuntime == !Status && (!gBS) == !Status);
  return Status;
}
