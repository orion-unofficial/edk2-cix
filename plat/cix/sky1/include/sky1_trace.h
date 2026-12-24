/* SPDX-License-Identifier: BSD-3-Clause */
#ifndef SKY1_TRACE_H
#define SKY1_TRACE_H
#include <stdbool.h>
#include <stdint.h>

bool sky1_trace_active(void);
void sky1_trace_drain(uintptr_t base);
int sky1_trace_putc(int c, uintptr_t base);
void sky1_trace_masks(unsigned int tag, unsigned int flag, uint16_t g0,
		      uint16_t g1, uint16_t aux);
void sky1_trace_ppu(unsigned int tag, uint32_t sample, uint32_t policy,
		    uint32_t status);
void sky1_trace_arm(void);
void sky1_trace_mark(unsigned int stage);
#endif
