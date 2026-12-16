/* SPDX-License-Identifier: BSD-2-Clause-Patent
 * Host-only differential test. See test_rge.py for the exact upstream slices.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>
#undef NULL
#include "RgeHw.c"
#include "Register.h"
#include "rgemcode.h"

struct rge_softc {
  struct { const char *dv_xname; } sc_dev;
  enum rge_mac_type rge_type;
  struct rge_pair mac[512], phy[8192];
  const struct rge_pair *rge_macp, *rge_phyp;
  int rge_nmac, rge_nphy;
  uint64_t rge_mcodever;
  uint16_t rge_rcodever;
};

// Save every OCP command including read addresses, page selection and
// patch handshakes. Responses here are register echoes, not PHY behaviour.
static UINT16 Mac[32768], Phy[32768], Ram[3][256];
static UINT32 Reply, Index;
static UINT64 Commands[16384], Target[16384];

static RETURN_STATUS
Record (VOID *Context, UINT32 Offset, UINT8 Width, UINT32 Value)
{
  UINT16 Reg = (Value >> 15) & 0xfffe;
  UINT16 *Slot = (Offset == MAC_OCP ? Mac : Phy) + Reg / 2;

  assert (Width == 4 && (Offset == PHY_OCP || Offset == MAC_OCP));
  assert (Index < ARRAY_SIZE (Commands));
  Commands[Index++] = ((UINT64)Offset << 32) | Value;
  if (Offset == MAC_OCP && Reg >= 0xf800 && Reg < 0xfa00) {
    UINT16 Page = Mac[0xe446 / 2] & 3;
    assert (Page < 3);
    Slot = &Ram[Page][(Reg - 0xf800) / 2];
  }
  if (Value & OCP_BUSY) {
    *Slot = (UINT16)Value;
    Phy[0xb800 / 2] = Phy[0xb820 / 2] & 0x10 ? 0x40 : 0;
    Reply = 0;
  } else {
    Reply = *Slot | OCP_BUSY;
  }
  return RETURN_SUCCESS;
}

static RETURN_STATUS
Respond (VOID *Context, UINT32 Offset, UINT8 Width, UINT32 *Result)
{
  *Result = Reply;
  return RETURN_SUCCESS;
}

static void DelayUs (VOID *Context, UINT32 Us) {}

#define nitems ARRAY_SIZE
#define DELAY(x) ((void)0)
#define RGE_WRITE_4(sc, port, val) Record(NULL, port, 4, val)
#define RGE_READ_4(sc, port) Reply
#include "OpenBsd.h"

static void
Reference (struct rge_softc *sc, int First)
{
  UINT16 reg;
  sc->rge_type = First ? MAC_R26_1 : MAC_R26_2;
  sc->rge_macp = sc->mac;
  sc->rge_phyp = sc->phy;
  if (First) {
    sc->rge_nmac = ARRAY_SIZE (rtl8126_1_mac_bps);
    sc->rge_nphy = ARRAY_SIZE (mac_r26_1_mcu);
    memcpy (sc->mac, rtl8126_1_mac_bps, sizeof (rtl8126_1_mac_bps));
    memcpy (sc->phy, mac_r26_1_mcu, sizeof (mac_r26_1_mcu));
  } else {
    sc->rge_nmac = ARRAY_SIZE (rtl8126_2_mac_bps);
    sc->rge_nphy = ARRAY_SIZE (mac_r26_2_mcu);
    memcpy (sc->mac, rtl8126_2_mac_bps, sizeof (rtl8126_2_mac_bps));
    memcpy (sc->phy, mac_r26_2_mcu, sizeof (mac_r26_2_mcu));
  }
#include "Setup.h"
  if (First) {
    rge_phy_config_mac_r26_1 (sc);
  } else {
    rge_phy_config_mac_r26_2 (sc);
  }
}

static void
Prepare (int Fill, int Warm, int First)
{
  Index = 0;
  memset (Mac, Fill, sizeof (Mac));
  memset (Phy, Fill, sizeof (Phy));
  memset (Ram, 0, sizeof (Ram));
  if (Warm) {
    UINT16 Last = First ? ARRAY_SIZE (Mac1) : ARRAY_SIZE (Mac2);
    for (int I = 0; I < 4; I++) {
      Ram[2][252 + I] = (First ? Mac1 : Mac2)[Last - 4 + I].Value;
    }
    Phy[0xa438 / 2] = First ? 0x33 : 0x60;
  }
}

// Relative to rge, the driver omits one redundant page-0 select
// (immediately after another page-0 select) and explicitly verifies
// both new version stamps. Require exactly these differences on upload.
static void
Expected (int First, int Warm)
{
  UINT64 Commit = 0xb8d21c0000ULL | (First ? 0x0033 : 0x0060);
  UINT32 N = 0, Stamps = 0;
  assert (Index + 6 < ARRAY_SIZE (Target));
  for (UINT32 I = 0; I < Index; I++) {
    if (!Warm && I == 26) {
      assert (Commands[I] == 0xb072230000ULL && (Commands[I + 1] & 3) == 0);
      assert (Commands[I] == Commands[I - 2] && Commands[I + 1] == Commands[I - 1]);
      I++;
      continue;
    }
    Target[N++] = Commands[I];
    if (I >= 3 && (Commands[I] >> 16) == 0xb0fcfcULL && (Commands[I - 3] >> 16) == 0xb0fcffULL) {
      for (UINT32 J = 0; J < 4; J++) {
        Target[N++] = 0xb07cfc0000ULL + (J << 16);
      }
      Stamps++;
    }
    if (I > 0 && Commands[I] == Commit && Commands[I - 1] == 0xb8d21b801eULL) {
      Target[N++] = 0xb8d21b801eULL;
      Target[N++] = 0xb8521c0000ULL;
      Stamps++;
    }
  }
  assert (Stamps == (Warm ? 0 : 2));
  Index = N;
}

int
main (void)
{
  RGE_HW Hw = { NULL, Respond, Record, DelayUs, 0 };
  struct rge_softc Sc = { 0 };
  for (int First = 0; First <= 1; First++) {
    for (int Warm = 0; Warm <= 1; Warm++) {
      for (int Fill = 0; Fill <= 255; Fill += 255) {
        RGE_IO Io = Begin (&Hw);
        Prepare (Fill, Warm, First);
        Reference (&Sc, First);
        Expected (First, Warm);
        UINT32 Count = Index;

        Prepare (Fill, Warm, First);
        MacCode (&Io, First);
        PhyTune (&Io, First);
        assert (Io.Status == RETURN_SUCCESS);
        for (UINT32 I = 0; I < Index || I < Count; I++) {
          if (I >= Index || I >= Count || Commands[I] != Target[I]) {
            fprintf (stderr, "mismatch at %u of %u/%u: %llx expected %llx\n",
                     I, Index, Count, (unsigned long long)Commands[I], (unsigned long long)Target[I]);
            return 1;
          }
        }
        printf ("RTL8126-%d warm=%d fill=%02x: %u matching commands\n", First ? 1 : 2, Warm, Fill, Count);
      }
    }
  }
  return 0;
}
