/** @file
  Lab-only mapped-register peer. No live mapping or system IRQ.
  SPDX-License-Identifier: BSD-2-Clause-Patent
**/
#include "OrionAp.h"
#include <assert.h>
#include <string.h>

enum { Normal, Scmi, ShortMap, Fifo, WrongClient, BadAck, Refused, Sleep, NoDrain, Timeout };
typedef struct {
  uint32_t Reg[52];
  const uint8_t *Reply;
  unsigned Fault, Held, Tick, Claims, Finished, Quarantined;
} LAB;

#ifdef ORION_ISR
// Run the pinned SE interrupt handler with its real channel table. Only
// model the register bank, critical section and already captured service reply.
#include "mailbox.h"
static LAB *Peer;
#define REG32(Address) Peer->Reg[((Address) - 0xa0050000) / 4]
#define BIT(N) (1u << (N))
#define hal_printf_level(...) assert(0)
static unsigned core_irq_save(void) { return 42; }
static void core_irq_restore(unsigned Saved) { assert(Saved == 42); }
#include "isr.inc"

static void Respond(mbox_client *Client, void *Input, void *Output) {
  assert(Client && !memcmp(Peer->Reg, Input, 28));
  memcpy(Output, Peer->Reply, 124);
}
#endif

static void Deliver(LAB *L) {
  assert(L->Reg[0] == 28 && L->Reg[1] == 0x4f524543 && L->Reg[2] == 1);
  assert(!memcmp(L->Reg + 3, L->Reply + 12, 16));
  assert(!L->Reg[33] && L->Reg[32] == 1);
  L->Reg[32] = 0;
#ifdef ORION_ISR
  mbox_client Client = {.rx_callback = Respond};
  mbox_context C = s_mbox_table[MBOX_CHN_AP2SE_REE];
  assert(C.dir == MBOX_DIR_RX && C.base == 0xa0050000);
  C.type = MBOX_TYPE_REG;
  C.in_use = true;
  C.cl = &Client;
  Peer = L;
  L->Reg[0xc8 / 4] = 1;
  cix_mbox_isr(&C);
  Peer = NULL;
  assert(L->Reg[0xc4 / 4] == 1 && L->Reg[33] == 1 && L->Reg[32] == 2);
#else
  memcpy(L->Reg, L->Reply, 124);
  L->Reg[33] = 1;
  L->Reg[32] = 2;
#endif
}

static uint64_t Now(void *Context) { return ((LAB *)Context)->Tick; }

static int Current(void *Context, uint64_t Epoch) {
  LAB *L = Context;
  return (Epoch == 17 || Epoch == 18) && !(L->Fault == Sleep && L->Tick);
}

static volatile uint32_t *Claim(void *Context, uint64_t Deadline, const ORION_ROUTE *Route) {
  LAB *L = Context;
  assert(!L->Held && L->Tick < Deadline);
  ++L->Claims;
  if (L->Fault == Refused) {
    return NULL;
  }
  assert(Route->Index == 10 && !Route->ProviderUid && Route->Base == 0x05060000);
  L->Held = 1;
  return L->Reg;
}

static int Pause(void *Context, uint64_t Deadline) {
  LAB *L = Context;
  assert(L->Held && L->Tick < Deadline);
  if (++L->Tick % 2 == 0 && L->Fault != Timeout) {
    Deliver(L);
  }
  return 1;
}

static int Finish(void *Context, int Quarantine, uint64_t Deadline) {
  LAB *L = Context;
  assert(L->Held);
  L->Held = 0;
  L->Finished++;
  if (!Quarantine) {
    assert(L->Reg[32] == 2 && L->Tick < Deadline);
    if (L->Fault == NoDrain) {
      L->Quarantined = 1;
      return 0;
    }
    L->Reg[32] = 0;
  }
  L->Quarantined = Quarantine;
  return 1;
}

static const uint8_t *Original;
static int FixtureHash(const uint8_t *Data, size_t Size, uint8_t Hash[32]) {
  assert(Size == 124);
  memset(Hash, memcmp(Data, Original, Size) ? 2 : 1, 32);
  return 1;
}

void TestAp(ORION_READER Initial, const uint8_t *First, const uint8_t *Second) {
  const uint8_t *A = First + 12, *B = Second + 12;
  ORION_COLD_STATE State = Initial.Inline ? OrionColdPrimed : OrionDisabled;
  ORION_BOOT_FRAME Frame;
  LAB L;
  const ORION_ROUTE Tx = {"PRP0001", "cix,cix_se2ap_mbox", "tx4", "CIXHA001",
                          0x11, 3, 0, 15, 0, 1, 10, 0x05060000, 0x10000};
  ORION_ROUTE Route;
  ORION_PROVIDER Owner = {&L, Now, &Route, Claim, Current, Pause, Finish};
  for (unsigned I = Scmi; I <= Timeout; ++I) {
    Route = Tx;
    if (I == Scmi) { Route.ProviderUid = 6; Route.Base = 0x06590000; }
    if (I == ShortMap) { Route.Base += 128; Route.Size -= 128; }
    if (I == Fifo) { Route.Index = 9; }
    if (I == WrongClient) { Route.Name = "rx4"; }
    L = (LAB){.Fault = I, .Reply = First};
    L.Reg[33] = I == BadAck ? 3 : 1;
    ORION_READER R = Initial;
    memset(&Frame, 0xff, sizeof(Frame));
    assert(OrionQueryAp(&R, &Owner, 17, A, 7, &Frame) == OrionUnknown);
    assert(R.Invalid && !L.Held && L.Quarantined == (I >= BadAck && I != Refused));
    assert(I >= BadAck || (!L.Claims && !L.Finished));
    assert(!memcmp(&Frame, (uint8_t[124]){0}, 124));
    assert(I > Refused || (!L.Reg[0] && !L.Reg[32]));
    assert(OrionQueryAp(&R, &Owner, 17, B, 8, NULL) == OrionUnknown && L.Claims == (I >= BadAck));
  }
  Route = Tx;
  L = (LAB){.Reply = First};
  L.Reg[33] = 1;
  ORION_READER R = Initial;
  assert(OrionQueryAp(&R, &Owner, 17, A, 7, &Frame) == State);
  assert(L.Finished == 1 && !L.Held && !memcmp(Frame.Bytes, First, 124));
  L.Reply = Second;
  assert(OrionQueryAp(&R, &Owner, 17, B, 7, NULL) == State);
  assert(L.Finished == 2 && R.Record.Channel[1].Reports == 4);
  assert(OrionQueryAp(&R, &Owner, 18, A, 7, NULL) == OrionUnknown && L.Claims == 2);

  Original = First;
  uint8_t Seal[32];
  memset(Seal, 1, sizeof(Seal));
  for (unsigned I = 0; I < 6; ++I) {
    R = Initial;
    ORION_BOOT_FRAME Input = Frame;
    if (I == 1) { Input.Bytes[73] ^= 1; }
    if (I == 2) { R.Boot[1] ^= 1; }
    assert(OrionImportBoot(&R, Input.Bytes, I == 3 ? 123 : 124, Seal, FixtureHash,
                           I == 4 ? B : A, 17, I == 5 ? 18 : 17) == (I ? OrionUnknown : State));
    assert(OrionImportBoot(&R, Frame.Bytes, 124, Seal, FixtureHash, A, 17, 17) == OrionUnknown);
  }
}
