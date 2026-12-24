# Build-variable reference

Run these options from the `build` branch root. Write them after the Make
target, for example `make build FIRMWARE_BOARD=O6N`. Use `make help-vars`
for the full list and `make help-source-targets` for release selectors.
Keep the same arguments when producing a staged directory or archive.

## Choose the source and build

| Variable | Default and effect |
| --- | --- |
| `PROFILE` | Targetless `make` uses `upstream` for [exact vendor replay](vendor-replay.md). Choose `latest` for the maintained custom source with vendor trusted firmware and optional fixes off. |
| `RELEASE=<source-target>` | Explicit build targets use the maintained default when unset. Set it to pin an EDK2 and Radxa combination. `REPLAY_VERSION` selects the version for exact replay. |
| `FIRMWARE_BOARD` | Select `O6` or `O6N` to match the board. Defaults to O6. |
| `FIRMWARE_TARGET` | Defaults to RELEASE. DEBUG enables extra EDK2 diagnostics, assertions and code. Check [debug image limits](debug.md#why-a-debug-build-can-fail). |
| `ARTEFACT_MODE` | Explicit build targets default to custom. Upstream uses vendor-style recipes within the selected source; exact replay also needs the vendor source and recorded inputs. |
| `FIRMWARE_DISTRO` | Direct builds default to Trixie. Leave this unset for the selected target's normal environment. Exact replay uses pinned Bookworm. |

## Firmware features and Setup

| Variable | Default and effect |
| --- | --- |
| `ENABLE_FIRMWARE_FIXES` | Off. Enables [platform and ACPI changes](acpi-upgrade-coverage.md) in custom O6/O6N builds. |
| `ENABLE_EXPERIMENTAL_UEFI_SETTINGS` | Off. Exposes additional [Setup controls](platform-settings.md) in custom O6/O6N builds. Some controls also require firmware fixes. |
| `ENABLE_CORE_ORDER` | Unset preserves the vendor order (`cix`). With firmware fixes, `performance` orders the actual boot CPU first, then prefers the A720 pairs before the A520 cores in ACPI enumeration. Hardware IDs and ACPI processor UIDs remain stable. Linux assigns logical CPU0 to the boot CPU. |
| `O6_SMBIOS_ASSET_TAG=<text>` | Unset. In a custom O6 build, supplies a common SMBIOS asset tag. The separate `O6_SMBIOS_BASEBOARD_ASSET_TAG` and `O6_SMBIOS_CHASSIS_ASSET_TAG` can override it for SMBIOS Types 2 and 3. |
| `ENABLE_DEVICETREE` | On. Set `false` for one custom ACPI-only build with either firmware fixes setting. Exact replay requires the default. |
| `ENABLE_INLINE_ECC` | `auto` preserves the vendor profile. `false` and `true` build a full-image control and experimental request respectively. See [DDR application and recovery](ddr-ecc-qualification.md#full-image-selection). |
| `ENABLE_EXT4` | Off. Add read-only Ext4Dxe to one custom target with either firmware fixes setting. Exact vendor replay requires it off. |
| `FIRMWARE_NETWORK` | `auto` follows the board defaults. `on` includes the stack and network boot, `no-boot` keeps the stack without built-in PXE and HTTP boot, and `off` omits the stack and both onboard drivers. |
| `RTL8126_DRIVER` | `auto` retains vendor UNDI with networking enabled. `undi` explicitly selects it. `snp` selects native RTL8126 SNP. `off` omits both Realtek drivers while keeping the selected network stack. |
| `RTL8126_UNDI` | Legacy selector for the vendor RTL8125/RTL8126 driver. `auto` follows the driver selection and networking. Explicit `on` or `off` must agree with the new selector when both are specified. |
| `X86_OPROM_EMULATOR` | `auto` includes the x64 UEFI Option ROM emulator on O6 and omits it on O6N. Automatic dispatch also depends on the applicable Setup policy. |

Network, Option ROM and DDR selections are independent of firmware fixes.
Exact replay requires the default selections. Local storage boot and the
bundled update tools remain available with firmware networking off. There
is no qualified Wake-on-LAN setting for wake from shutdown.

### Native RTL8126 networking

Use `make build FIRMWARE_BOARD=O6 RTL8126_DRIVER=snp` for one maintained
custom target. This selects the native Simple Network Protocol driver
independently of firmware fixes and experimental Setup. Add
`FIRMWARE_NETWORK=no-boot` to keep EFI networking without built-in PXE and
HTTP boot. Both `snp` and `undi` require the network stack. Keep the
packaged `rge-license` with the native driver. Use vendor UNDI for RTL8125.

Hardware coverage is limited to O6 with Radxa 1.2.4, EDK2 202611 and
RTL8126 XID `0x64900000`. A wired port exchanged directed ARP and passed
shutdown and rebind. Both ports reported DMA cleanup before OS takeover
in an instrumented build. Physical DHCP, PXE/TFTP, traffic on the other
port, O6N, XID `0x64a00000` and earlier EDK2 handoffs remain unverified.
On 202208 and 202211 an active interface can retain 576 KiB at exit.
The driver halts if it cannot confirm DMA has stopped. Provide independent
power control for recovery.

### ACPI-only firmware

`ENABLE_DEVICETREE=false` adds `+acpi_only` to the output path. It omits
the OS device tree, update driver and Setup choice. The firmware selects
ACPI without reading or overwriting `DtAcpiPref`. Returning to a dual-mode
O6 image restores the saved choice. O6N has no bundled DTB and its normal
selector falls back to ACPI. Internal FDT users and the Arm64 EFI stub
handoff remain available.

For an isolated staging workflow, `acpi_only_qualification` compares each
paired SPI image and executes its selectors with emulated EFI services.
Physical acceptance still requires checking Setup, the installed tables and
EFI boot after switching in both directions with retained variables.

### Optional ext4 boot media

```sh
make build RELEASE=edk2-202611/radxa-1.3.3/unofficial FIRMWARE_BOARD=O6 ENABLE_FIRMWARE_FIXES=false ENABLE_EXT4=true
```

Use the same options for staging or installation. Look for `+ext4` in the
output path. The firmware includes the driver for automatic discovery,
without a Setup switch or a Shell driver load. Use `map -r` to refresh
Shell mappings. No image size limit changes.

Use a cleanly unmounted GPT ESP. The QEMU checks cover 4 KiB blocks with
metadata checksums or legacy group checksums, Simple File System reads and
EFI image loading. The driver rejects dirty volumes, required journal
recovery and unsupported layouts such as encryption. It cannot repair a
filesystem. Physical Orion boot and Shell mapping remain unverified.

Keep a FAT32 ESP for standard boot, recovery and updates. The optional
CIX capsule reader opens `BIOS.cap` for reading when enabled. Workflows
that write, rename or delete capsule files cannot use this read-only path.

## Trusted firmware and SFH

| Variable | Default and effect |
| --- | --- |
| `TF_A` | `auto` follows `CIX_RELEASE`, using the vendor package by default. With an empty `CIX_RELEASE`, custom builds can select `vendor` explicitly or `unofficial` for experimental [independent TF-A](firmware-chain-validation.md#independent-tf-a). The latter requires a full image. |
| `CIX_RELEASE` | Empty uses vendor early boot and allows independent TF-A selection. `1.2` (also `v1.2`) selects the pinned CIX BL1 package and source-built TF-A BL31 and OP-TEE. `unofficial` selects the maintained TF-A and OP-TEE components. |
| `ENABLE_TF_A_FIXES` | Off. On supported source builds, true suppresses the fuse-query notice. The maintained CPU, DSU, GIC, EL3, AMU and suspend-mailbox corrections apply in both settings. This flag does not select a component or enable resume tracing. |
| `STMM` | Vendor is the default. Unofficial requires `CIX_RELEASE=unofficial` and an admitted custom O6 RELEASE configuration. It selects the separate shared EDK2 202611 StandaloneMM on the maintained path. |
| `STMM_SERVICES` | Vendor services by default. Source services require `STMM=unofficial` on the maintained shared O6 RELEASE configuration. |
| `SFH` | Vendor by default. Source sensor fusion hub is experimental, full SPI only, on custom O6 RELEASE for Radxa 1.2.4 or 1.3.3 with EDK2 202611 and `CIX_RELEASE=`. |

The CIX choices are restricted to reviewed custom O6 source combinations.
`bootloader2.img` is the trusted firmware package containing BL31 and
OP-TEE. It is separate from the BL2 loader in the BL1 package. A source
target containing `/cix-1.2/` records lineage. Source-built trusted components
require the explicit selector. See the [StandaloneMM selection matrix](standalone-mm.md#building-the-shared-o6-integration)
and [signature scope](firmware-chain-validation.md). These options affect
the secure variable and flash services. A signed build still needs separate
boot, variable and recovery qualification. Use `make build` for a source SFH image. The staged Shell update and
`make install` require vendor SFH. Source SFH has offline payload checks,
with sensor, wake, suspend and physical deployment still unverified.

## Logging and host diagnostics

| Variable | Default and effect |
| --- | --- |
| `DEBUG_VERBOSE` | Off. Enables firmware `DEBUG()` logging in custom RELEASE while preserving RELEASE assertions and code gates. Without a mask it selects all defined categories. |
| `DEBUG_PRINT_ERROR_LEVEL=<u32>` | Unset. Accepts defined category bits as decimal or hexadecimal. With verbose logging off the default mask is `0x80000040`. Use `make help-debug RELEASE=edk2-202611/radxa-1.2.4/unofficial` to see the selected EDK2 categories. |
| `UART3_ENABLE` | Off. Routes the header pins GPIO105/106 to UART3 and exposes it in ACPI. |
| `DEBUG_ON_UART3` | Off. Sends firmware debug messages to UART3 and implies `UART3_ENABLE=true`. The management console remains on UART2. |
| `DEBUG_ALLOW_LARGE_IMAGE` | Defaults to 0. Permits the [offline slot extension](debug-layout.md) for compatible custom images. Do not flash enlarged images. The separate loader and RAM ceilings still apply. |
| `V`, `DEBUG` | Default to 0. Set either to `1` for additional host tool or build output. Use `FIRMWARE_TARGET` and the logging options above to change firmware output. |

To observe NVMe on a fixes-enabled custom RELEASE, select
`DEBUG_VERBOSE=true DEBUG_PRINT_ERROR_LEVEL=0x80000042`. Check the size gate.
Reset logs distinguish a new normal shutdown request from joining an existing one.
Confirmation requires the controller to report SHST=2. At ExitBootServices,
a second message records EN and bus-master clearance. A Linux shutdown after
handoff does not run the firmware reset callback.

`FORCE_DEBUG_BUILD` remains an inert compatibility input. See
[troubleshoot boot and collect logs](debug.md) for a limited logging recipe,
physical UART guidance and the distinct image size checks.

## Outputs, media and replay

| Variable | Use |
| --- | --- |
| `BUILD_DIST_ROOT=<path>` | Change the directory for mirrored raw output and archives. Defaults to `./dist`. |
| `FIRMWARE_CACHE_ROOT=<path>` | Change the host cache for compiler, dependency and buildbox data. Defaults to `./.cache/edk2-cix/firmware`. |
| `INSTALL_ROOT=<path>`, `FORCE` | Set the filesystem root. `FORCE=1` permits overwriting existing files when copying a payload. See [prepare media and update](install.md). |
| `EMULATOR_AFTER_BUILD`, `EMULATOR_PROFILE`, `EMULATOR_IMAGE`, `EMULATOR_IMAGE_SHA256` | Select the [optional O6 image check](release-qualification.md#optional-sky1-emulator-check), its profile and an existing image's identity. |
| `REPLAY_VERSION`, `REPLAY_INPUT`, `REPLAY_DOWNLOAD`, `REPLAY_BUILD_OPTIONS`, `REPLAY_BUILD_DATE` | Select the release and comparison inputs for [exact replay](vendor-replay.md). |
| `REPLAY_SOURCE_TARGET`, `REPLAY_UPSTREAM_REPOSITORY` | Override the replay source and download location for controlled comparisons. The normal defaults are `edk2-202208/radxa-<REPLAY_VERSION>` and `radxa-pkg/edk2-cix`. |

## Record the build

Keep the `build` commit and source target alongside the selected options
and hashes. Custom builds with experimental Setup show **Rebuild running
firmware** under **System Information**. The corresponding
`firmware-rebuild.txt` and `firmware-rebuild.json` describe the compiled
configuration. Subsequent changes made in Setup are independent. See
[verify a built image](release-qualification.md) for evidence to retain.
