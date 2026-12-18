/** @file
  Feed one measured SE digest, expected boot, CDOB and two saved lab replies
  to the AP implementation. All mailbox and time inputs are synthetic.
  SPDX-License-Identifier: BSD-2-Clause-Patent
**/
#include "OrionSnapshot.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

typedef struct {
  ORION_READER Reader;
  uint8_t Data[124];
  uint64_t Time;
  size_t Length;
  unsigned Calls, Invalidate;
} LAB;

static uint64_t Now(void *Context) {
  return ((LAB *)Context)->Time;
}

static size_t Exchange(void *Context, const uint8_t *Request, uint8_t *Reply, uint64_t Deadline) {
  static const uint8_t Header[12] = {28, 0, 0, 0, 0x43, 0x45, 0x52, 0x4f, 1};
  LAB *L = Context;
  assert(L->Time < Deadline && L->Reader.Busy);
  assert(memcmp(Request, Header, sizeof(Header)) == 0);
  assert(memcmp(Request + 12, L->Reader.Previous, 16) == 0);
  ++L->Calls;
  ++L->Time;
  memcpy(Reply, L->Data, sizeof(L->Data));
  if (L->Invalidate) {
    OrionInvalidateReader(&L->Reader);
  }
  return L->Length;
}

static ORION_COLD_STATE Read(LAB *L, const uint8_t *Nonce, uint64_t Deadline) {
  ORION_TRANSPORT T = {L, Now, Exchange};
  return OrionRead(&L->Reader, &T, Nonce, Deadline);
}

static void Blocked(LAB L, const uint8_t *Nonce, ORION_COLD_STATE Expected) {
  assert(Read(&L, Nonce, 9) == Expected && L.Reader.Invalid);
  unsigned Calls = L.Calls;
  assert(Read(&L, Nonce, 10) == Expected && L.Calls == Calls);
  assert(L.Reader.Record.Cold == Expected && !L.Reader.Record.Channel[1].Reports);
}

// Fixed sky1emu TRNG stream. BL2 receives the first 16 words, BL33 the next 16.
static int Hash(const uint8_t *Input, size_t Size, uint8_t Digest[32]) {
  assert(Size == 80 && !memcmp(Input, "Orion SE boot v1", 16));
  assert(!memcmp(Input + 16,
                 "\xc1\x70\x68\xe0\x66\x00\x19\x95\xa7\x6f\xa8\x4e\x54\x9c\xe6\x91"
                 "\xfd\x57\xca\x9f\xf2\xbc\xa4\xfa\x43\x5f\xe2\x7e\xc0\x29\x3b\xb0"
                 "\xf9\x76\x69\x1a\x3e\xb6\xbd\x9e\x9f\xac\x41\x16\xec\x21\x89\x5e"
                 "\xb5\x89\x41\x31\x4a\xf8\xda\x67\xbb\x73\x1e\xc3\xd8\x70\xdc\x58", 64));
  memcpy(Digest, "\x5e\x7d\xa9\xf8\x79\x48\x27\x43\x74\x4d\x08\xe5\x96\xcc\x80\x1e"
                 "\xee\x6b\x27\x33\x67\x1b\x03\x9c\x0b\xce\x10\x5c\x13\x6b\x8d\x5a", 32);
  return 1;
}

enum { Good, Denied, Busy, Pending, Stale, IoError, NoReply, Stopped, Backwards,
       Suspended, Short, Torn, Lost, Last, LateRelease };
typedef struct {
  ORION_READER Reader;
  const uint8_t *Reply;
  uint64_t Time;
  unsigned Fault, Held, Acquired, Quarantine, Ack, Sent, Pauses, Writes, Reads;
} BOX;

static uint64_t Clock(void *Context) {
  return ((BOX *)Context)->Time;
}

static int Acquire(void *Context, uint64_t Deadline) {
  BOX *B = Context;
  assert(!B->Held && B->Time < Deadline && B->Reader.Busy);
  ++B->Acquired;
  B->Ack = B->Fault != Busy;
  B->Sent = B->Writes = B->Reads = B->Pauses = 0;
  B->Held = B->Fault != Denied;
  return B->Held;
}

static void Release(void *Context, int Quarantine) {
  BOX *B = Context;
  assert(B->Held && !B->Reader.Busy);
  B->Quarantine = Quarantine;
  B->Held = 0;
  if (B->Fault == LateRelease) {
    B->Time += 2;
  }
}

