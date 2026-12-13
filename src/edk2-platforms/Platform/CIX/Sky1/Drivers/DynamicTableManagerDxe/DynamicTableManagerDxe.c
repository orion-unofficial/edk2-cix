/** @file
  Dynamic Table Manager Dxe

  Copyright 2024 Cix Technology Group Co., Ltd. All Rights Reserved.
  Copyright (c) 2017 - 2019, ARM Limited. All rights reserved.

  SPDX-License-Identifier: BSD-2-Clause-Patent

**/

#include <Pi/PiFirmwareFile.h>
#include <Library/BaseMemoryLib.h>
#include <Library/DebugLib.h>
#include <Library/DxeServicesLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/PcdLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Protocol/AcpiSystemDescriptionTable.h>
#include <Protocol/AcpiTable.h>

// Module specific include files.
#include <AcpiTableGenerator.h>
#include <ConfigurationManagerObject.h>
#include <ConfigurationManagerHelper.h>
#include <DeviceTreeTableGenerator.h>
#include <Library/TableHelperLib.h>
#include <Protocol/ConfigurationManagerProtocol.h>
#include <Protocol/DynamicTableFactoryProtocol.h>
#include <SmbiosTableGenerator.h>

/** This macro expands to a function that retrieves the ACPI Table
    List from the Configuration Manager.
*/
GET_OBJECT_LIST (
  EObjNameSpaceStandard,
  EStdObjAcpiTableList,
  CM_STD_OBJ_ACPI_TABLE_INFO
  )

#if FixedPcdGetBool (PcdCustomFirmwareFixesEnable)
// AcpiMpamTables.inf is a separate freeform file, outside the SoC table set.
STATIC CONST EFI_GUID  mSky1MpamFile = {
  0x427a981e, 0xc9da, 0x4e89, { 0xa1, 0x83, 0xc7, 0x3f, 0x16, 0xee, 0xb2, 0xf3 }
};

// DEN0065 revision 2, one MMIO MSC and one processor-cache resource.
// This fixed layout also covers EDK2 releases predating IndustryStandard/Mpam.h.
#pragma pack(1)
typedef struct {
  EFI_ACPI_DESCRIPTION_HEADER    Header;
  UINT16                         MscLength;
  UINT8                          InterfaceType;
  UINT8                          Reserved;
  UINT32                         MscId;
  UINT64                         BaseAddress;
  UINT32                         MmioSize;
  UINT8                          InterruptsAndLinkedDevice[48];
  UINT32                         NumResources;
  UINT32                         ResourceId;
  UINT8                          RisIndex;
  UINT16                         ResourceReserved;
  UINT8                          LocatorType;
  UINT64                         CacheReference;
  UINT32                         LocatorReserved;
  UINT32                         NumFunctionalDependencies;
} SKY1_DSU_MPAM;
#pragma pack()

STATIC
EFI_STATUS
InstallSky1Mpam (
  IN EFI_ACPI_TABLE_PROTOCOL  *AcpiTableProtocol
  )
{
  EFI_STATUS     Status;
  SKY1_DSU_MPAM  *Table;
  UINTN          Size;
  UINTN          Key;

  Status = GetSectionFromFv (&mSky1MpamFile, EFI_SECTION_RAW, 0, (VOID **)&Table, &Size);
  if (EFI_ERROR (Status)) {
    return Status;
  }

  // GenFw may pad the section. Only install the declared DSU-120 table.
  Status = EFI_COMPROMISED_DATA;
  if ((Size >= sizeof (*Table)) &&
      (Table->Header.Signature == SIGNATURE_32 ('M', 'P', 'A', 'M')) &&
      (Table->Header.Revision == 2) && (Table->Header.Length == sizeof (*Table)) &&
      (Table->MscLength == sizeof (*Table) - sizeof (Table->Header)) &&
      (Table->InterfaceType == 0) && (Table->Reserved == 0) && (Table->MscId == 1) &&
      (Table->BaseAddress == 0x0F010000ULL) && (Table->MmioSize == 0x10000) &&
      IsZeroBuffer (Table->InterruptsAndLinkedDevice, sizeof (Table->InterruptsAndLinkedDevice)) &&
      (Table->NumResources == 1) && (Table->ResourceId == 1) && (Table->RisIndex == 0) &&
      (Table->ResourceReserved == 0) && (Table->LocatorType == 0) &&
      (Table->CacheReference == 1) && (Table->LocatorReserved == 0) &&
      (Table->NumFunctionalDependencies == 0))
  {
    Status = AcpiTableProtocol->InstallAcpiTable (AcpiTableProtocol, Table, Table->Header.Length, &Key);
  }

  FreePool (Table);
  return Status;
}

