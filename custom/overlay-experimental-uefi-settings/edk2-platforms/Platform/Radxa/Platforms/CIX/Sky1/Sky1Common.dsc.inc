[LibraryClasses.common]

  PerformanceLib|MdePkg/Library/BasePerformanceLibNull/BasePerformanceLibNull.inf
  ReportStatusCodeLib|MdeModulePkg/Library/DxeReportStatusCodeLib/DxeReportStatusCodeLib.inf
  PdEcLib|Platform/Radxa/Library/PdEcLibNull/PdEcLibNull.inf

!if $(CAPSULE_ENABLE) == FALSE
  EdkiiSystemCapsuleLib|Platform/CIX/Sky1/Library/EdkiiSystemCapsuleLib/EdkiiSystemCapsuleLib.inf
  FmpAuthenticationLib|SecurityPkg/Library/FmpAuthenticationLibPkcs7/FmpAuthenticationLibPkcs7.inf
!endif

[PcdsFixedAtBuild.common]

!if $(DEBUG_ON_UART3) == FALSE
  gEfiMdeModulePkgTokenSpaceGuid.PcdSerialRegisterBase|0x040D0000 #0x091e1000 #0x0a051000
!else
  gEfiMdeModulePkgTokenSpaceGuid.PcdSerialRegisterBase|0x040E0000
!endif

  # Default State After G3 is Power On
  gCixTokenSpaceGuid.PcdStateAfterG3|0x01

  # SPCR use UART2
  gArmPlatformTokenSpaceGuid.PcdSerialDbgRegisterBase|0x040D0000
  gArmPlatformTokenSpaceGuid.PcdSerialDbgInterrupt|330
  gCixPlatformTokenSpaceGuid.PcdAcpiSpcrEnable|TRUE
  gCixTokenSpaceGuid.PcdAcpiUart2Enable|TRUE
  # Keep the firmware text console and text setup predictable on serial
  # terminals. The stock Radxa path sets these to 0, which makes the console
  # drivers pick the highest available mode instead.
  gEfiMdeModulePkgTokenSpaceGuid.PcdConOutColumn|80
  gEfiMdeModulePkgTokenSpaceGuid.PcdConOutRow|25
  gEfiMdeModulePkgTokenSpaceGuid.PcdSetupConOutColumn|80
  gEfiMdeModulePkgTokenSpaceGuid.PcdSetupConOutRow|25
!if $(UART3_ENABLE) == TRUE
  gCixTokenSpaceGuid.PcdAcpiUart3Enable|TRUE
!else
  gCixTokenSpaceGuid.PcdAcpiUart3Enable|FALSE
!endif
!if $(ENABLE_FIRMWARE_FIXES) == TRUE
  gCixTokenSpaceGuid.PcdCustomFirmwareFixesEnable|TRUE
!ifdef ENABLE_EXPERIMENTAL_UEFI_SETTINGS
!ifdef ORION_X86_OPROM_EMULATOR
!if "$(ENABLE_EXPERIMENTAL_UEFI_SETTINGS)" == "TRUE" && "$(ORION_X86_OPROM_EMULATOR)" == "TRUE"
  gCixTokenSpaceGuid.PcdOrionX86OpRomSetupEnable|TRUE
!endif
!endif
!endif
!else
  gCixTokenSpaceGuid.PcdCustomFirmwareFixesEnable|FALSE
!endif

  # Default hardware description should be ACPI
!if $(ORION_ACPI_ONLY) != TRUE
  gEmbeddedTokenSpaceGuid.PcdDefaultDtPref|FALSE
!endif
  gCixPlatformTokenSpaceGuid.PcdAcpiSpcrEnable|TRUE

  # Default hardware description should be ACPI
!if $(ORION_ACPI_ONLY) != TRUE
  gEmbeddedTokenSpaceGuid.PcdDefaultDtPref|FALSE
