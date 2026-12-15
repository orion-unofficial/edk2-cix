# Linux and ACPI

Orion firmware describes devices, resources and CPU topology to Linux
through ACPI. Some CIX kernel packages also contain a board-specific ACPI
Table Upgrade. An upgrade adds or replaces tables at boot, without writing
firmware. Use one coherent platform description.

## Choose the table configuration

| Firmware and kernel | Use |
| --- | --- |
| Stock Radxa firmware with a CIX kernel that bundles Orion upgrades | Use the package that matches the board and supported firmware family. A matching version name alone does not prove that the tables match. |
| Unofficial firmware with fixes and a native-table CIX kernel package | Use the firmware's ACPI tables. This is the straightforward configuration for testing the native fixes. |
| Unofficial firmware with a CIX kernel that bundles Orion upgrades | The maintained 6.18.67 and 7.3.8 development builds include the Orion safeguards described below. On older or unidentified kernels, temporarily disable the upgrades for the first boot. With fixes off, a custom image can still differ from stock and needs the same check. |
| Distribution kernels without bundled Orion upgrades | Use native ACPI unless you deliberately supply an external upgrade. Driver and binding support depends on the kernel. |

For package profiles, architecture and release details, see the
[CIX kernel's Orion ACPI guide](https://github.com/srcshelton/gentoo-ebuilds/blob/7f05ac5de54f1c6288124aca265028eaca5aeb7c/sys-kernel/cix-sources/files/ACPI_TABLE_UPGRADE.md).
[Linux's ACPI initrd documentation](https://docs.kernel.org/admin-guide/acpi/initrd_table_override.html)
describes the general mechanism.

### Native firmware safeguards

In an ACPI boot, fixes-enabled firmware normally publishes an EFI marker
after installing the native board tables. A matching CIX kernel skips the
whole built-in Orion archive when it sees the marker. This covers full
and supplemental-only profiles, including O6N 1.3. It does not veto
a separately configured external ACPI archive.

If the marker is absent, the reviewed 6.18.67 and 7.3.8 consumers also
check the actual boot-native tables against approved combinations before
applying the packaged supplements. This catches unknown or conflicting
namespaces, including a fixes-disabled O6 1.3.3 table with an inactive
`DSUP` object. Full profiles have additional topology and firmware memory
checks. Older builds can lack part or all of this protection. The
1.2 full profiles can replace PPTT and optionally IORT, and can supply
MPAM on supported 7.x configurations. Those kernels use supplements
on O6N 1.3. Newer packages may also provide a guarded full profile and
independently admit CPU tables on both families. Verify the active tables
before attributing behavior to a particular profile.

## Check which tables Linux used

Retain a known-good boot entry. For one boot with a CIX kernel supporting the
manual control, append `acpi_table_upgrade=off` to the kernel command line.
For example, in GRUB press **e**, append it to the line beginning with
`linux`, and use **Ctrl-x** or **F10**. An unpatched distribution kernel
may have no such parameter. If you supplied a separate ACPI archive, remove
it from the recovery boot entry.

After a successful boot, check the command line and kernel messages:

```sh
cat /proc/cmdline
sudo dmesg | grep -Ei 'ACPI.*(table upgrade|override|Orion)'
```

The log should show what was selected, skipped or rejected. If the result is
unexpected, retain the exact kernel build and options, firmware image digest,
live ACPI tables and complete boot log. Keep those details together when
reporting a missing device or comparing configurations.

## What the firmware fixes cover

- **PCIe, USB and GPIO.** Corrects PCIe resources and IORT mappings, pin
  ownership, Type-C interrupts and selected xHCI device properties. The
  [PCIe control](platform-settings.md#global-and-pcie-smmu) changes the native
  IORT; a replacement table can override it.
- **CPU and management.** Describes shared and private caches in PPTT, aligns
  CPU and SCMI domains, adds applicable DSU PMU and MPAM descriptions, and
  corrects thermal data. Both boards expose the shared SoC zones. Only O6
  exposes `TZN0` and `TZN1` (SCMI 14 and 15). Their physical placement is
  unconfirmed. A failed reading returns all ones and needs kernel handling. Maintained CIX kernels have separate patches for
  cross-level CPU cache sharing. Linux 7.4 also needs a compatible driver
  for the CIX legacy SCMI mailbox and performance-device discovery.
- **Audio and display.** Corrects DMA1 clock and address descriptions, DSP
  mailbox resources, active endpoints and selected display metadata.
  SCMI supplies DMA0 clock 239. AUDSS supplies DMA1 `axiclk` 9. DMA1
  requires a consumer supporting standard `_DMA` ranges. The Linlon cluster
  is present when at least one of its five DPU paths is enabled.
  O6N omits the internal eDP panel and backlight description and retains
  its DP02 route. Fixes-enabled 1.2 firmware reserves the complete 34 MiB HiFi5/audio
  aperture. The 1.3 family retains the vendor 50 MiB audio reservation.
  A Linux table upgrade cannot retroactively reserve that firmware memory
  or establish that the DSP is idle and safe for Linux to start.
- **GPU coherency.** With fixes enabled, the native ACPI table describes
  the Sky1 GPU as non-coherent (`_CCA = 0` for `CIXH5000`). Stock and
  fixes-disabled AML retain `_CCA = 1`. The reviewed CIX 6.18.67 and 7.3.8
  kernels also apply a Sky1 Panthor DMA correction, including when using
  stock firmware or its replacement tables. Successful table compilation
  leaves physical GPU behavior unverified. [Kernel patch 90210](https://github.com/srcshelton/gentoo-ebuilds/blob/7f05ac5de54f1c6288124aca265028eaca5aeb7c/sys-kernel/cix-sources/files/7.3.x/90210-drm-panthor-correct-sky1-acpi-dma-coherency.patch)

[ACPI source and validation notes](custom-acpi-overlays.md) cover the
producer contracts and checks behind these changes.
