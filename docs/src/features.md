# Choose firmware

This handbook covers the Radxa Orion O6 and O6N. Match the board when
selecting a build or a Radxa download. Both boards use the CIX Sky1 SoC,
but their firmware, devices and memory configurations differ. An observation
on O6 does not qualify O6N or a different memory population.

| Your goal | Build to choose |
| --- | --- |
| Recreate an image Radxa published, or establish a known vendor comparison | [Reproduce Radxa firmware](vendor-replay.md). This uses the recorded EDK2 202208 source and replay environment. For a factory recovery image, use [Radxa's board-specific downloads](https://docs.radxa.com/en/orion/download). |
| Build the maintained custom configuration with the fewest optional changes | Use the current [custom source target](build.md), a RELEASE build and the default vendor trusted firmware. Optional firmware fixes and experimental Setup controls are off by default. |
| Try the Unofficial ACPI, boot and platform fixes | Add `ENABLE_FIRMWARE_FIXES=true`. Check [Linux and ACPI](acpi-upgrade-coverage.md) before booting with a kernel that ships Orion ACPI Table Upgrades. |
| Compare against the maintained 1.2 family | Select `edk2-202611/radxa-1.2.4/unofficial` explicitly. The 1.2.x loader can impose a tighter limit on debug images. |
| Try expanded Setup, source-built trusted firmware or a source SFH | Read the [option prerequisites](build-variables.md) first. These configurations have separate build and hardware evidence. |

For a new custom test build, start with **Radxa 1.3.3 with EDK2 202611**,
a RELEASE build, vendor trusted firmware, firmware fixes on and experimental
menus off. This is the primary configuration for O6 and O6N, with O6
as the qualification reference. Radxa 1.2.4 remains the maintained
comparison line. Use
`make help-source-targets` for selectors and coverage. A listed target
can be built or reconstructed within its declared scope. Using the primary
target does not establish hardware qualification. For a first physical comparison,
match the board’s installed Radxa family where possible. Keep vendor
trusted firmware, the default core order and experimental menus off.
Change one variable at a time and follow [backup and recovery](update.md)
before testing.

## What changes in an Unofficial build

The custom path uses the project's overlays. Depending on the source and
board, these include the standard EDK2 recovery path, revised default
Secure Boot keys for future enrollment, corrected SMBIOS data, and changes
to UART output. On O6, some board and memory identification improvements
apply only to specific hardware populations.

The fixes switch adds the platform changes described in
[Linux and ACPI](acpi-upgrade-coverage.md), including audio and DMA memory
ownership, PCIe and interrupt descriptions, and CPU topology. The CIX
NVMe driver also requests normal shutdown for eligible controllers at
firmware reset and Exit Boot Services. Both paths and PCIe switch behavior
still need physical qualification. The
[experimental Setup overlay](platform-settings.md) exposes additional
controls and has its own switch. Existing board settings and enrolled keys
can affect behavior after an update. See [backup and recovery](update.md)
and [what verification establishes](release-qualification.md).
