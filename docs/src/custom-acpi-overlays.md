# Custom ACPI source overlays

The overlay modules are compiler inputs for custom builds. Their build
paths are rooted at `custom/overlay/edk2-platforms/Platform/`. Inspect the
rendered board DSC and module INF files for the selected release:

- `CIX/Sky1/Drivers/AcpiSocTables/` supplies shared Sky1 tables.
- `Radxa/Orion/O6/Drivers/AcpiPlatfomTables/` and
  `Radxa/Orion/O6N/Drivers/AcpiPlatfomTables/` contain the board modules
  where carried by the release. The directory spelling is part of the
  upstream path.
- Shared Radxa headers such as `LinuxAcpiConfig.h` and configuration
  managers supply compile-time flags and generate dynamic tables.
  Where a vendor release uses a different source path, use the rendered
  module's include paths to find its overlay.

These are complete module mirrors. EDK2 resolves each module's relative
source and include paths from the overlay after selecting it. For an
unchanged mirrored file, use a Git symlink to the matching imported
`src/` file so a vendor update cannot silently leave a stale copy.
Keep only reviewed differences and narrowly scoped warning exceptions.

From the root of a **rendered firmware source tree**, run:

```sh
make -C src check-custom-acpi-overlays
```

This also runs in custom preflight. Use the board, base and feature
combinations affected by the edit in further build checks.

## Select and verify ACPICA

