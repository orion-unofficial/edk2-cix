## @file
# Ext4 DSC include file for Platform DSC
#
# SPDX-FileCopyrightText: Copyright (c) 2022 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: BSD-2-Clause-Patent
#
##

[Defines]
!include Features/Ext4Pkg/Ext4Defines.dsc.inc

[LibraryClasses]
!if $(EXT4_ENABLE) == TRUE
  Ucs2Utf8Lib|RedfishPkg/Library/BaseUcs2Utf8Lib/BaseUcs2Utf8Lib.inf
!endif

[Components.common]
!include Features/Ext4Pkg/Ext4Components.dsc.inc
