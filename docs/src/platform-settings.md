# UEFI Setup

Press **Esc** during the firmware prompt to enter Setup. Menu availability
depends on the board, the source release and the build options. The
[experimental Setup build option](build-variables.md#firmware-features-and-setup)
can expose additional controls for RTC wake, LAN and wireless power, serial
handoff and text-console size. O6 also has controls for selected PCIe slot
power and SR-IOV. A visible setting establishes that the firmware can accept
a choice. It does not establish that every setting has been tested with your
board or OS.

Start with the current defaults and change one setting at a time. Record
what changed so you can recover the previous behavior. See
[backup and recovery](update.md) before changing settings that affect
boot, memory or device access.

## Global and PCIe SMMU

The SMMU controls how devices translate DMA addresses. The ACPI IORT table
describes those mappings to the OS.

| Setting | When available | Effect |
| --- | --- | --- |
| Global SMMU | Radxa 1.3 source with the global IORT control exposed | Chooses the SMMU-bearing or vendor no-SMMU IORT. Radxa 1.2 has no equivalent global control. |
| PCIe SMMU | ACPI mode with both firmware fixes and experimental settings enabled | Defaults on. On 1.3 it is greyed out when the global control is off. Turning PCIe SMMU off leaves PCIe MSI routing and non-PCIe mappings in place. DT mode hides this setting. |

In the fixes-enabled ACPI firmware, PCIe translation is described by default
when the global SMMU policy permits it. Saving a changed PCIe setting and
leaving Setup requests a cold reset.
Discarding the edit keeps the previous value. A kernel IORT replacement
can put mappings back. See [Linux and ACPI](acpi-upgrade-coverage.md) and
[physical PCIe qualification limits](pcie-smmu-qualification.md) before using
the change to investigate DMA or device isolation.

## PCIe and USB device models

Where the fixes-enabled ACPI firmware offers a device-model selector, the
Linux model exposes standard PCIe host bridges and generic USB controller
devices. Use the CIX model for a kernel that expects the vendor Cadence
bindings. Changing the model can affect whether the OS finds a PCIe boot
drive or a USB device. Keep a boot entry that works with the previous
setting. For kernels that bundle replacement tables, see
[Linux and ACPI](acpi-upgrade-coverage.md).

## SCMI, preboot networking and wake

Maintained custom ACPI builds always expose the CIX SCMI clock and
performance providers, including with firmware fixes disabled. The
**Enable ACPI SCMI** checkbox has been retired. Its stored byte remains
in place for compatibility and no longer affects the ACPI tables.

The Sky1 clock bridge needs the clock provider to supply the UARTs
and GPIO controllers. Devices such as the GPU also depend on performance
domains. The separate CPU **CPPC** setting is unchanged. Kernel drivers
must support the [CIX transport](custom-acpi-overlays.md).

Radxa warned that kernels through **6.6.89-3** could fail to boot with
these services exposed. Use a supported kernel before switching to
custom firmware. Exact vendor reproduction retains the original policy.

With the x64 Option ROM emulator included, both build gates can expose a
control for automatic x64 UEFI PCI Option ROM dispatch. It defaults on and
applies after reset. Native ARM64 drivers and image authentication still
apply. The network and Realtek options in the
[build-variable reference](build-variables.md#firmware-features-and-setup)
select what is built in. LAN power and preboot network support do not
establish Wake-on-LAN support from shutdown.

## Memory speed, MTE and ECC

Leave memory speed on **Auto** for ordinary use. O6 releases that expose
6000 or 6400 MT/s settings still depend on the installed DRAM,
board profile and successful cold training. A saved option or SMBIOS
speed field is not an actual clock measurement. A training failure can
prevent the board reaching Setup. Use the independent recovery route
before experimenting with memory options.
[Radxa O6 user manual](https://dl.radxa.com/orion/o6/docs/rad-doc-0123_radxa_orion_o6_user_manual__version_0.8_g148a184.pdf)

Inline ECC uses part of the available memory for check bits. Link ECC is
a separate memory-interface feature. MTE can independently cap visible
capacity. An option, stored configuration, or reduced reported capacity
does not prove that ECC is active on the hardware or that Linux can safely
handle DDR errors. The [DDR engineering guide](ddr-ecc-qualification.md)
covers the evidence required to establish those states.
