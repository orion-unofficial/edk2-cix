/*	$OpenBSD: if_rgereg.h,v 1.24 2026/12/16 00:50:15 kevlo Exp $	*/

/*
 * Copyright (c) 2019, 2020, 2025, 2026
 *	Kevin Lo <kevlo@openbsd.org>
 *
 * Permission to use, copy, modify, and distribute this software for any
 * purpose with or without fee is hereby granted, provided that the above
 * copyright notice and this permission notice appear in all copies.
 *
 * THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
 * WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
 * MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
 * ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
 * WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
 * ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
 * OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
 */

/** Experimental single-queue RTL8126 SNP hardware interface.
    Descriptor and register definitions adapted from OpenBSD if_rgereg.h,
    30a331d919e8138331d9365ba305c60c7953ade1. */
#pragma once

#include <Base.h>

#define RGE_R26_1     0x64900000U
#define RGE_R26_2     0x64a00000U
#define RGE_MMIO_END  0x604aU  // first byte beyond the last required register

// V2 TX (command at +0) and V2 RX (command at +12). The RX byte count
// includes the FCS. The controller wraps at EOR, not a count register.
#define RGE_ALIGN     256U
// Minimums from the maintained Realtek r8126 driver.
#define RGE_TX_COUNT  256U
#define RGE_RX_COUNT  256U
#define RGE_OWN       0x80000000U
#define RGE_EOR       0x40000000U
#define RGE_FS        0x20000000U
#define RGE_LS        0x10000000U
#define RGE_TXERR     0x00800000U
#define RGE_RXERR     0x00400000U
#define RGE_RX_LEN    0x00003fffU

// Width is in bytes. Callbacks operate exclusively on the controller's BAR2.
// The caller serializes access, including read/modify/write and OCP sequences.
typedef struct {
  VOID           *Context;
  RETURN_STATUS  (*Read)(VOID *Context, UINT32 Offset, UINT8 Width, UINT32 *Value);
  RETURN_STATUS  (*Write)(VOID *Context, UINT32 Offset, UINT8 Width, UINT32 Value);
  VOID           (*Delay)(VOID *Context, UINT32 Microseconds);
  UINT32         Revision;
} RGE_HW;

RETURN_STATUS RgeProbe (RGE_HW *Hw, UINT8 Mac[6]);
// Keep PCI bus mastering clear throughout Init. Enable and verify it
// before Start, then select the requested receive filters.
RETURN_STATUS RgeInit (RGE_HW *Hw, UINT64 Tx, UINT64 Rx, CONST UINT8 Mac[6]);
RETURN_STATUS RgeStart (RGE_HW *Hw);
RETURN_STATUS RgeFilters (RGE_HW *Hw, BOOLEAN Unicast, BOOLEAN Broadcast, BOOLEAN AllMulticast);
RETURN_STATUS RgeLink (RGE_HW *Hw, BOOLEAN *Up);
RETURN_STATUS RgeKick (RGE_HW *Hw);

// After *any* RgeInit attempt, require a successful RgeStop and verified
// bus-master disable before unmapping or repurposing rings and buffers.
RETURN_STATUS RgeStop (RGE_HW *Hw);
