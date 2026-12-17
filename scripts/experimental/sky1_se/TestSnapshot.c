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
  ORION_COLD_STATE Expected = Cdob[11] == 5 ? OrionColdPrimed : OrionDisabled;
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
