/** @file
  Freestanding AP-side validation. A cold record never certifies current
  memory protection, address coverage, or correction of returned data.
  SPDX-License-Identifier: BSD-2-Clause-Patent
**/
#include "OrionSnapshot.h"

// The two read-only experiments in qualify.POLICIES, disabled then Inline.
static const uint8_t Digest[2][32] = {
  {
    0xdd, 0xcc, 0x18, 0xe4, 0x90, 0xa1, 0x0a, 0x0c, 0x69, 0x92, 0xed, 0x2c, 0xa4, 0x58, 0xbf, 0xdf,
    0xc7, 0x27, 0x77, 0x73, 0xc4, 0x5d, 0x9b, 0xa7, 0x92, 0xad, 0xea, 0xb6, 0x07, 0xdc, 0x7a, 0x7f,
  },
  {
    0x6d, 0x71, 0x8b, 0x0a, 0x68, 0x20, 0xf7, 0xff, 0xb0, 0x31, 0xc9, 0xac, 0x06, 0x01, 0x43, 0xbb,
    0x67, 0xf3, 0xce, 0xd5, 0xb1, 0xcc, 0x2c, 0x62, 0x8d, 0xa6, 0x9e, 0x98, 0x52, 0xac, 0xb2, 0x55,
  },
};
static const uint8_t Tag[2][16] = {
  {
    0xb3, 0x6a, 0xa9, 0x54, 0x2c, 0x52, 0x47, 0x28, 0x64, 0x0d, 0xa6, 0x58, 0xe7, 0xf9, 0x18, 0xe9,
  },
  {
    0x64, 0x1a, 0x01, 0xa0, 0xbf, 0xf5, 0x3c, 0x90, 0x83, 0xbf, 0x47, 0xdd, 0xdd, 0x9d, 0xa4, 0x41,
  },
};

static uint32_t Word(const uint8_t *P) {
  return P[0] | (uint32_t)P[1] << 8 | (uint32_t)P[2] << 16 | (uint32_t)P[3] << 24;
}

static int Equal(const uint8_t *A, const uint8_t *B, size_t N) {
  for (size_t I = 0; I < N; ++I) {
    if (A[I] != B[I]) {
      return 0;
    }
  }
  return 1;
}

static ORION_COLD_STATE Reject(ORION_READER *R) {
  R->Invalid = 1;
  R->Ready = R->Busy = 0;
  R->Record = (ORION_OBSERVATION){ 0 };
  R->Record.Cold = R->Failed ? OrionPrimeFailed : OrionUnknown;
  return R->Record.Cold;
}

void OrionInvalidateReader(ORION_READER *R) {
  if (R) {
    Reject(R);
  }
}

int OrionOpen(ORION_READER *R, const uint8_t Measured[32], const uint8_t Boot[16],
              const uint8_t *Cdob, size_t Size, uint32_t FittedGiB) {
  if (!R || R->Invalid || R->Ready || !Measured || !Boot || !Cdob || Size != 24 ||
      Equal(Boot, (const uint8_t[16]){ 0 }, 16) ||
      Word(Cdob) != 0x424f4443 || Word(Cdob + 4) != 1 || Cdob[8] != 1 || Cdob[9] != 15 ||
      (Cdob[10] != 1 && Cdob[10] != 2) || !(Word(Cdob + 20) & 0xffff) ||
      (Word(Cdob + 20) & 0xffff) > 3200) {
    OrionInvalidateReader(R);
    return 0;
  }

  switch (FittedGiB) {
    case 8: case 12: case 16: case 24: case 32: case 48: case 64: break;
    default: Reject(R); return 0;
  }
  unsigned Policy = Equal(Measured, Digest[1], 32);
  uint32_t Total = FittedGiB * (Policy ? 896u : 1024u);
  uint32_t Low = Total < 30720 ? Total : 30720;
  uint32_t Available = Word(Cdob + 16);
  if (!Equal(Measured, Digest[Policy], 32) || Word(Cdob + 12) != Total ||
      (Available != Total && Available != Low - 64 - Low / 32)) {
    Reject(R);
    return 0;
  }
  for (unsigned I = 0; I < 16; ++I) {
    R->Tag[I] = Tag[Policy][I];
    R->Boot[I] = Boot[I];
  }
  R->Inline = Policy;
  R->Aggregate = Cdob[11];
  R->Total = Total;
  R->Ready = 1;
  return 1;
}

static void Erase(uint8_t *Data, size_t N) {
  volatile uint8_t *P = Data;
  while (N--) {
    *P++ = 0;
  }
}

