/* SPDX-License-Identifier: BSD-2-Clause */
/*
 * Copyright (c) 2026, Qualcomm Technologies, Inc. and/or its subsidiaries.
 */

#ifndef __KERNEL_REE_FS_TA_H
#define __KERNEL_REE_FS_TA_H

#include <tee_api_types.h>

struct shdr_bootstrap_ta;

TEE_Result ree_fs_check_update_ta_version(struct shdr_bootstrap_ta *hdr);

#endif /*__KERNEL_REE_FS_TA_H*/
