# Firmware coverage of ACPI Table Upgrades

Firmware and kernel Table Upgrades should provide equivalent platform behaviour
where they can safely express the same contract. Firmware can also act during
early initialisation, reserve memory, and generate tables from hardware and Setup.
The kernel can retain compatibility handling for stock firmware and its own
driver interfaces.

The comparison baselines are the tables shipped with Radxa O6/O6N 1.2.4 and
1.3.1. The kernel profiles are maintained in `gentoo-ebuilds`, under
`sys-kernel/cix-sources/files/acpi-table-upgrade/`. A shipped-table extraction is
not a capture of runtime-generated tables from a booted board.

The evidence below uses release-specific 1.2.4 and 1.3.1 baselines, including
historical 202608 checkpoints. Current primary qualification pairs Radxa 1.2.4
and 1.3.3 with EDK2 202208 and 202611. Historical aliases must pass the same source-binding
and vendor-payload guards; a matching version string does not establish that
all named-release changes are present. See [checkpoint maintenance](source-checkpoint-maintenance.md).

The kernel ebuild composes shared and board/release SSDTs for every profile.
The full profiles replace the DSDT on O6 1.2/1.3 and O6N 1.2, and also replace
the O6 board SSDT. Only the 1.2 full profiles can replace PPTT and optionally
IORT or add the matching MPAM table. O6N 1.3 uses supplemental SSDTs. A stock
overlay and a native custom table may define the same object, including DSUP,
CI70/MMHB or controller properties. Use table upgrades with their matching
stock firmware, or the native custom tables with upgrades disabled.

## Packaged upgrade coexistence

On fixes-enabled Orion O6 and O6N, the firmware publishes EFI configuration
table GUID `afd4f104-b31c-4204-9ab2-64d099ec7928` when native board ACPI
tables have been installed and the boot is using ACPI. Its 16-byte
`EfiRuntimeServicesData` record contains little-endian version
(`u32`, 1), size (`u32`, 16) and flags (`u64`, 1).

This GUID permanently vetoes automatic application of the entire built-in
Orion ACPI upgrade archive. The kernel uses presence alone, without reading the
payload. Unknown, unsupported and malformed versions still veto. Future
versions under this GUID must preserve that meaning. Capability negotiation
with different semantics requires a compatible extension or a separate GUID.
The veto conveys native table ownership. Feature containment still requires
independent comparison. Explicit external ACPI override mode and manual
recovery controls remain available.

Absence preserves the existing admission policy for stock and fixes-disabled
firmware. The producer can also leave the GUID absent if allocating its
record or installing the configuration table fails. Corrected native tables
remain installed in that case. The guarded full profiles still require
allowlisted native table hashes and the required EFI ACPI NVS descriptor.
The dedicated xHCI supplement still requires a verified, selected replacement
DSDT. Supplemental-only profiles have no general no-marker collision check.
For example, the Radxa 1.3.3 / EDK2 202611 O6 fixes-enabled DSDT and
the packaged supplements both define `\_SB.DSUP`, `\_SB.CI70` and
`\_SB.MMHB`. Its fixes-disabled custom DSDT still defines an inactive
`DSUP` object. The stock 1.3.3 O6 DSDT defines none of those objects.

Use `acpi_table_upgrade=off` for fixes-enabled firmware when the matching
consumer or successful veto publication cannot be established and packaged
Orion upgrades are enabled. For fixes-disabled custom firmware, use the same
manual control unless the selected packaged profile has been qualified
against its native tables.

## Coverage with `ENABLE_FIRMWARE_FIXES=true`