static int Pause(void *Context, uint64_t Deadline) {
  BOX *B = Context;
  assert(B->Held && B->Time < Deadline && B->Sent && !B->Ack);
  B->Time += B->Fault != Stopped;
  ++B->Pauses;
  if (B->Fault == Suspended) {
    OrionInvalidateReader(&B->Reader);
  } else if (B->Fault == Backwards) {
    B->Time = 1;
  } else if (B->Pauses == 2 && B->Fault != NoReply && B->Fault != Stopped) {
    B->Ack = 1;
  }
  return 1;
}

static int Put(void *Context, unsigned Offset, uint32_t Value) {
  BOX *B = Context;
  assert(B->Held && !B->Sent && B->Reader.Busy);
  if (Offset == 0x84) {
    assert(B->Writes == 7 && B->Ack && !Value);
    B->Ack = B->Fault == Stale;
  } else if (Offset == 0x80) {
    assert(B->Writes == 7 && !B->Ack && Value == 1);
    B->Sent = 1;
  } else {
    static const uint32_t Header[] = {28, 0x4f524543, 1};
    assert(Offset == B->Writes * 4 && Offset < 28 && B->Ack);
    if (Offset < 12) {
      assert(Value == Header[B->Writes]);
    } else {
      for (unsigned J = 0; J < 4; ++J) {
        assert((uint8_t)(Value >> (8 * J)) == B->Reader.Previous[Offset - 12 + J]);
      }
    }
    ++B->Writes;
    if (B->Fault == IoError) {
      return 0;
    }
  }
  return 1;
}

static int Get(void *Context, unsigned Offset, uint32_t *Value) {
  BOX *B = Context;
  assert(B->Held && B->Reader.Busy);
  *Value = 0;
  if (Offset == 0x84) {
    *Value = B->Ack && !(B->Fault == Lost && B->Reads == 62);
  } else if (Offset == 0x80) {
    *Value = B->Fault == Pending;
  } else {
    assert(B->Sent && B->Ack && Offset == B->Reads % 31 * 4 && B->Reads < 62);
    for (unsigned J = 0; J < 4; ++J) {
      *Value |= (uint32_t)B->Reply[Offset + J] << (8 * J);
    }
    if ((B->Fault == Short && !Offset) || (B->Fault == Torn && B->Reads == 61)) {
      *Value ^= 4;
    }
    ++B->Reads;
  }
  return 1;
}

static void Mailbox(const uint8_t *Digest, const uint8_t *Boot, const uint8_t *Cdob,
                    const uint8_t *First, const uint8_t *Second, const uint8_t *A,
                    const uint8_t *B, ORION_COLD_STATE Expected) {
  uint8_t Page[4096] = {0};
  ORION_READER R = {0};
  assert(!OrionOpenHandoff(&R, Digest, Page, sizeof(Page), Hash, Cdob, 24, 32));
  uint32_t Seed = 0x12345678;
  for (unsigned I = 0; I < 32; ++I) {
    Seed = Seed * 1103515245u + 12345u;
    if (I >= 16) {
      for (unsigned J = 0; J < 4; ++J) {
        Page[32 + (I - 16) * 4 + J] = (uint8_t)(Seed >> (8 * J));
      }
    }
  }
  R = (ORION_READER){0};
  assert(!OrionOpenHandoff(&R, Digest, Page, 4095, Hash, Cdob, 24, 32));
  R = (ORION_READER){0};
  assert(OrionOpenHandoff(&R, Digest, Page, sizeof(Page), Hash, Cdob, 24, 32));
  assert(!memcmp(R.Boot, Boot, 16));
  BOX Box = {.Reader = R, .Reply = First};
  ORION_MAILBOX M = {&Box, Clock, Acquire, Get, Put, Pause, Release};
  assert(OrionReadMailbox(&Box.Reader, &M, A, 6) == Expected);
  assert(!Box.Held && !Box.Quarantine && Box.Reads == 62 && Box.Pauses == 2);
  R = Box.Reader;
  Box.Reply = Second;
  assert(OrionReadMailbox(&Box.Reader, &M, B, 6) == Expected);
  assert(!Box.Held && !Box.Quarantine && Box.Reader.Record.Channel[1].Reports == 4);
  assert(OrionReadMailbox(&Box.Reader, &M, B, 6) == OrionUnknown && Box.Acquired == 2);
  Box = (BOX){.Reader = R, .Time = 2, .Reply = Second, .Fault = LateRelease};
  assert(OrionReadMailbox(&Box.Reader, &M, B, 6) == OrionUnknown);
  assert(Box.Reader.Invalid && !Box.Held && Box.Reads == 62 && !Box.Reader.Record.Channel[1].Reports);
  for (unsigned I = Denied; I < Last; ++I) {
    Box = (BOX){.Reader = R, .Time = 2, .Reply = Second, .Fault = I};
    assert(OrionReadMailbox(&Box.Reader, &M, B, 6) == OrionUnknown);
    assert(Box.Reader.Invalid && !Box.Held && Box.Quarantine == (I != Denied));
    assert(Box.Sent == (I >= NoReply));
    assert(I > Pending || !Box.Writes);
    assert(I != Stopped || Box.Pauses == 5001);
    assert(OrionReadMailbox(&Box.Reader, &M, B, 9) == OrionUnknown && Box.Acquired == 1);
  }
}