#endif

/** A helper function to build and install a single ACPI table.

  This is a helper function that invokes the Table generator interface
  for building an ACPI table. It uses the AcpiTableProtocol to install the
  table, then frees the resources allocated for generating it.

  @param [in]  TableFactoryProtocol Pointer to the Table Factory Protocol
                                    interface.
  @param [in]  CfgMgrProtocol       Pointer to the Configuration Manager
                                    Protocol Interface.
  @param [in]  Generator            Pointer to the AcpiTable generator.
  @param [in]  AcpiTableProtocol    Pointer to the AcpiTable protocol.
  @param [in]  AcpiTableInfo        Pointer to the ACPI table Info.

  @retval EFI_SUCCESS           Success.
  @retval EFI_INVALID_PARAMETER A parameter is invalid.
  @retval EFI_NOT_FOUND         Required object is not found.
  @retval EFI_BAD_BUFFER_SIZE   Size returned by the Configuration Manager
                                is less than the Object size for the
                                requested object.
**/
STATIC
EFI_STATUS
EFIAPI
BuildAndInstallSingleAcpiTable (
  IN CONST EDKII_DYNAMIC_TABLE_FACTORY_PROTOCOL  *CONST  TableFactoryProtocol,
  IN CONST EDKII_CONFIGURATION_MANAGER_PROTOCOL  *CONST  CfgMgrProtocol,
  IN CONST ACPI_TABLE_GENERATOR                  *CONST  Generator,
  IN       EFI_ACPI_TABLE_PROTOCOL                       *AcpiTableProtocol,
  IN CONST CM_STD_OBJ_ACPI_TABLE_INFO            *CONST  AcpiTableInfo
  )
{
  EFI_STATUS                   Status;
  EFI_STATUS                   Status1;
  EFI_ACPI_DESCRIPTION_HEADER  *AcpiTable;
  UINTN                        TableHandle;

  AcpiTable = NULL;
  Status    = Generator->BuildAcpiTable (
                           Generator,
                           AcpiTableInfo,
                           CfgMgrProtocol,
                           &AcpiTable
                           );
  if (EFI_ERROR (Status)) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: Failed to Build Table." \
       " TableGeneratorId = 0x%x. Status = %r\n",
       AcpiTableInfo->TableGeneratorId,
       Status
      )
      );
    // Free any allocated resources.
    goto exit_handler;
  }

  if (AcpiTable == NULL) {
    Status = EFI_NOT_FOUND;
    goto exit_handler;
  }

  // Dump ACPI Table Header
  DUMP_ACPI_TABLE_HEADER (AcpiTable);

  // Install ACPI table
  Status = AcpiTableProtocol->InstallAcpiTable (
                                AcpiTableProtocol,
                                AcpiTable,
                                AcpiTable->Length,
                                &TableHandle
                                );
  if (EFI_ERROR (Status)) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: Failed to Install ACPI Table. Status = %r\n",
       Status
      )
      );
    // Free any allocated resources.
    goto exit_handler;
  }

  DEBUG (
    (
     DEBUG_INFO,
     "INFO: ACPI Table installed. Status = %r\n",
     Status
    )
    );

#if FixedPcdGetBool (PcdCustomFirmwareFixesEnable)
  // Publish the cache locator only after its revision-3 PPTT was installed.
  if (AcpiTableInfo->TableGeneratorId == CREATE_STD_ACPI_TABLE_GEN_ID (EStdAcpiTableIdPptt)) {
    if ((AcpiTable->Signature != EFI_ACPI_6_4_PROCESSOR_PROPERTIES_TOPOLOGY_TABLE_STRUCTURE_SIGNATURE) ||
        (AcpiTable->Revision != EFI_ACPI_6_4_PROCESSOR_PROPERTIES_TOPOLOGY_TABLE_REVISION))
    {
      Status = EFI_UNSUPPORTED;
    } else {
      Status = InstallSky1Mpam (AcpiTableProtocol);
    }

    DEBUG ((DEBUG_INFO, "PPTT: DSU MPAM installation: %r\n", Status));
  }
#endif