| Area | Firmware implementation |
| --- | --- |
| PCIe and IORT | Standard PCIe enumeration, five exact ECAM reservations, PCIe SMMU node/root mappings and corrected HTTU flags. |
| GPIO ownership | GPIO descriptors own reset, power and regulator pins; duplicate pin-group claims are removed while clock pins and rail policy are preserved. |
| Shared Type-C interrupt | O6 PD10 and PD11 share GPI4 pin 8. |
| SCMI mailbox | Separate mailbox/shared-memory windows, 32-bit SHM access, power-unit attributes, CPU-domain lookup methods and the DVFS provider's one-cell binding. |
| SCMI bus performance | CI-700 and multimedia-fabric consumers refer to the legacy DVFS provider at domains 10 and 11. Linux checks their supported OPPs. |
| USB and Type-C | Fixes-enabled firmware retains the Setup-driven generic/vendor USB model and port/role visibility. Only the six verified Sky1 Cadence PNP0D10 xHCI nodes opt in to the stream-context quirk. The kernel full profile adds the equivalent property via its dedicated SSDT. |
| PPTT | The configuration manager and generator use the same fixes PCD. Revision 3 assigns Cache ID 1 to one package-owned DSU cache. Instruction caches omit the data write policy. |
| CPU numbering | Runtime SSDT domain names follow vendor UIDs, physical cores and disabled cores. Performance ordering changes MADT enumeration without changing those identities. |
| CPPC | Select the configured CPPC mode before GICC captures CPC tokens. Enabled modes bind tokens to physical cores; disabled CPPC uses null tokens. |
| Audio DMA | Named AXI clock, DMA1 address translation, no obsolete DMA1/HDA fixed-pool metadata or hard-coded DMA dimensions. |
| DSP and display audio | Channel 8 doorbells alongside channel 9 messages; internal I2S5–I2S9 links do not require debug pins. The 1.3.1 I2S2 pin function remains intact. |
| Graphs | Absolute endpoint path strings and no links from disabled virtual displays. |
| eDP backlight | The brightness table spans all 256 levels, including maximum duty, on maintained fixes-enabled custom inputs. |
| Thermal | O6 EC zone label and 98 °C critical trip; existing zone/trip repairs plus bounded NTC zero-sample rereads and an unavailable result when readings remain invalid. |
| Reboot reason | Read-only registers with the scratch encoding selected from the verified vendor boot-chain reference. |
| GPU coherency | Preserve the native coherent description, matching the maintained kernel replacement tables. The historical experiment's noncoherent override is excluded. |
| DSU PMU and MPAM | The DSU PMU uses GIC interrupt 34. Where packaged, the revision-2 MPAM table describes only the DSU-120 allocation controller at `0x0f010000` and its PPTT Cache ID 1. |
| Discrete TPM | On 1.2 the fixes-enabled DSDT includes the SPI `MSFT0101` device only with `DTPM_SUPPORT`. The build selection does not detect an attached module. The 1.3 DSDT already omits this device. |
| Memory ownership | Reserve the full legacy 34 MiB audio range on 1.2, preserve the vendor 50 MiB reservation on 1.3, and split shared runtime allocations around ramoops. This requires firmware memory handoff changes. |

## Native CPU tables and Linux cache sharing

The dynamic generator retains each enabled core's ACPI UID and selects
geometry by physical core ID. Cortex-A520 has separate 32 KiB L1 caches.
Cortex-A720 has separate 64 KiB L1 caches and a private 512 KiB, eight-way
L2. Private chains end at the core. Walking up to the socket adds the same
12 MiB DSU cache (16,384 sets, 12 ways, 64-byte lines) at relative level
two for A520 and three for A720. This matches the geometry recorded from
CLIDR/CCSIDR with FEAT_CCIDX in the maintained kernel replacement PPTT.
A physical verification needs the register values for each core type.

Fixes-disabled builds retain the processor-only revision-2 PPTT. With
fixes enabled, the dynamic manager installs MPAM only after the revision-3
PPTT succeeds and the dedicated RAW file passes the DSU layout checks.
The MPAM file GUID is `427a981e-c9da-4e89-a183-c73f16eeb2f3`. Historical
builds without that module retain PPTT alone. Check the actual boot's XSDT
and Linux tables separately from the build outputs. Neither table proves
MPAM access, partitioning or effective isolation.