void TestAp(ORION_READER Initial, const uint8_t *First, const uint8_t *Second);

int main(void) {
  uint8_t Digest[32], Boot[16], Cdob[24], First[124], Second[124];
  const uint8_t A[16] = {0x33, 0x22, 0x11, 0, 0x77, 0x66, 0x55, 0x44, 0xbb, 0xaa, 0x99, 0x88, 0xff, 0xee, 0xdd, 0xcc};
  uint8_t B[16];
  memcpy(B, A, sizeof(B));
  memcpy(B, "\xef\xbe\xad\xde", 4);
  assert(fread(Digest, 1, 32, stdin) == 32 && fread(Boot, 1, 16, stdin) == 16);
  assert(fread(Cdob, 1, 24, stdin) == 24 && fread(First, 1, 124, stdin) == 124);
  assert(fread(Second, 1, 124, stdin) == 124 && fgetc(stdin) == EOF);
  LAB L = { .Time = 1, .Length = sizeof(First) };
  ORION_READER Bad = {0};
  Digest[31] ^= 1;
  assert(!OrionOpen(&Bad, Digest, Boot, Cdob, 24, 32));
  Digest[31] ^= 1;
  assert(!OrionOpen(&Bad, Digest, Boot, Cdob, 24, 32));
  Bad = (ORION_READER){0};
  assert(!OrionOpen(&Bad, Digest, Boot, Cdob, 24, 16));
  assert(OrionOpen(&L.Reader, Digest, Boot, Cdob, 24, 32));
  TestAp(L.Reader, First, Second);
  ORION_COLD_STATE Expected = L.Reader.Inline ? OrionColdPrimed : OrionDisabled;
  Mailbox(Digest, Boot, Cdob, First, Second, A, B, Expected);
  memcpy(L.Data, First, 124);
  assert(Read(&L, A, 9) == Expected && L.Calls == 1);
  assert(!L.Reader.Record.Channel[1].Reports);
  Blocked(L, B, OrionUnknown); // first reply replayed for second nonce
  Blocked(L, A, OrionUnknown);
  memcpy(L.Data, Second, 124);
  for (unsigned I = 0; I < 76; ++I) {
    LAB Corrupt = L;
    Corrupt.Data[I] ^= 1;
    Blocked(Corrupt, B, I == 74 ? OrionPrimeFailed : OrionUnknown);
  }
  for (unsigned I = 12; I <= 20; I += 4) {
    LAB Failure = L;
    Failure.Data[72 + I / 8] |= 1u << (I % 8);
    Blocked(Failure, B, OrionPrimeFailed);
  }
  LAB Fault = L;
  Fault.Length--;
  Blocked(Fault, B, OrionUnknown);
  Fault = L;
  Fault.Invalidate = 1;
  Blocked(Fault, B, OrionUnknown);
  Fault = L;
  Fault.Time = 8;
  Blocked(Fault, B, OrionUnknown);
  Fault = L;
  Fault.Time = 1;
  Blocked(Fault, B, OrionUnknown);
  Fault = L;
  Fault.Data[96] = 3;
  Blocked(Fault, B, OrionUnknown);

  assert(Read(&L, B, 9) == Expected && L.Calls == 2);
  ORION_IRQ_RECORD *Irq = L.Reader.Record.Channel + 1;
  assert(Irq->InlineSeen == 5 && Irq->LinkSeen == 0x1200 && Irq->LastGroup == 0x1000 && Irq->Reports == 4);
  B[0] = L.Data[12] = 0x55;
  assert(Read(&L, B, 9) == Expected && Irq->Reports == 4);
  B[0] = L.Data[12] = 0x56;
  L.Data[88] ^= 4;
  Blocked(L, B, OrionUnknown);
  OrionInvalidateReader(&L.Reader);
  assert(!Irq->Reports && !OrionOpen(&L.Reader, Digest, Boot, Cdob, 24, 32));
  return 0;
}
