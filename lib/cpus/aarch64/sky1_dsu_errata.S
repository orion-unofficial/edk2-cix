/*
 * Copyright (c) 2019-2025, Arm Limited and Contributors. All rights reserved.
 * SPDX-License-Identifier: BSD-3-Clause
 */

#include <dsu_def.h>

/* Arm DSU-120 2900952 applies to DSU r2p0 if REVIDR bit 1 is clear. */
.macro sky1_dsu_2900952
	mrs	x0, CLUSTERIDR_EL1
	and	x0, x0, #0xff
	cmp	x0, #0x20
	b.ne	1f
	mrs	x0, S3_0_C15_C3_2
	tbnz	x0, #1, 1f
	mrs	x0, CLUSTERACTLR_EL1
	orr	x0, x0, #(3 << 20)
	orr	x0, x0, #(1 << 8)
	msr	CLUSTERACTLR_EL1, x0
1:
.endm