exit_handler:
  // Free any resources allocated for generating the tables.
  if ((AcpiTable != NULL) && (Generator->FreeTableResources != NULL)) {
    Status1 = Generator->FreeTableResources (
                           Generator,
                           AcpiTableInfo,
                           CfgMgrProtocol,
                           &AcpiTable
                           );
    if (EFI_ERROR (Status1)) {
      DEBUG (
        (
         DEBUG_ERROR,
         "ERROR: Failed to Free Table Resources." \
         "TableGeneratorId = 0x%x. Status = %r\n",
         AcpiTableInfo->TableGeneratorId,
         Status1
        )
        );
    }

    // Return the first error status in case of failure
    if (!EFI_ERROR (Status)) {
      Status = Status1;
    }
  }

  return Status;
}

/** A helper function to build and install multiple ACPI tables.

  This is a helper function that invokes the Table generator interface
  for building an ACPI table. It uses the AcpiTableProtocol to install the
  table, then frees the resources allocated for generating it.

  @param [in]  TableFactoryProtocol Pointer to the Table Factory Protocol
                                    interface.
  @param [in]  CfgMgrProtocol       Pointer to the Configuration Manager
                                    Protocol Interface.
  @param [in]  Generator            Pointer to the AcpiTable generator.
  @param [in]  AcpiTableProtocol    Pointer to the AcpiTable protocol.
  @param [in]  AcpiTableInfo        Pointer to the ACPI table Info.

  @retval EFI_SUCCESS           Success.
  @retval EFI_INVALID_PARAMETER A parameter is invalid.
  @retval EFI_NOT_FOUND         Required object is not found.
  @retval EFI_BAD_BUFFER_SIZE   Size returned by the Configuration Manager
                                is less than the Object size for the
                                requested object.
**/
STATIC
EFI_STATUS
EFIAPI
BuildAndInstallMultipleAcpiTable (
  IN CONST EDKII_DYNAMIC_TABLE_FACTORY_PROTOCOL  *CONST  TableFactoryProtocol,
  IN CONST EDKII_CONFIGURATION_MANAGER_PROTOCOL  *CONST  CfgMgrProtocol,
  IN CONST ACPI_TABLE_GENERATOR                  *CONST  Generator,
  IN       EFI_ACPI_TABLE_PROTOCOL                       *AcpiTableProtocol,
  IN CONST CM_STD_OBJ_ACPI_TABLE_INFO            *CONST  AcpiTableInfo
  )
{
  EFI_STATUS                   Status;
  EFI_STATUS                   Status1;
  EFI_ACPI_DESCRIPTION_HEADER  **AcpiTable;
  UINTN                        TableCount;
  UINTN                        TableHandle;
  UINTN                        Index;

  AcpiTable  = NULL;
  TableCount = 0;
  Status     = Generator->BuildAcpiTableEx (
                            Generator,
                            AcpiTableInfo,
                            CfgMgrProtocol,
                            &AcpiTable,
                            &TableCount
                            );
  if (EFI_ERROR (Status)) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: Failed to Build Table." \
       " TableGeneratorId = 0x%x. Status = %r\n",
       AcpiTableInfo->TableGeneratorId,
       Status
      )
      );
    // Free any allocated resources.
    goto exit_handler;
  }

  if ((AcpiTable == NULL) || (TableCount == 0)) {
    Status = EFI_NOT_FOUND;
    goto exit_handler;
  }

  for (Index = 0; Index < TableCount; Index++) {
    // Dump ACPI Table Header
    DUMP_ACPI_TABLE_HEADER (AcpiTable[Index]);
    // Install ACPI table
    Status = AcpiTableProtocol->InstallAcpiTable (
                                  AcpiTableProtocol,
                                  AcpiTable[Index],
                                  AcpiTable[Index]->Length,
                                  &TableHandle
                                  );
    if (EFI_ERROR (Status)) {
      DEBUG (
        (
         DEBUG_ERROR,
         "ERROR: Failed to Install ACPI Table. Status = %r\n",
         Status
        )
        );
      // Free any allocated resources.
      goto exit_handler;
    }

    DEBUG (
      (
       DEBUG_INFO,
       "INFO: ACPI Table installed. Status = %r\n",
       Status
      )
      );
  }

