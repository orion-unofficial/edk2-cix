/** @file
  Exclusive AP2SE REE register-channel adapter for the source-SE experiment.
  SPDX-License-Identifier: BSD-2-Clause-Patent
**/
#include "OrionAp.h"

#if !defined(ORION_TEST_RAM) && !defined(__AARCH64EL__)
#error The Device mapping requires little-endian AArch64
#endif

typedef struct {
  const ORION_PROVIDER *Owner;
  volatile uint32_t *Bank;
  uint64_t Epoch, Deadline;
  int Invalid;
  ORION_BOOT_FRAME Response;
} QUERY;

static int Same(const char *Value, const char *Expected) {
  if (!Value) {
    return 0;
  }
  while (*Expected && *Value == *Expected) {
    ++Value;
    ++Expected;
  }
  return *Value == *Expected;
}

static int Match(const ORION_ROUTE *R) {
  return Same(R->ClientHid, "PRP0001") && Same(R->Compatible, "cix,cix_se2ap_mbox") &&
         R->ClientUid == 0x11 && R->ClientSta == 3 && Same(R->Name, "tx4") &&
         Same(R->ProviderHid, "CIXHA001") && !R->ProviderUid && R->ProviderSta == 15 &&
         !R->Direction && R->Cells == 1 && R->Index == 10 &&
         R->Base == 0x05060000 && R->Size == 0x10000;
}

static uint64_t Clock(void *Context) {
  QUERY *Q = Context;
  return Q->Owner->Now(Q->Owner->Context);
}

static int Current(QUERY *Q) {
  return Q->Owner->Current(Q->Owner->Context, Q->Epoch) == 1;
}

static int Claim(void *Context, uint64_t Deadline) {
  QUERY *Q = Context;
  ORION_ROUTE Route = {0};
  if (!Current(Q)) {
    return 0;
  }
  Q->Bank = Q->Owner->Claim(Q->Owner->Context, Deadline, &Route);
  if (!Q->Bank) {
    return 0;
  }
  if (!Match(&Route) || ((uintptr_t)Q->Bank & 3) || !Current(Q)) {
    Q->Owner->Finish(Q->Owner->Context, 1, Deadline);
    return 0;
  }
  return 1;
}

static int Get(void *Context, unsigned Offset, uint32_t *Value) {
  QUERY *Q = Context;
  if ((Offset & 3) || (Offset >= 124 && Offset != 0x80 && Offset != 0x84) || !Current(Q)) {
    return 0;
  }
  *Value = Q->Bank[Offset / 4];
#if defined(__AARCH64EL__)
  __asm__ volatile("dmb oshld" ::: "memory");
#endif
  if (Offset < 124) {
    for (unsigned J = 0; J < 4; ++J) {
      Q->Response.Bytes[Offset + J] = (uint8_t)(*Value >> (J * 8));
    }
  }
  // Never use a read-modify-write to clear unrecognised completion bits.
  return Offset != 0x84 || *Value <= 1;
}

static int Put(void *Context, unsigned Offset, uint32_t Value) {
  QUERY *Q = Context;
  if ((Offset & 3) || (Offset >= 28 && !(Offset == 0x80 && Value == 1) &&
                      !(Offset == 0x84 && Value == 0)) || !Current(Q)) {
    return 0;
  }
#if defined(__AARCH64EL__)
  __asm__ volatile("dmb osh" ::: "memory");
#endif
  Q->Bank[Offset / 4] = Value;
  return 1;
}

static int Pause(void *Context, uint64_t Deadline) {
  QUERY *Q = Context;
  return Current(Q) && Q->Owner->Pause(Q->Owner->Context, Deadline) == 1;
}

static void Finish(void *Context, int Quarantine) {
  QUERY *Q = Context;
  Quarantine |= !Current(Q);
  Q->Invalid = Q->Owner->Finish(Q->Owner->Context, Quarantine, Q->Deadline) != 1 || Quarantine;
  Q->Bank = NULL;
}

static ORION_COLD_STATE Stop(ORION_READER *R) {
  OrionInvalidateReader(R);
  return R ? R->Record.Cold : OrionUnknown;
}

ORION_COLD_STATE OrionQueryAp(ORION_READER *R, const ORION_PROVIDER *P,
                              uint64_t Epoch, const uint8_t Nonce[16], uint64_t Deadline,
                              ORION_BOOT_FRAME *Copy) {
  if (Copy) {
    *Copy = (ORION_BOOT_FRAME){0};
  }
  if (!R || !P || !P->Now || !P->Claim || !P->Current || !P->Pause || !P->Finish ||
      !Epoch || (R->ColdEpoch && R->ColdEpoch != Epoch) || (Copy && R->Flags)) {
    return Stop(R);
  }
  R->ColdEpoch = Epoch;
  QUERY Q = {.Owner = P, .Epoch = Epoch, .Deadline = Deadline};
  ORION_MAILBOX Mailbox = {&Q, Clock, Claim, Get, Put, Pause, Finish};
  OrionReadMailbox(R, &Mailbox, Nonce, Deadline);
  if (R->Invalid || Q.Invalid || !Current(&Q)) {
    return Stop(R);
  }
  if (Copy) {
    *Copy = Q.Response;
  }
  return R->Record.Cold;
}

static uint64_t Initial(void *Context) {
  (void)Context;
  return 0; // Immutable boot data precedes the first runtime clock sample.
}

static size_t Replay(void *Context, const uint8_t *Request, uint8_t *Reply, uint64_t Deadline) {
  (void)Request;
  (void)Deadline;
  ORION_BOOT_FRAME *Frame = Context;
  for (unsigned I = 0; I < sizeof(Frame->Bytes); ++I) {
    Reply[I] = Frame->Bytes[I];
  }
  return sizeof(Frame->Bytes);
}

ORION_COLD_STATE OrionImportBoot(ORION_READER *R, const uint8_t *Record, size_t Size,
                                 const uint8_t TrustedDigest[32], ORION_SHA256 Hash,
                                 const uint8_t Nonce[16], uint64_t ColdEpoch, uint64_t CurrentEpoch) {
  ORION_BOOT_FRAME Local;
  uint8_t Digest[32];
  if (!R || !R->Ready || R->Flags || !Record || Size != sizeof(Local.Bytes) ||
      !Hash || !TrustedDigest || !ColdEpoch || ColdEpoch != CurrentEpoch) {
    return Stop(R);
  }
  for (unsigned I = 0; I < Size; ++I) {
    Local.Bytes[I] = Record[I];
  }
  if (Hash(Local.Bytes, Size, Digest) != 1) {
    return Stop(R);
  }
  for (unsigned I = 0; I < sizeof(Digest); ++I) {
    if (Digest[I] != TrustedDigest[I]) {
      return Stop(R);
    }
  }
  R->ColdEpoch = ColdEpoch;
  ORION_TRANSPORT T = {&Local, Initial, Replay};
  return OrionRead(R, &T, Nonce, 1);
}
