#ifndef _RADXA_SETUP_VAR_H_
#define _RADXA_SETUP_VAR_H_

#define RADXA_SETUP_VARIABLE_GUID \
  { 0xeedf122d, 0xa912, 0x43d5, {0xaa, 0x11, 0x14, 0x27, 0x62, 0xdd, 0x96, 0xfa}}

#define RADXA_SETUP_VAR  L"RadxaSetupVar"

extern EFI_GUID  gRadxaSetupVariableGuid;

#define RADXA_SETUP_UFS_POWER_AUTO          0
#define RADXA_SETUP_UFS_POWER_ON            1
#define RADXA_SETUP_UFS_POWER_OFF           2
#define RADXA_SETUP_UFS_POWER_NOT_AVAILABLE 0xFF

#define RADXA_SETUP_PCIE_DEVICE_MODEL_LINUX 0
#define RADXA_SETUP_PCIE_DEVICE_MODEL_CIX   1

#define RADXA_SETUP_USB_DEVICE_MODEL_LINUX  0
#define RADXA_SETUP_USB_DEVICE_MODEL_CIX    1

#define RADXA_SETUP_THERMAL_POWER_MODEL_VENDOR_ACPI 0
#define RADXA_SETUP_THERMAL_POWER_MODEL_DTB         1

#define RADXA_SETUP_VAR_ATTRIBUTES  (EFI_VARIABLE_NON_VOLATILE | EFI_VARIABLE_BOOTSERVICE_ACCESS)

// Historical two- and three-byte values reused this variable for other layouts.
#ifdef RADXA_SETUP_THERMAL_POWER_MODEL_VENDOR_ACPI
#define RADXA_SETUP_LAYOUT_SUPPORTED(Size) \
  (((Size) == sizeof (RADXA_SETUP_DATA)) || \
   ((Size) == OFFSET_OF (RADXA_SETUP_DATA, ThermalPowerModel)))
#else
#define RADXA_SETUP_LAYOUT_SUPPORTED(Size)  ((Size) == sizeof (RADXA_SETUP_DATA))
#endif

#pragma pack(1)

typedef struct {
  UINT8     UFSPowerMode;
  UINT8     EnableAcpiScmi;  // Legacy offset 1. Ignored by custom ACPI firmware.
  UINT8     PcieDeviceModel;
  UINT8     UsbDeviceModel;
  UINT8     UsbGenericXhciVisible[4];
  UINT8     ThermalPowerModel;
} RADXA_SETUP_DATA;

#pragma pack()

#endif
