/*
 * Copyright (c) 2021-2022, Arm Limited. All rights reserved.
 *
 * SPDX-License-Identifier: BSD-3-Clause
 */

#include <arch.h>
#include <asm_macros.S>
#include <common/bl_common.h>
#include <cortex_hunter.h>
#include <cpu_macros.S>
#include <plat_macros.S>
#include "wa_cve_2022_23960_bhb_vector.S"
#include "sky1_dsu_errata.S"

#if DSU_PMU_SECURITY_ACCESS_ENABLE
#include "dsu_def.h"
#endif

/* Hardware handled coherency */
#if HW_ASSISTED_COHERENCY == 0
#error "Cortex Hunter must be compiled with HW_ASSISTED_COHERENCY enabled"
#endif

/* 64-bit only core */
#if CTX_INCLUDE_AARCH32_REGS == 1
#error "Cortex Hunter supports only AArch64. Compile with CTX_INCLUDE_AARCH32_REGS=0"
#endif

#if WORKAROUND_CVE_2022_23960
        wa_cve_2022_23960_bhb_vector_table CORTEX_HUNTER_BHB_LOOP_COUNT, cortex_hunter
#endif /* WORKAROUND_CVE_2022_23960 */

func check_errata_cve_2022_23960
#if WORKAROUND_CVE_2022_23960
	mov	x0, #ERRATA_APPLIES
#else
	mov	x0, #ERRATA_MISSING
#endif
	ret
endfunc check_errata_cve_2022_23960

func cortex_hunter_reset_func
	/* Cortex-A720 erratum 3456091 applies to r0p0 through r0p2. */
	mrs	x0, midr_el1
	tst	x0, #(0xf << 20)
	b.ne	1f
	and	x0, x0, #0xf
	cmp	x0, #2
	b.hi	1f
	msr	SSBS, xzr
	/* Use the upstream speculation barrier fallback for this TF-A base. */
	dsb	sy
	isb
	b	2f
1:
	msr	SSBS, xzr
2:
	/* Arm Cortex-A720 r0p0–r0p1 reset workarounds. */
	mrs	x3, midr_el1
	tst	x3, #(0xf << 20)
	b.ne	5f
	and	x3, x3, #0xf
	cmp	x3, #1
	b.hi	4f
	/* 2729604, 2792132, 2844092 and 2940794. */
	mrs	x0, S3_0_C15_C1_0
	orr	x0, x0, #(3 << 60)
#if ENABLE_SPE_FOR_LOWER_ELS
	/* 2926083 is needed only on a core that implements SPE. */
	mrs	x1, id_aa64dfr0_el1
	ubfx	x1, x1, #ID_AA64DFR0_PMS_SHIFT, #4
	cbz	x1, 3f
	orr	x0, x0, #(3 << 57)
3:
#endif
	msr	S3_0_C15_C1_0, x0
	mrs	x0, S3_0_C15_C1_1
	orr	x0, x0, #(1 << 26)
	orr	x0, x0, #(1 << 37)
	msr	S3_0_C15_C1_1, x0
	mrs	x0, S3_0_C15_C1_3
	orr	x0, x0, #(1 << 11)
	msr	S3_0_C15_C1_3, x0
4:
	/* 3711910 affects r0p0 through r0p2. */
	cmp	x3, #2
	b.hi	5f
	mov	x0, #5
	msr	S3_6_C15_C8_0, x0
	ldr	x0, =0xd503329f
	msr	S3_6_C15_C8_2, x0
	ldr	x0, =0xfffff3ff
	msr	S3_6_C15_C8_3, x0
	ldr	x0, =0x1004003f1
	msr	S3_6_C15_C8_1, x0
5:
	sky1_dsu_2900952

#if DSU_PMU_SECURITY_ACCESS_ENABLE
	mrs x0, actlr_el3
	orr x0, x0, #CLUSTER_DSU_MASKING
	msr actlr_el3, x0

	mrs x0, actlr_el2
	orr x0, x0, #CLUSTER_DSU_MASKING
	msr actlr_el2, x0
#endif

#if IMAGE_BL31 && WORKAROUND_CVE_2022_23960
	/*
	 * The Cortex Hunter generic vectors are overridden to apply errata
	 * mitigation on exception entry from lower ELs.
	 */
	adr	x0, wa_cve_vbar_cortex_hunter
	msr	vbar_el3, x0
#endif /* IMAGE_BL31 && WORKAROUND_CVE_2022_23960 */
	mrs x0, S3_0_C15_C3_3
	orr x0, x0, #(0x3 << 20)
	msr S3_0_C15_C3_3, x0
	isb
	ret
endfunc cortex_hunter_reset_func

	/* ----------------------------------------------------
	 * HW will do the cache maintenance while powering down
	 * ----------------------------------------------------
	 */
func cortex_hunter_core_pwr_dwn
	/* ---------------------------------------------------
	 * Enable CPU power down bit in power control register
	 * ---------------------------------------------------
	 */
	mrs	x0, CORTEX_HUNTER_CPUPWRCTLR_EL1
	orr	x0, x0, #CORTEX_HUNTER_CPUPWRCTLR_EL1_CORE_PWRDN_BIT
	msr	CORTEX_HUNTER_CPUPWRCTLR_EL1, x0
	isb
	ret
endfunc cortex_hunter_core_pwr_dwn

#if REPORT_ERRATA
/*
 * Errata printing function for Cortex Hunter. Must follow AAPCS.
 */
func cortex_hunter_errata_report
	stp	x8, x30, [sp, #-16]!

	bl	cpu_get_rev_var
	mov	x8, x0

	/*
	 * Report all errata. The revision-variant information is passed to
	 * checking functions of each errata.
	 */
	report_errata WORKAROUND_CVE_2022_23960, cortex_hunter, cve_2022_23960

	ldp	x8, x30, [sp], #16
	ret
endfunc cortex_hunter_errata_report
#endif

	/* ---------------------------------------------
	 * This function provides Cortex Hunter-specific
	 * register information for crash reporting.
	 * It needs to return with x6 pointing to
	 * a list of register names in ascii and
	 * x8 - x15 having values of registers to be
	 * reported.
	 * ---------------------------------------------
	 */
.section .rodata.cortex_hunter_regs, "aS"
cortex_hunter_regs:  /* The ascii list of register names to be reported */
	.asciz	"cpuectlr_el1", ""

func cortex_hunter_cpu_reg_dump
	adr	x6, cortex_hunter_regs
	mrs	x8, CORTEX_HUNTER_CPUECTLR_EL1
	ret
endfunc cortex_hunter_cpu_reg_dump

declare_cpu_ops cortex_hunter, CORTEX_HUNTER_MIDR, \
	cortex_hunter_reset_func, \
	cortex_hunter_core_pwr_dwn