Upstream Linux 6.18 and 7.3 compare equal levels when maintaining each
cache's CPU map. A shared ID alone can therefore leave two disjoint maps.
The maintained kernel patch `20065` permits cross-level sharing for equal
types and matching global IDs on both CPUs, including hotplug removal.
On 7.3 it also selects the highest matching level for the ACPI cache ID.
The scheduler's last-level comparison is a separate path. Verify online,
offline and re-online maps, scheduling domains and workload affinity
independently. A stock 1.2 full table upgrade can supply cache IDs even if
firmware does not. Supplemental-only upgrades leave PPTT unchanged.

## Legacy SCMI and Linux 7.4

The legacy mailbox controller is `\_SB.SCMI` (CIXHA006). Its `_DSD`
references MBX6/MBX7 and SHM0/SHM1, and its `_STA` is 0x0F.
The DVFS and clock child devices return 0x0B when SCMS is enabled and
zero otherwise. DVFS (CIXHA008, protocol 0x13) owns the one-cell performance
domain binding. CLKS (CIXHA009, protocol 0x14) supplies clock references.
The replacement DSDT is the correct place to extend DVFS's existing
`_DSD`. A supplemental SSDT cannot redefine it. Linux's scoped fallback
for missing cells on stock CIXHA008 remains required.