int OrionOpenHandoff(ORION_READER *R, const uint8_t Measured[32],
                     const uint8_t *Handoff, size_t HandoffSize, ORION_SHA256 Hash,
                     const uint8_t *Cdob, size_t Size, uint32_t FittedGiB) {
  if (!R || R->Invalid || R->Ready || !Handoff || HandoffSize != 4096 || !Hash) {
    OrionInvalidateReader(R);
    return 0;
  }
  // Match OrionPrepare on the SE. Only SocInfo.Rng enters the hash.
  uint8_t Input[80] = "Orion SE boot v1", Digest[32] = {0};
  unsigned Varied = 0;
  for (unsigned I = 0; I < 64; ++I) {
    Input[16 + I] = Handoff[32 + I];
    Varied |= Input[16 + I] ^ Input[16];
  }
  int Ok = Varied && Hash(Input, sizeof(Input), Digest) == 1;
  Erase(Input, sizeof(Input));
  Ok = Ok && OrionOpen(R, Measured, Digest, Cdob, Size, FittedGiB);
  Erase(Digest, sizeof(Digest));
  if (!Ok) {
    Reject(R);
  }
  return Ok;
}

static int NextIrq(ORION_IRQ_RECORD *Out, const ORION_IRQ_RECORD *Old, const uint8_t *Data) {
  static const uint32_t Groups[] = {3, 12, 0x200, 0x400, 0x800, 0x1000, 0x2000};
  uint32_t Seen = Word(Data), Last = Word(Data + 4), Count = Word(Data + 8);
  uint32_t Before = Old->InlineSeen | Old->LinkSeen;
  if ((Seen & ~0x3e0fu) || (Last & ~Seen) || (Before & ~Seen) || Count < Old->Reports) {
    return 0;
  }
  if (Count == Old->Reports && Seen == Before && Last == Old->LastGroup) {
    *Out = *Old;
    return 1;
  }
  // A new last report accounts for one group, including any new bits
  // it actually contains. Other new bits need earlier reports.
  unsigned Matches = 0, Needed = 1;
  for (unsigned I = 0; I < sizeof(Groups) / sizeof(Groups[0]); ++I) {
    Matches += (Last & ~Groups[I]) == 0;
    Needed += (Seen & ~Before & ~Last & Groups[I]) != 0;
  }
  if (Matches != 1 || (Count != UINT32_MAX && Count - Old->Reports < Needed)) {
    return 0;
  }
  *Out = (ORION_IRQ_RECORD){Seen & 15, Seen & 0x3e00, Last, Count};
  return 1;
}

ORION_COLD_STATE OrionRead(ORION_READER *R, const ORION_TRANSPORT *T,
                           const uint8_t Nonce[16], uint64_t Deadline) {
  if (!R) {
    return OrionUnknown;
  }
  if (!R->Ready || R->Invalid || R->Busy || !T || !T->Now || !T->Exchange || !Nonce ||
      Equal(Nonce, (const uint8_t[16]){ 0 }, 16) || Equal(Nonce, R->Previous, 16)) {
    return Reject(R);
  }

  uint8_t Request[28] = {28, 0, 0, 0, 'C', 'E', 'R', 'O', 1};
  uint8_t Reply[124] = {0};
  R->Busy = 1;
  uint64_t Start = T->Now(T->Context);
  if (R->Invalid || Start < R->LastTime || Start >= Deadline) {
    return Reject(R);
  }
  for (unsigned I = 0; I < 16; ++I) {
    Request[12 + I] = R->Previous[I] = Nonce[I];
  }
  size_t Length = T->Exchange(T->Context, Request, Reply, Deadline);
  uint64_t End = T->Now(T->Context);
  if (R->Invalid || End < Start || End >= Deadline || Length != sizeof(Reply) ||
      Word(Reply) != sizeof(Reply) || Word(Reply + 4) != 0x4f524543 || Word(Reply + 8) != 0x0143454f ||
      !Equal(Reply + 12, R->Previous, 16) || !Equal(Reply + 28, R->Tag, 16) ||
      !Equal(Reply + 44, R->Boot, 16)) {
    return Reject(R);
  }

  uint32_t Flags = Word(Reply + 60), Base = Word(Reply + 64), Masks = Word(Reply + 72);
  uint32_t Bits = Flags >> 8, Link = (Flags >> 4) & 3;
  if (Masks & 0xfff000) {
    R->Failed = 1;
    return Reject(R);
  }
  if (Word(Reply + 68) != R->Total || (Flags & 0xcf) != (R->Inline ? 0xcfu : 15u) ||
      (R->Flags && R->Flags != Flags) || R->Aggregate != (R->Inline || Link ? 5u : 3u) ||
      (R->Inline ? (Bits < 29 || Bits > 35 || R->Total != (4u * (1u << (Bits - 20)) * 7u / 8u) ||
                    Base != 0x20000000 || Masks != 0x0f000fff) : (Bits || Base || Masks))) {
    return Reject(R);
  }
  ORION_OBSERVATION Next = { .LinkRequested = Link };
  for (unsigned I = 0; I < 4; ++I) {
    if (!NextIrq(&Next.Channel[I], &R->Record.Channel[I], Reply + 76 + I * 12)) {
      return Reject(R);
    }
  }
  Next.Cold = R->Inline ? OrionColdPrimed : OrionDisabled;
  R->LastTime = End;
  R->Flags = Flags;
  R->Record = Next;
  R->Busy = 0;
  return Next.Cold;
}