exit_handler:
  // Free any resources allocated for generating the tables.
  if (Generator->FreeTableResourcesEx != NULL) {
    Status1 = Generator->FreeTableResourcesEx (
                           Generator,
                           AcpiTableInfo,
                           CfgMgrProtocol,
                           &AcpiTable,
                           TableCount
                           );
    if (EFI_ERROR (Status1)) {
      DEBUG (
        (
         DEBUG_ERROR,
         "ERROR: Failed to Free Table Resources." \
         "TableGeneratorId = 0x%x. Status = %r\n",
         AcpiTableInfo->TableGeneratorId,
         Status1
        )
        );
    }

    // Return the first error status in case of failure
    if (!EFI_ERROR (Status)) {
      Status = Status1;
    }
  }

  return Status;
}

/** A helper function to invoke a Table generator

  This is a helper function that invokes the Table generator interface
  for building an ACPI table. It uses the AcpiTableProtocol to install the
  table, then frees the resources allocated for generating it.

  @param [in]  TableFactoryProtocol Pointer to the Table Factory Protocol
                                    interface.
  @param [in]  CfgMgrProtocol       Pointer to the Configuration Manager
                                    Protocol Interface.
  @param [in]  AcpiTableProtocol    Pointer to the AcpiTable protocol.
  @param [in]  AcpiTableInfo        Pointer to the ACPI table Info.

  @retval EFI_SUCCESS           Success.
  @retval EFI_INVALID_PARAMETER A parameter is invalid.
  @retval EFI_NOT_FOUND         Required object is not found.
  @retval EFI_BAD_BUFFER_SIZE   Size returned by the Configuration Manager
                                is less than the Object size for the
                                requested object.
**/
STATIC
EFI_STATUS
EFIAPI
BuildAndInstallAcpiTable (
  IN CONST EDKII_DYNAMIC_TABLE_FACTORY_PROTOCOL  *CONST  TableFactoryProtocol,
  IN CONST EDKII_CONFIGURATION_MANAGER_PROTOCOL  *CONST  CfgMgrProtocol,
  IN       EFI_ACPI_TABLE_PROTOCOL                       *AcpiTableProtocol,
  IN CONST CM_STD_OBJ_ACPI_TABLE_INFO            *CONST  AcpiTableInfo
  )
{
  EFI_STATUS                  Status;
  CONST ACPI_TABLE_GENERATOR  *Generator;

  ASSERT (TableFactoryProtocol != NULL);
  ASSERT (CfgMgrProtocol != NULL);
  ASSERT (AcpiTableProtocol != NULL);
  ASSERT (AcpiTableInfo != NULL);

  DEBUG (
    (
     DEBUG_INFO,
     "INFO: EStdObjAcpiTableList: Address = 0x%p," \
     " TableGeneratorId = 0x%x\n",
     AcpiTableInfo,
     AcpiTableInfo->TableGeneratorId
    )
    );

  Generator = NULL;
  Status    = TableFactoryProtocol->GetAcpiTableGenerator (
                                      TableFactoryProtocol,
                                      AcpiTableInfo->TableGeneratorId,
                                      &Generator
                                      );
  if (EFI_ERROR (Status)) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: Table Generator not found." \
       " TableGeneratorId = 0x%x. Status = %r\n",
       AcpiTableInfo->TableGeneratorId,
       Status
      )
      );
    return Status;
  }

  if (Generator == NULL) {
    return EFI_NOT_FOUND;
  }

  DEBUG (
    (
     DEBUG_INFO,
     "INFO: Generator found : %s\n",
     Generator->Description
    )
    );

  if (Generator->BuildAcpiTableEx != NULL) {
    Status = BuildAndInstallMultipleAcpiTable (
               TableFactoryProtocol,
               CfgMgrProtocol,
               Generator,
               AcpiTableProtocol,
               AcpiTableInfo
               );
    if (EFI_ERROR (Status)) {
      DEBUG (
        (
         DEBUG_ERROR,
         "ERROR: Failed to find build and install ACPI Table." \
         " Status = %r\n",
         Status
        )
        );
    }
  } else if (Generator->BuildAcpiTable != NULL) {
    Status = BuildAndInstallSingleAcpiTable (
               TableFactoryProtocol,
               CfgMgrProtocol,
               Generator,
               AcpiTableProtocol,
               AcpiTableInfo
               );
    if (EFI_ERROR (Status)) {
      DEBUG (
        (
         DEBUG_ERROR,
         "ERROR: Failed to find build and install ACPI Table." \
         " Status = %r\n",
         Status
        )
        );
    }
  } else {
    Status = EFI_INVALID_PARAMETER;
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: Table Generator does not implement the" \
       " ACPI_TABLE_GENERATOR_BUILD_TABLE interface." \
       " TableGeneratorId = 0x%x. Status = %r\n",
       AcpiTableInfo->TableGeneratorId,
       Status
      )
      );
  }

  return Status;
}

