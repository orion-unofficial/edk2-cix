/* SPDX-License-Identifier: BSD-3-Clause */
#include <arch.h>
#include <asm_macros.S>
#include <cix_uart.h>
#include <platform_def.h>

/*
 * Private EL3 breadcrumbs. Sky1 linear PE number is Aff1. Only the
 * SYSTEM_SUSPEND CPU arms its byte. Don't touch the UART on the early
 * warm path: defer W until the runtime console is up. No shared lock,
 * timer, external scratch area or pointers into another world's memory.
 */
	.section .bss.sky1_suspend, "aw", %nobits
trace_state:
	.space PLATFORM_CORE_COUNT

	.macro slot
	mrs	x1, mpidr_el1
	ubfx	x1, x1, #8, #8
	adrp	x2, trace_state
	add	x2, x2, :lo12:trace_state
	add	x1, x2, x1
	.endm

	.globl sky1_trace_arm
func sky1_trace_arm
	slot
	mov	w2, #1
	strb	w2, [x1]
	mov	w0, #'S'
	b	emit
endfunc sky1_trace_arm

	.globl sky1_trace_warm
func sky1_trace_warm
	slot
	ldrb	w2, [x1]
	cmp	w2, #1
	b.ne	1f
	mov	w2, #2
	strb	w2, [x1]
1:	ret
endfunc sky1_trace_warm

	.globl sky1_trace_mark
func sky1_trace_mark
	slot
	ldrb	w2, [x1]
	cmp	w2, #2
	b.ne	1f
	cmp	w0, #'N'
	b.ne	emit
	mov	w2, #3
	strb	w2, [x1]
	b	emit
1:	ret
endfunc sky1_trace_mark

	/* No stack access here: SP_EL3 points to a cpu_context. Called
	 * after SCR restore, before restore_gp_pmcr_pauth_regs. Never
	 * attribute an intermediate secure-world entry to the NS return.
	 */
	.globl sky1_trace_exit
func sky1_trace_exit
	slot
	ldrb	w2, [x1]
	cmp	w2, #3
	b.ne	1f
	strb	wzr, [x1]
	mrs	x2, scr_el3
	tbz	x2, #0, 1f
	mov	w0, #'E'
	b	emit
1:	ret
endfunc sky1_trace_exit

	/* Same PL011 and access width as console_cix_uart_core_putc.
	 * Bound FIFO polling even if a byte has to be dropped. */
func emit
	mov_imm	x1, PLAT_CIX_RUN_UART_BASE
	mov	w2, #4096
	mov	w3, #'^'
1:	ldr	w4, [x1, #UARTFR]
	tbz	w4, #CIX_UARTFR_TXFF_BIT, 2f
	subs	w2, w2, #1
	b.ne	1b
	ret
2:	str	w3, [x1, #UARTDR]
	cbz	w0, 3f
	mov	w3, w0
	mov	w0, wzr
	b	1b
3:	ret
endfunc emit
