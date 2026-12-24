/* SPDX-License-Identifier: BSD-3-Clause */
#include <cix_uart.h>
#include <platform_def.h>
#include <sky1_trace.h>

/* Do not call printf or acquire a console lock inside the AMU callback.
 * A poll budget bounds responding MMIO, not a stalled bus transaction.
 */
static bool send_byte(uintptr_t base, unsigned int byte, unsigned int *left)
{
	while (*left != 0U) {
		--*left;
		if ((mmio_read_32(base + UARTFR) & CIX_UARTFR_TXFF) == 0U) {
			mmio_write_32(base + UARTDR, byte);
			return true;
		}
	}
	return false;
}

#if defined(SKY1_PPU_TRACE_CORE)
/* One budget for the entire fixed-length record. No flush, configuration
 * changes or retry. Partial or interleaved records are unusable.
 */
void sky1_trace_ppu(unsigned int tag, uint32_t sample, uint32_t policy,
		    uint32_t status)
{
	const uintptr_t base = PLAT_CIX_RUN_UART_BASE;
	const uint32_t words[] = { sample, policy, status };
	unsigned int left = 65536U;

	if (!send_byte(base, '^', &left) || !send_byte(base, 'P', &left) ||
	    !send_byte(base, tag, &left)) {
		return;
	}
	for (unsigned int i = 0U; i < 3U; ++i) {
		for (unsigned int shift = 32U; shift != 0U; shift -= 4U) {
			unsigned int n = (words[i] >> (shift - 4U)) & 15U;

			if (!send_byte(base, "0123456789ABCDEF"[n], &left)) {
				return;
			}
		}
	}
	(void)send_byte(base, '.', &left);
}
#endif

#if defined(SKY1_SUSPEND_TRACE)
/* The existing runtime NOTICE and flush can follow a breadcrumb with a
 * full FIFO. Bound those normal console callbacks in the trace BL31 too.
 * Leave the crash console (which cannot assume a C stack) alone.
 */
int sky1_trace_putc(int c, uintptr_t base)
{
	unsigned int left = 4096U;

	if ((c == '\n') && !send_byte(base, '\r', &left)) {
		return -1;
	}
	return send_byte(base, (unsigned int)c, &left) ? c : -1;
}

/* Fixed-width uppercase hex. M +/- means group 1 present/absent,
 * followed by the two pre-clear enable masks and implemented AUX mask.
 * R =/! means post-restore enables agree/disagree with saved masks.
 * The dot terminates a complete sample. A partial sample is unknown.
 */
void sky1_trace_masks(unsigned int tag, unsigned int flag, uint16_t g0,
		      uint16_t g1, uint16_t aux)
{
	const uintptr_t base = PLAT_CIX_RUN_UART_BASE;
	const uint16_t fields[] = { g0, g1, aux };
	unsigned int left = 65536U;
	unsigned int count = (tag == 'M') ? 3U : 2U;

	if (!send_byte(base, '^', &left) || !send_byte(base, tag, &left) ||
	    !send_byte(base, flag, &left)) {
		return;
	}
	for (unsigned int i = 0; i < count; ++i) {
		for (unsigned int shift = 16U; shift != 0U; shift -= 4U) {
			unsigned int n = (fields[i] >> (shift - 4U)) & 15U;

			if (!send_byte(base, "0123456789ABCDEF"[n], &left)) {
				return;
			}
		}
	}
	if (send_byte(base, '.', &left)) {
		sky1_trace_drain(base);
	}
}
#endif
