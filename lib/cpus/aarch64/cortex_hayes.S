/*
 * Copyright (c) 2021, Arm Limited. All rights reserved.
 *
 * SPDX-License-Identifier: BSD-3-Clause
 */

#include <arch.h>
#include <asm_macros.S>
#include <common/bl_common.h>
#include <cortex_hayes.h>
#include <cpu_macros.S>
#include <plat_macros.S>
#include "sky1_dsu_errata.S"

#if DSU_PMU_SECURITY_ACCESS_ENABLE
#include "dsu_def.h"
#endif

/* Hardware handled coherency */
#if HW_ASSISTED_COHERENCY == 0
#error "Cortex Hayes must be compiled with HW_ASSISTED_COHERENCY enabled"
#endif

/* 64-bit only core */
#if CTX_INCLUDE_AARCH32_REGS == 1
#error "Cortex Hayes supports only AArch64. Compile with CTX_INCLUDE_AARCH32_REGS=0"
#endif

	/* ----------------------------------------------------
	 * HW will do the cache maintenance while powering down
	 * ----------------------------------------------------
	 */
func cortex_hayes_core_pwr_dwn
	/* ---------------------------------------------------
	 * Enable CPU power down bit in power control register
	 * ---------------------------------------------------
	 */
	mrs	x0, CORTEX_HAYES_CPUPWRCTLR_EL1
	orr	x0, x0, #CORTEX_HAYES_CPUPWRCTLR_EL1_CORE_PWRDN_BIT
	msr	CORTEX_HAYES_CPUPWRCTLR_EL1, x0
	isb
	ret
endfunc cortex_hayes_core_pwr_dwn

	/*
	 * Errata printing function for Cortex Hayes. Must follow AAPCS.
	 */
#if REPORT_ERRATA
func cortex_hayes_errata_report
	ret
endfunc cortex_hayes_errata_report
#endif

func cortex_hayes_reset_func
	/* Disable speculative loads */
	msr	SSBS, xzr

	mrs	x3, midr_el1
	tst	x3, #(0xf << 20)
	b.ne	4f
	and	x3, x3, #0xf
	cmp	x3, #4
	b.hi	4f
	/* 3631357 and 3685825 affect r0p0 through r0p4. */
	mrs	x0, S3_0_C15_C1_0
	orr	x0, x0, #(1 << 27)
	orr	x0, x0, #(1 << 9)
	cmp	x3, #1
	b.hi	3f
	/* 2630792 and 2858100 affect r0p0 and r0p1. */
	orr	x0, x0, #(1 << 38)
	orr	x0, x0, #(1 << 29)
	cbnz	x3, 3f
	/* 2677201 applies only to r0p0 with SCTLR_EL1.EPAN and TCF set. */
	mrs	x1, sctlr_el1
	tbz	x1, #42, 3f
	ubfx	x1, x1, #40, #2
	cbz	x1, 3f
	orr	x0, x0, #(1 << 10)
	msr	S3_0_C15_C1_0, x0
	msr	S3_6_C15_C4_0, xzr
	ldr	x1, =0x08500000
	msr	S3_6_C15_C4_2, x1
	ldr	x1, =0x000000081f700000
	msr	S3_6_C15_C4_3, x1
	ldr	x1, =0x00c003f1
	msr	S3_6_C15_C4_1, x1
	b	4f
3:
	msr	S3_0_C15_C1_0, x0
4:
	sky1_dsu_2900952

#if DSU_PMU_SECURITY_ACCESS_ENABLE
	mrs x0, actlr_el3
	orr x0, x0, #CLUSTER_DSU_MASKING
	msr actlr_el3, x0

	mrs x0, actlr_el2
	orr x0, x0, #CLUSTER_DSU_MASKING
	msr actlr_el2, x0
#endif
	isb
	ret
endfunc cortex_hayes_reset_func

	/* ---------------------------------------------
	 * This function provides Cortex Hayes specific
	 * register information for crash reporting.
	 * It needs to return with x6 pointing to
	 * a list of register names in ascii and
	 * x8 - x15 having values of registers to be
	 * reported.
	 * ---------------------------------------------
	 */
.section .rodata.cortex_hayes_regs, "aS"
cortex_hayes_regs:  /* The ascii list of register names to be reported */
	.asciz	"cpuectlr_el1", ""

func cortex_hayes_cpu_reg_dump
	adr	x6, cortex_hayes_regs
	mrs	x8, CORTEX_HAYES_CPUECTLR_EL1
	ret
endfunc cortex_hayes_cpu_reg_dump

declare_cpu_ops cortex_hayes, CORTEX_HAYES_MIDR, \
	cortex_hayes_reset_func, \
	cortex_hayes_core_pwr_dwn