!endif

  # Enable performance measurement
  gEfiMdePkgTokenSpaceGuid.PcdPerformanceLibraryPropertyMask|1
  gEfiMdePkgTokenSpaceGuid.PcdReportStatusCodePropertyMask|0x07
  gEfiMdeModulePkgTokenSpaceGuid.PcdExtFpdtBootRecordPadSize|0x300000

!if $(CAPSULE_ENABLE)
  # Must match SYSTEM_FMP_ESRT_GUID
  # gEfiMdeModulePkgTokenSpaceGuid.PcdSystemFmpCapsuleImageTypeIdGuid is defined in Platform/CIX/Sky1/Sky1Common.dsc.inc
  gFmpDevicePkgTokenSpaceGuid.PcdFmpDeviceImageTypeIdGuid|{GUID("351c9808-4b53-4363-9314-d339386e5685")}
!endif

[Components.common]

!if $(DEBUG_ON_UART3) == FALSE
  MdeModulePkg/Universal/SerialDxe/SerialDxe.inf
!else
  MdeModulePkg/Universal/SerialDxe/SerialDxe.inf {
    <PcdsFixedAtBuild>
      gEfiMdeModulePkgTokenSpaceGuid.PcdSerialRegisterBase|0x040D0000
  }
!endif

  Platform/Radxa/Drivers/Logo/LogoDxe.inf

  Platform/Radxa/Platforms/CIX/Sky1/Drivers/SystemInfoDxe/SystemInfoDxe.inf

!if $(TOKEN_SETUP_SUPPORT) == FALSE
  Platform/CIX/Sky1/Drivers/PlatformSetupVariableInitDxe/PlatformSetupVariableInitDxe.inf
  Platform/Radxa/Platforms/CIX/Sky1/Drivers/PlatformConfigDxe/PlatformConfigDxe.inf {
!if $(ENABLE_FIRMWARE_FIXES) == TRUE
    <BuildOptions>
!if $(EXPERIMENTAL_UEFI_SETTINGS_O6_ONLY_ENABLE) == TRUE
      GCC:*_*_*_CC_FLAGS    = -DORION_SETUP_PREFERENCES -DORION_SETUP_SRIOV
      GCC:*_*_*_VFRPP_FLAGS = -DORION_SETUP_SRIOV
!else
      GCC:*_*_*_CC_FLAGS    = -DORION_SETUP_PREFERENCES
!endif
!endif
  }
!endif

!if $(FW_CONFIG_UPDATE_SUPPORT) == TRUE
  Platform/Radxa/Platforms/CIX/Sky1/Drivers/RadxaSetupVariableInitDxe/RadxaSetupVariableInitDxe.inf
  Platform/Radxa/Platforms/CIX/Sky1/Drivers/FirmwareConfigUpdateDxe/FirmwareConfigUpdateDxe.inf
!endif
  Platform/Radxa/Platforms/CIX/Sky1/Drivers/SeConfigUpdateDxe/SeConfigUpdateDxe.inf
!if $(ORION_ACPI_ONLY) == TRUE
  Platform/Radxa/Drivers/OrionAcpiDxe/OrionAcpiDxe.inf
!else
  EmbeddedPkg/Drivers/DtPlatformDxe/DtPlatformDxe.inf {
    <LibraryClasses>
      DtPlatformDtbLoaderLib|EmbeddedPkg/Library/DxeDtPlatformDtbLoaderLibDefault/DxeDtPlatformDtbLoaderLibDefault.inf
  }
!endif

!if $(VARIABLE_SUPPORT) == "SPI" && $(STMM_SUPPORT) == TRUE
  MdeModulePkg/Application/VariableInfo/VariableInfo.inf
!endif

!if $(TOKEN_RAM_DISK_SUPPORT) == FALSE
  MdeModulePkg/Universal/Disk/RamDiskDxe/RamDiskDxe.inf