/** Generate and install ACPI tables.

  The function gathers the information necessary for installing the
  ACPI tables from the Configuration Manager, invokes the generators
  and installs them (via BuildAndInstallAcpiTable).

  @param [in]  TableFactoryProtocol Pointer to the Table Factory Protocol
                                    interface.
  @param [in]  CfgMgrProtocol       Pointer to the Configuration Manager
                                    Protocol Interface.

  @retval EFI_SUCCESS           Success.
  @retval EFI_NOT_FOUND         If a mandatory table or a generator is not found.
  @retval EFI_ALREADY_STARTED   If mandatory table found in AcpiTableInfo is already installed.
**/
STATIC
EFI_STATUS
EFIAPI
ProcessAcpiTables (
  IN CONST EDKII_DYNAMIC_TABLE_FACTORY_PROTOCOL  *CONST  TableFactoryProtocol,
  IN CONST EDKII_CONFIGURATION_MANAGER_PROTOCOL  *CONST  CfgMgrProtocol
  )
{
  EFI_STATUS                  Status;
  EFI_ACPI_TABLE_PROTOCOL     *AcpiTableProtocol;
  CM_STD_OBJ_ACPI_TABLE_INFO  *AcpiTableInfo;
  UINT32                      AcpiTableCount;
  UINT32                      Idx;

  ASSERT (TableFactoryProtocol != NULL);
  ASSERT (CfgMgrProtocol != NULL);

  // Find the AcpiTable protocol
  Status = gBS->LocateProtocol (
                  &gEfiAcpiTableProtocolGuid,
                  NULL,
                  (VOID **)&AcpiTableProtocol
                  );
  if (EFI_ERROR (Status)) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: Failed to find AcpiTable protocol. Status = %r\n",
       Status
      )
      );
    return Status;
  }

  Status = GetEStdObjAcpiTableList (
             CfgMgrProtocol,
             CM_NULL_TOKEN,
             &AcpiTableInfo,
             &AcpiTableCount
             );
  if (EFI_ERROR (Status)) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: Failed to get ACPI Table List. Status = %r\n",
       Status
      )
      );
    return Status;
  }

  if (0 == AcpiTableCount) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: EStdObjAcpiTableList: AcpiTableCount = %d\n",
       AcpiTableCount
      )
      );
    return EFI_NOT_FOUND;
  }

  DEBUG (
    (
     DEBUG_INFO,
     "INFO: EStdObjAcpiTableList: AcpiTableCount = %d\n",
     AcpiTableCount
    )
    );

  // Add ACPI Tables
  for (Idx = 0; Idx < AcpiTableCount; Idx++) {
    DEBUG (
      (
       DEBUG_INFO,
       "INFO: AcpiTableInfo[%d].TableGeneratorId = 0x%x\n",
       Idx,
       AcpiTableInfo[Idx].TableGeneratorId
      )
      );

    // Skip the Reserved table Generator ID for standard generators
    if ((IS_GENERATOR_NAMESPACE_STD (AcpiTableInfo[Idx].TableGeneratorId)) &&
        ((CREATE_STD_ACPI_TABLE_GEN_ID (EStdAcpiTableIdReserved)           >=
          AcpiTableInfo[Idx].TableGeneratorId)                           ||
         (CREATE_STD_ACPI_TABLE_GEN_ID (EStdAcpiTableIdMax)                <=
          AcpiTableInfo[Idx].TableGeneratorId)))
    {
      DEBUG (
        (
         DEBUG_WARN,
         "WARNING: Invalid ACPI Generator table ID = 0x%x, Skipping...\n",
         AcpiTableInfo[Idx].TableGeneratorId
        )
        );
      continue;
    }

 #ifndef DYNAMIC_ACPI_CPU_ENABLE
    if ((CREATE_STD_ACPI_TABLE_GEN_ID (EStdAcpiTableIdSsdtCpuTopology) ==
         AcpiTableInfo[Idx].TableGeneratorId) ||
        (CREATE_STD_ACPI_TABLE_GEN_ID (EStdAcpiTableIdMadt) ==
         AcpiTableInfo[Idx].TableGeneratorId) ||
        (CREATE_STD_ACPI_TABLE_GEN_ID (EStdAcpiTableIdPptt) ==
         AcpiTableInfo[Idx].TableGeneratorId))
    {
      DEBUG (
        (
         DEBUG_ERROR,
         "WARNING: Disable dynamic generate CPU table, ACPI Generator table ID = 0x%x, Skipping...\n",
         AcpiTableInfo[Idx].TableGeneratorId
        )
        );
      continue;
    }

 #endif

    Status = BuildAndInstallAcpiTable (
               TableFactoryProtocol,
               CfgMgrProtocol,
               AcpiTableProtocol,
               &AcpiTableInfo[Idx]
               );
    if (EFI_ERROR (Status)) {
      DEBUG (
        (
         DEBUG_ERROR,
         "ERROR: Failed to find, build, and install ACPI Table." \
         " Status = %r\n",
         Status
        )
        );
      return Status;
    }
  } // for

  return Status;
}

