/** @file
  Private Sky1 lab adapter. No device discovery, physical mapping or IRQ takeover.
  SPDX-License-Identifier: BSD-2-Clause-Patent
**/
#pragma once
#include "OrionSnapshot.h"

// Parsed by the resource owner from DSMC and resolved tx4 provider.
// Pin this immutable binding for the provider lifetime and verify it under lease.
typedef struct {
  const char *ClientHid, *Compatible, *Name, *ProviderHid;
  uint32_t ClientUid, ClientSta, ProviderUid, ProviderSta, Direction, Cells, Index;
  uint64_t Base, Size;
} ORION_ROUTE;

typedef struct {
  void *Context;
  uint64_t (*Now)(void *);
  const ORION_ROUTE *Route;
  // Claim the entire clocked block exclusively, including TX IRQ handling.
  // Return its Device mapping at byte zero, never an ordinary memory alias.
  // A failed claim leaves no ownership. The provider handles its own IRQ.
  volatile uint32_t *(*Claim)(void *, uint64_t Deadline, const ORION_ROUTE *Expected);
  // Cold epoch must have been bound when opening the reader and permanently
  // expire before suspend, reset, ownership loss or provider discontinuity.
  int (*Current)(void *, uint64_t Epoch);
  int (*Pause)(void *, uint64_t Deadline);
  // Drain the associated TX acknowledgement before permitting reuse.
  // On uncertainty quarantine the block and return failure. Never force idle.
  int (*Finish)(void *, int Quarantine, uint64_t Deadline);
} ORION_PROVIDER;

// The validated wire frame already carries version, length, challenge,
// source and cold-boot identity. Keep any trusted digest and nonce apart
// from a reserved copy. The caller serialises access and publication.
typedef struct {
  uint8_t Bytes[124];
} ORION_BOOT_FRAME;

ORION_COLD_STATE OrionQueryAp(ORION_READER *Reader, const ORION_PROVIDER *Provider,
                              uint64_t Epoch, const uint8_t Nonce[16], uint64_t Deadline,
                              ORION_BOOT_FRAME *OptionalColdCopy);

// First observation only. TrustedDigest is a separate early AP measurement
// of the entire immutable copy. Reader, Nonce and ColdEpoch are independently
// established by the trusted caller for this cold boot, never from the copy.
ORION_COLD_STATE OrionImportBoot(ORION_READER *Reader, const uint8_t *Record, size_t Size,
                                 const uint8_t TrustedDigest[32], ORION_SHA256 Hash,
                                 const uint8_t Nonce[16], uint64_t ColdEpoch, uint64_t CurrentEpoch);