!endif

  #
  # AHCI Support
  #
  MdeModulePkg/Bus/Ata/AtaAtapiPassThru/AtaAtapiPassThru.inf
  MdeModulePkg/Bus/Ata/AtaBusDxe/AtaBusDxe.inf

  #
  # SATA Controller
  #
  MdeModulePkg/Bus/Pci/SataControllerDxe/SataControllerDxe.inf

  #
  # Firmware Performance Data Table (FPDT)
  #
  MdeModulePkg/Universal/ReportStatusCodeRouter/RuntimeDxe/ReportStatusCodeRouterRuntimeDxe.inf
  MdeModulePkg/Universal/Acpi/FirmwarePerformanceDataTableDxe/FirmwarePerformanceDxe.inf {
    <LibraryClasses>
      LockBoxLib|MdeModulePkg/Library/LockBoxNullLib/LockBoxNullLib.inf
  }

!if $(CAPSULE_ENABLE)
  MdeModulePkg/Universal/EsrtFmpDxe/EsrtFmpDxe.inf
  FmpDevicePkg/FmpDxe/FmpDxe.inf {
    <Defines>
      #
      # FILE_GUID is used as ESRT GUID
      #
      FILE_GUID = $(SYSTEM_FMP_ESRT_GUID)
    <PcdsFixedAtBuild>
      gFmpDevicePkgTokenSpaceGuid.PcdFmpDeviceImageIdName|L"Radxa System Firmware Device"
      !include BaseTools/Source/Python/Pkcs7Sign/TestRoot.cer.gFmpDevicePkgTokenSpaceGuid.PcdFmpDevicePkcs7CertBufferXdr.inc
    <LibraryClasses>
      #
      # Generic libraries that are used "as is" by all FMP modules
      #
      FmpPayloadHeaderLib|FmpDevicePkg/Library/FmpPayloadHeaderLibV1/FmpPayloadHeaderLibV1.inf
      FmpAuthenticationLib|SecurityPkg/Library/FmpAuthenticationLibPkcs7/FmpAuthenticationLibPkcs7.inf
      FmpDependencyLib|FmpDevicePkg/Library/FmpDependencyLib/FmpDependencyLib.inf
      FmpDependencyCheckLib|FmpDevicePkg/Library/FmpDependencyCheckLibNull/FmpDependencyCheckLibNull.inf
      FmpDependencyDeviceLib|FmpDevicePkg/Library/FmpDependencyDeviceLibNull/FmpDependencyDeviceLibNull.inf
      #
      # Platform specific capsule policy library
      #
      CapsuleUpdatePolicyLib|FmpDevicePkg/Library/CapsuleUpdatePolicyLibNull/CapsuleUpdatePolicyLibNull.inf
      #
      # Device specific library that processes a capsule and updates the FW storage device
      #
      FmpDeviceLib|FmpDevicePkg/Library/FmpDeviceLibNull/FmpDeviceLibNull.inf
  }
!else
  MdeModulePkg/Universal/EsrtDxe/EsrtDxe.inf
  Platform/CIX/Sky1/Drivers/SystemFirmwareUpdate/SystemFirmwareReportDxe.inf
!endif

[PcdsFixedAtBuild]
!if $(TARGET) == RELEASE && $(DEBUG_VERBOSE) == TRUE
  # Compile out levels excluded by the requested diagnostic mask.
  gEfiMdePkgTokenSpaceGuid.PcdFixedDebugPrintErrorLevel|$(DEBUG_PRINT_ERROR_LEVEL)
!endif

[PcdsFixedAtBuild]
!if $(TARGET) == RELEASE && $(DEBUG_VERBOSE) == TRUE
  # RELEASE logging keeps NDEBUG gates and enables only debug prints.
  gEfiMdePkgTokenSpaceGuid.PcdDebugPropertyMask|0x02
!endif

[PcdsDynamicExDefault.common.DEFAULT]
  gEfiMdeModulePkgTokenSpaceGuid.PcdSrIovSupport|TRUE
