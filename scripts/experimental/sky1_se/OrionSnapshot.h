/** @file
  Isolated AP consumer of the experimental SE register reply. No MMIO or IRQ access.
  SPDX-License-Identifier: BSD-2-Clause-Patent
**/
#pragma once

#include <stddef.h>
#include <stdint.h>

typedef enum {
  OrionUnknown, OrionDisabled, OrionColdPrimed, OrionPrimeFailed
} ORION_COLD_STATE;

typedef struct {
  uint32_t InlineSeen, LinkSeen, LastGroup, Reports;
} ORION_IRQ_RECORD;

typedef struct {
  ORION_COLD_STATE Cold;
  uint32_t LinkRequested;
  ORION_IRQ_RECORD Channel[4];  // Cumulative groups, never counts of corrected errors.
} ORION_OBSERVATION;

// The caller serialises access. One zero-initialised session per cold boot.
// Invalidate before sleep, reset, ownership loss or transport discontinuity.
// The transport must stop by Deadline and return a private coherent copy.
// It cannot acknowledge DDR status or automatically retry a request.
typedef struct {
  void *Context;
  uint64_t (*Now)(void *);
  size_t (*Exchange)(void *, const uint8_t Request[28], uint8_t Reply[124], uint64_t Deadline);
} ORION_TRANSPORT;

typedef struct {
  uint8_t Tag[16], Boot[16], Previous[16];
  uint32_t Total, Aggregate, Flags, Inline;
  uint64_t LastTime;
  int Ready, Busy, Invalid, Failed;
  ORION_OBSERVATION Record;
} ORION_READER;

// Measured is the exact SE binary SHA-256. Boot is derived independently
// from this boot's BL33 entropy. Neither may be taken from the reply.
int OrionOpen(ORION_READER *Reader, const uint8_t Measured[32], const uint8_t Boot[16],
              const uint8_t *Cdob, size_t Size, uint32_t FittedGiB);
void OrionInvalidateReader(ORION_READER *Reader);

// Provide a fresh random nonce on each call. On any failure the reader is
// permanently invalidated and no previous observation remains available.
ORION_COLD_STATE OrionRead(ORION_READER *Reader, const ORION_TRANSPORT *Transport,
                           const uint8_t Nonce[16], uint64_t Deadline);
