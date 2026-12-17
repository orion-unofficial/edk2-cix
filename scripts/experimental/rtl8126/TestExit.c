/** @file
  Service shims for the pinned DXE termination functions. The guest
  supplies notifications and key changes. The descriptor list is empty.
  SPDX-License-Identifier: BSD-2-Clause-Patent
**/
#include <assert.h>
#include <stdint.h>
#include <string.h>

typedef uint64_t UINTN, EFI_STATUS;
typedef uint32_t UINT32;
typedef void *EFI_HANDLE;
typedef int EFI_BOOT_SERVICES;
typedef struct Entry { struct Entry *ForwardLink; } LIST_ENTRY;
typedef struct { LIST_ENTRY Link; unsigned Type; UINTN Start, End; } MEMORY_MAP;

#define IN
#define TRUE 1
#define FALSE 0
#define EFI_ERROR(x) ((x) != 0)
#define EFI_SUCCESS 0
#define EFI_INVALID_PARAMETER ((UINTN)0x8000000000000002ULL)
#define RUNTIME_PAGE_ALLOCATION_GRANULARITY 65536
#define IS_ALIGNED(n,a) (((n) & ((a)-1)) == 0)
#define CR(p,t,l,s) ((t *)(p))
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
static struct { int AtRuntime; } Runtime, *gRuntime = &Runtime;
static UINTN mMemoryMapKey;
static UINTN (*Notify)(int);

static void CoreAcquireMemoryLock(void) { assert(!Locked); Locked = 1; }
static void CoreReleaseMemoryLock(void) { assert(Locked); Locked = 0; }

static void CoreNotifySignalList(int *Event) {
  assert(!Locked && gBS && gMemoryMapTerminated == (*Event == 4));
  mMemoryMapKey = Notify(*Event);
}

static void TimerOff(void *Timer, int Period) {
  assert(!Period && !gMemoryMapTerminated);
  mMemoryMapKey = Notify(2);
}
static void InterruptOff(void *Cpu) { assert(gMemoryMapTerminated); }
static struct { void (*SetTimerPeriod)(void *, int); } Timer = {TimerOff}, *gTimer = &Timer;
static struct { void (*DisableInterrupt)(void *); } Cpu = {InterruptOff}, *gCpu = &Cpu;

#include "CoreFunctions.h"

EFI_STATUS Attempt(UINTN Key, UINTN (*Callback)(int), int First) {
  if (First) {
    mExitBootServicesCalled = gMemoryMapTerminated = Runtime.AtRuntime = 0;
    gBS = &Services;
    System.BootServices = gBS;
  }
  assert(gBS && !Runtime.AtRuntime && !gMemoryMapTerminated);
  Notify = Callback;
  EFI_STATUS Status = CoreExitBootServices(NULL, Key);
  assert(!Locked && Runtime.AtRuntime == !Status && (!gBS) == !Status);
  return Status;
}