/** Entrypoint of Dynamic Table Manager Dxe.

  The Dynamic Table Manager uses the Configuration Manager Protocol
  to get the list of ACPI and SMBIOS tables to install. For each table
  in the list it requests the corresponding ACPI/SMBIOS table factory for
  a generator capable of building the ACPI/SMBIOS table.
  If a suitable table generator is found, it invokes the generator interface
  to build the table. The Dynamic Table Manager then installs the
  table and invokes another generator interface to free any resources
  allocated for building the table.

  @param  ImageHandle
  @param  SystemTable

  @retval EFI_SUCCESS           Success.
  @retval EFI_OUT_OF_RESOURCES  Memory allocation failed.
  @retval EFI_NOT_FOUND         Required interface/object was not found.
  @retval EFI_INVALID_PARAMETER Some parameter is incorrect/invalid.
**/
EFI_STATUS
EFIAPI
DynamicTableManagerDxeInitialize (
  IN  EFI_HANDLE        ImageHandle,
  IN  EFI_SYSTEM_TABLE  *SystemTable
  )
{
  EFI_STATUS                             Status;
  EDKII_CONFIGURATION_MANAGER_PROTOCOL   *CfgMgrProtocol;
  CM_STD_OBJ_CONFIGURATION_MANAGER_INFO  *CfgMfrInfo;
  EDKII_DYNAMIC_TABLE_FACTORY_PROTOCOL   *TableFactoryProtocol;

  // Locate the Dynamic Table Factory
  Status = gBS->LocateProtocol (
                  &gEdkiiDynamicTableFactoryProtocolGuid,
                  NULL,
                  (VOID **)&TableFactoryProtocol
                  );
  if (EFI_ERROR (Status)) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: Failed to find Dynamic Table Factory protocol." \
       " Status = %r\n",
       Status
      )
      );
    return Status;
  }

  // Locate the Configuration Manager for the Platform
  Status = gBS->LocateProtocol (
                  &gEdkiiConfigurationManagerProtocolGuid,
                  NULL,
                  (VOID **)&CfgMgrProtocol
                  );
  if (EFI_ERROR (Status)) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: Failed to find Configuration Manager protocol. Status = %r\n",
       Status
      )
      );
    return Status;
  }

  Status = GetCgfMgrInfo (CfgMgrProtocol, &CfgMfrInfo);
  if (EFI_ERROR (Status)) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: Failed to get Configuration Manager info. Status = %r\n",
       Status
      )
      );
    return Status;
  }

  DEBUG (
    (
     DEBUG_INFO,
     "INFO: Configuration Manager Version = 0x%x, OemID = %c%c%c%c%c%c\n",
     CfgMfrInfo->Revision,
     CfgMfrInfo->OemId[0],
     CfgMfrInfo->OemId[1],
     CfgMfrInfo->OemId[2],
     CfgMfrInfo->OemId[3],
     CfgMfrInfo->OemId[4],
     CfgMfrInfo->OemId[5]
    )
    );

  Status = ProcessAcpiTables (TableFactoryProtocol, CfgMgrProtocol);
  if (EFI_ERROR (Status)) {
    DEBUG (
      (
       DEBUG_ERROR,
       "ERROR: ACPI Table processing failure. Status = %r\n",
       Status
      )
      );
  }

  return Status;
}