// AP2SE REE protocol from the retained MailBoxLib SendCmdSyncRegChannel.
// No physical mapping, clock/reset operation, IRQ or DDR acknowledgement.
enum { Trigger = 0x80, Ack = 0x84 };
typedef struct {
  ORION_READER *Reader;
  const ORION_MAILBOX *Box;
  uint64_t Last, Deadline;
  int Claimed;
} TRANSACTION;

static uint64_t Time(void *Context) {
  TRANSACTION *T = Context;
  uint64_t Now = T->Box->Now(T->Box->Context);
  if (Now < T->Last || Now >= T->Deadline) {
    OrionInvalidateReader(T->Reader);
  }
  T->Last = Now;
  return Now;
}

static int Active(TRANSACTION *T) {
  Time(T);
  return !T->Reader->Invalid;
}

static int Read(TRANSACTION *T, unsigned Offset, uint32_t *Value) {
  return Active(T) && T->Box->Read(T->Box->Context, Offset, Value) == 1;
}

static int Write(TRANSACTION *T, unsigned Offset, uint32_t Value) {
  return Active(T) && T->Box->Write(T->Box->Context, Offset, Value) == 1;
}

static size_t Exchange(void *Context, const uint8_t *Request, uint8_t *Reply, uint64_t Deadline) {
  TRANSACTION *T = Context;
  const ORION_MAILBOX *M = T->Box;
  uint32_t Value;
  if (!Active(T) || M->Acquire(M->Context, Deadline) != 1) {
    return 0;
  }
  T->Claimed = 1;
  if (!Read(T, Ack, &Value) || !(Value & 1) || !Read(T, Trigger, &Value) || Value) {
    return 0;
  }
  for (unsigned I = 0; I < 28; I += 4) {
    if (!Write(T, I, Word(Request + I))) {
      return 0;
    }
  }
  // Confirm the old completion is gone before ringing the doorbell.
  if (!Read(T, Ack, &Value) || !(Value & 1) || !Write(T, Ack, Value & ~1u) ||
      !Read(T, Ack, &Value) || (Value & 1) ||
      !Read(T, Trigger, &Value) || Value || !Write(T, Trigger, 1)) {
    return 0;
  }
  for (unsigned Poll = 0; ; ++Poll) {
    if (!Read(T, Ack, &Value)) {
      return 0;
    }
    if (Value & 1) {
      break;
    }
    // Also bound a stopped timer. Never force the mailbox idle on timeout.
    if (Poll == 5001 || !Active(T) || M->Pause(M->Context, Deadline) != 1) {
      return 0;
    }
  }
  // Do not use an untrusted length to index the register block. Verify
  // stability across a second copy before passing the frame to OrionRead.
  for (unsigned Pass = 0; Pass < 2; ++Pass) {
    for (unsigned I = 0; I < 124; I += 4) {
      if (!Read(T, I, &Value) || (!I && Value != 124) ||
          (Pass && Value != Word(Reply + I))) {
        return 0;
      }
      for (unsigned J = 0; J < 4; ++J) {
        Reply[I + J] = (uint8_t)(Value >> (8 * J));
      }
    }
    if (!Read(T, Ack, &Value) || !(Value & 1)) {
      return 0;
    }
  }
  return 124;
}

ORION_COLD_STATE OrionReadMailbox(ORION_READER *R, const ORION_MAILBOX *M,
                                  const uint8_t Nonce[16], uint64_t Deadline) {
  if (!R || !M || !M->Now || !M->Acquire || !M->Read || !M->Write || !M->Pause || !M->Release) {
    return R ? Reject(R) : OrionUnknown;
  }
  TRANSACTION T = {R, M, R->LastTime, Deadline, 0};
  ORION_TRANSPORT Transport = {&T, Time, Exchange};
  OrionRead(R, &Transport, Nonce, Deadline);
  if (T.Claimed) {
    M->Release(M->Context, R->Invalid);
    if (!R->Invalid && Active(&T)) {
      R->LastTime = T.Last;
    }
  }
  return R->Record.Cold;
}