Linux 7.4 adds a separate performance-device creation gate in the SCMI bus.
The legacy CIX port must preserve discovery of the available protocol child
and support stock tables when creating the performance device. Adding a
Device Tree-style property to the controller or inventing PCC channels
would alter the firmware binding. The Arm SCMI ACPI binding discovers a
separate ARML0001 device with PCC subspaces described by PCCT. See
[CIX Linux issue 108](https://github.com/cixtech/cix-linux-main/issues/108)
and [Arm SCMI ACPI](https://documentation-service.arm.com/static/69021ecd02789941c1920ef1?token=#page=12).

The focused contract test can also check a chosen kernel revision. Set
`KERNEL_ACPI_PROFILE_ROOT` to its `files/acpi-table-upgrade` directory when
running `python3 -m unittest discover -s scripts -p test_custom_asl_flags.py`.

To compare compiled 1.2 full-profile tables with the fixes-enabled generator,
set `KERNEL_ACPI_PPTT` to the packaged `PPTT.aml` and, if included in that
profile, `KERNEL_ACPI_MPAM` to its paired `MPAM.aml`. Run
`python3 -m unittest discover -s scripts -p test_orion_pptt.py` with the
standard source refs. The comparison follows each CPU's cache paths,
including the socket-owned DSU, and checks the MPAM resource binding.
It does not establish which tables a running OS selected.

## Intentional differences and qualification

Setup policy remains relevant. The one-time CPU-idle migration enables the
custom default only when no completed migration is recorded. A later deliberate
user disable is preserved. A kernel table replacement cannot reproduce firmware
variable management or earlier power configuration by itself.

The MTE capacity warning is HII guidance only. The kernel can describe
the memory it was given, but its tables cannot select firmware DDR training
or MTE policy. The historical PCIe and USB model controls similarly depend
on firmware Setup. The full kernel profile deliberately uses its generic
Linux device model.

EFI runtime owns the HYM8563 in ACPI mode. Both board SSDTs describe the
level-low GPI4 pin 10 wake event. The AML handler clears the RTC alarm flag
through `ERTC.CAFG`. Linux uses its EFI RTC alarm interface only when the
runtime service mask and GetWakeupTime probe admit it. On O6, a historical
EFI-backed RTC alarm woke one s2idle configuration and storage and networking
recovered. The subsequent deep-suspend test failed to resume. A native I2C RTC
binding requires independent ownership and IRQ evidence. Likewise, a discrete
SPI TPM namespace device is separate from DXE measured boot. Its driver
binding and actual population must be established before exposing it as
working hardware. O6N fTPM uses a separate secured backend and signing path.

The kernel 1.2 clustered display description is an integration candidate.
Its positive display handoff and corresponding reserved memory are separate
qualification requirements. Do not copy it onto firmware that has not
established the same handoff. Preserve the earlier HiFi5/audio memory
reservation. An initrd table repair alone does not reserve that memory.

Firmware maps SCMI domains using the enabled physical cores and selected UID
order. The tests exercise each numbering mode and a disabled-core case. The
kernel profiles retain the native MADT and dynamic CPU SSDT. Their fixed PPTT
and SCMI mappings are for the stock UID order. They cannot supply the native
custom MADT's SPE interrupt entries or regenerate CPPC tokens.

Host regressions execute CPPC repository initialisation with mocked firmware
services for each core order, fixes off/on and disabled/PCC/fast-channel modes.
These checks cover token identity and initialisation order; they do not establish
runtime CPU frequency or power behaviour on hardware. Corrected source selections
need build qualification under their own source identities.

The experimental PCIe SMMU setting selects the native IORT description. A
kernel IORT replacement can reintroduce a mapping the firmware setting
removed. Preserve the packaged-profile veto on fixes-enabled firmware.
Boot and DMA qualification remain necessary for manually supplied replacements.
Successful booting and SMMU enumeration do not establish correct behavior across
all PCIe, suspend or GPU workloads.

The ramoops and fixed-regulator warnings can also depend on kernel support for
ACPI firmware-node properties. Correct tables and reserved memory cannot replace
missing driver support. Collect the actual kernel version, full device errors
and live tables before changing rail policy or suppressing devices.

The reported regulator errors have not been reproduced on the maintained
custom kernel. That investigation is deferred; no firmware rail-policy workaround
is being added. Driver matching through ACPI properties does not itself prove
that a driver can parse those properties. Likewise, correct ramoops reservations
do not supply missing kernel configuration support. If reproduced, retain the
exact kernel source/configuration, bound drivers and live tables before changing
firmware.

## Intermittent BDS hang

The CPU-idle migration runs in DXE, before the reported BDS banner and ESCAPE
prompt. Its write ordering and variable-size handling needed correction, but
there is no evidence yet that it caused the single observed hang.

Migration writes now log entry/status, commit setup before the completion marker,
and retry failed writes on a later boot. Optional migration failures do not abort
setup initialisation. BDS logs bracket logo setup, device discovery/connection,
boot-option refresh and capsule handling. Enable UEFI diagnostics while retaining
the vendor trusted firmware:

```bash
make build \
  RELEASE=edk2-202608/radxa-1.3.1/unofficial \
  ARTEFACT_MODE=custom \
  FIRMWARE_BOARD=O6 \
  FIRMWARE_TARGET=RELEASE \
  FIRMWARE_DISTRO=trixie \
  ENABLE_FIRMWARE_FIXES=true \
  ENABLE_CORE_ORDER=cix \
  ENABLE_EXPERIMENTAL_UEFI_SETTINGS=false \
  CIX_RELEASE= \
  DEBUG_VERBOSE=false \
  DEBUG_PRINT_ERROR_LEVEL=0x80000001
```

The board's RELEASE compiler flags now respect `DEBUG_VERBOSE`; previously they
could disable logging after the custom include enabled it. Targeted setup/BDS prints also work
with `DEBUG_VERBOSE=false` when the `DEBUG_INIT` mask bit is selected. A build
requesting those diagnostics checks that the BDS markers survived in the EFI.
The command above retains ordinary RELEASE compilation. For broader logs,
[logging-only RELEASE](debug.md) can enable selected categories;
[adaptive sizing](debug-layout.md) checks whether a larger BL33 slot is needed.

For another occurrence, retain uninterrupted UART output from reset, the exact
image/build manifest and the previous boot's success/failure history. The last
entry message without its corresponding exit status identifies the next
operation to investigate. No global timeout or automatic reset is added to hide
the failure.