Maintained custom builds resolve the latest stable
[ACPICA release](https://github.com/open-acpica/acpica/releases) once.
The build records the release, tag commit and upstream SHA-256 of the
Unix source archive in BuildOptions. The tools are built together under
the upstream terms (BSD-3-Clause OR GPL-2.0-only for 20260930).
Cache keys include the source,
build recipe, platform and toolchain. Discovery or verification failures
stop the build. Historical replay uses its original toolchain.

Use `ACPICA_VERSION=YYYYMMDD` to select a published release. For offline
use, save the output of `python3 scripts/acpica.py --resolve` from a
trusted connected machine and export it as `ACPICA_IDENTITY` together
with `ACPICA_ARCHIVE` pointing to the corresponding local tarball.
The explicit identity is `YYYYMMDD:commit:sha256` and replaces upstream
discovery. All custom selections run the same validation.

## Inspect production AML

Before packaging, `scripts/validate_orion_aml.py` recompiles the effective
Trim outputs twice with level 3 diagnostics. It compares both results
with the actual DSDT, board SSDT and RAM disk SSDT. A fresh disassembler
process loads each target with its peers. Two regenerated AML generations
must agree byte for byte. For the static tables, only verified length and
checksum comments may differ on the first disassembly. The first AML comparison checks the
external declaration set and every executable byte. Known iASL differences
are external ordering, inferred CPU imports and the 1.2 fixes-off DTPM
SPI descriptor printed as V2. Firmware keeps the original descriptor.

Warning 4089 checks a single compilation unit. The validator limits
exceptions to reviewed namespace paths and types. Keep cross-table,
OS, string and firmware consumers in mind before removing an export.
Other exceptions are local to the relevant ASL constructs. The compiler
transition from 20260408 to 20260930 alone changed only the compiler
revision and checksum in the tested tables.

The host links the selected CIX CPU SSDT generator and AML serializer
with a Configuration Manager fixture for 12 enabled cores in CIX order,
with and without CPPC. ACPICA loads each complete namespace with and
without the optional RAM disk, then executes side-effect-free methods.
The regenerated CPU table must preserve every AML instruction. The
validator accounts for the verified creator header, explicit idle-state
and SCMI imports and the resulting iASL external-reference comments.
Use the CPU tests below for other core orders. The GNVA/GNVL patch
sites are checked before installation. Verify the installed topology,
NVS fixups and Setup-dependent table selection on running firmware.

## Check native and kernel-supplied tables

From the **build branch root**, run the ACPI contract and native CPU table tests:

```sh
python3 -m unittest discover -s scripts -p test_custom_asl_flags.py
python3 -m unittest discover -s scripts -p test_orion_pptt.py
```

Set `KERNEL_ACPI_PROFILE_ROOT` to the `files/acpi-table-upgrade` directory of
the kernel revision being compared. For the PPTT test, set
`KERNEL_ACPI_PPTT` to the compiled 1.2 full-profile `PPTT.aml` and, when the
profile includes it, set `KERNEL_ACPI_MPAM` to its paired `MPAM.aml`.
Confirm both files exist before testing. An unset variable requests native
coverage only for that comparison.

For a compiled four-profile kernel export, run the following from a pinned
firmware checkout with the matching source refs. Use the kernel ebuild's
`cix-acpi-table-upgrade` directory and omit `--mpam` for topology-only packages.

```sh
python3 scripts/ci/compare_orion_acpi.py --profiles "$profiles" --mpam
```

The check disassembles full and supplemental compositions, exercises the
firmware producers and compares the CPU tables. For signed-image checks add
`--native "$root"` with the selected raw FV tables named `DSDT.aml`, `SSDT.aml`
(board), and `IORT.aml` under each `{o6,o6n}/{1.2,1.3}/` directory. Supply
the default translated IORT. Setup-dependent alternatives, NVS addresses,
hardware presence and early memory ownership require separate checks.

### PCIe resource ownership

With firmware fixes enabled, the generic roots use the full low memory
windows in the retained DXE outbound table. The platform library gives
each root zero port space and the same bounds for ordinary and
prefetchable memory. These share GCD space. The vendor fallback of
`0..0xffff` explains how UEFI could assign low port BARs without a
proven transaction route. The early device map covers the full low
windows. ECAM ends below them. No separate generic message consumer
or prefix reservation was identified.

[HeyMeco patch 0009](https://github.com/HeyMeco/edk2-cix-sky1/commit/166f3e46fce57ee35fbe84bb9b506ea347187084)
documents a skipped bridge when a port BAR cannot be allocated. The
CIX allocator here suppresses requests for unroutable port BARs before
resource submission, retaining their metadata. A memory grant can make
a mixed device eligible. A port-only device cannot qualify as a device
with no BARs. Firmware rejects port access and attempts to enable port
decode. The legacy failure paths for genuine resource exhaustion still
apply. Check the actual grants and registered children even when the
allocator reports success.

Keep the Cadence model separate. Its driver programs outbound regions
and consumes the message and identity I/O prefix. PRC0 inherits an end
of `0x6fffffff`. That narrower policy has no equivalent in the generic
x8 recipe. PRC2–4 also describe 48 buses each where generic MCFG
describes 32. Preserve these differences until the alternate driver's
ECAM and outbound behaviour have been qualified together.

Use `--legacy-native` with earlier fixes-enabled FV extractions and
`--legacy-o6` for the older O6 1.2 full replacement. Neither applies to
the new memory-only descriptions. Supplemental upgrades inherit the
native roots. Run `python3 -m unittest discover -s scripts -p test_pci_mmio_allocator.py`
to exercise both CIX allocation paths and the host driver's address scan.
The test simulates GCD grants and device responses. It cannot establish
PXE, successful device transactions or physical aperture coverage.

### CPU tables

The generated FAST_CHANNEL CPU SSDT uses CNTFRQ and each SCMI domain's
sustained kHz/performance ratio for reference performance. Invalid input
withholds that domain's `_CPC`. The PCC path retains its register descriptors.
Run `python3 -m unittest discover -s scripts -p test_firmware_cppc_runtime.py`
to exercise both paths with controlled SCMI data.

Native revision-3 PPTT models a socket-owned 12 MiB DSU cache with Cache ID
1, as well as private caches for each core type. The native MPAM table
binds the DSU allocation controller to that cache. Firmware tables do
not establish Linux cache-sharing maps under CPU hotplug, resctrl behavior,
or equivalent isolation. Check the tables collected from the actual boot.

The ACPI producer marker uses GUID `afd4f104-b31c-4204-9ab2-64d099ec7928`.
Its presence vetoes the packaged Orion archive even if the payload is unreadable
or a version is unknown. The current 16-byte little-endian record contains
version 1 (u32), size 16 (u32) and flags 1 (u64). A future protocol that allows
coexistence needs a different GUID or a compatible extension.

The Orion legacy SCMI transport (`CIXHA006`) is distinct from the Arm
`ARML0001` PCC interface. The legacy `CIXHA008` DVFS child owns the one-cell
performance-domain binding. Keep stock handling for the missing cells on
that child when updating kernel support.
[Arm ACPI for SCMI specification](https://developer.arm.com/documentation/111115/latest/)
· [Legacy discovery on Linux 7.4](https://github.com/cixtech/cix-linux-main/issues/108)

See [Linux and ACPI](acpi-upgrade-coverage.md) for kernel applicability and
the consequences of mixing native and replacement tables.
