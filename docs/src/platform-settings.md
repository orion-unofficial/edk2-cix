# Platform settings and limits

These notes describe the maintained custom firmware, particularly the
Radxa 1.3.1 O6 source. Availability depends on the selected board and release.
Experimental menus expose existing platform controls; their presence is not
qualification of every value on every board.

## SMMU and SCMI

Where the vendor source has `ConfigureIortForSmmu`, the experimental menu retains
its global SMMU control. It selects SMMU-bearing versus vendor no-SMMU IORT
contents; PCIe participates when firmware fixes enable its SMMU node. This is
not an independent PCIe-only toggle. Older sources without that consumer do not
receive a nonfunctional control.

`EnableAcpiScmi=0` remains the default. The SCMI parent transport is already
exposed in the inspected ASL; this switch gates legacy CIX DVFS/clock child
devices (`CIXHA008`/`CIXHA009`). Deliberately saved settings are preserved. Do not
interpret the switch as disabling all standard SCMI communication.

The custom ACPI table declares one power-domain argument on the DVFS provider
(`CIXHA008`). This preserves consumer indices such as GPU 0, NPU 8 and VPU 9
on kernels that read the provider's argument count. The parent SCMI transport
(`CIXHA006`) does not provide these domains. Linux 7.4 transport discovery is
a separate kernel issue.
[CIX Linux #67](https://github.com/cixtech/cix-linux-main/issues/67) ·
[CIX Linux #108](https://github.com/cixtech/cix-linux-main/issues/108)

## O6 memory speed

The Radxa 1.3.1 source enables memory-configuration updates. The experimental
menu includes Auto, 6000 and 6400 MT/s, encoded as a sentinel, 3000 and 3200 MHz.
The vendor update driver is binary-only. A menu choice and a saved variable do
not prove that the installed DRAM, board profile or training firmware accepts
the requested speed.

Auto is `0xffff`: leave the frequency override unset and let the board/DRAM IDs
select a profile. The 1.3.1 O6 source contains these upper profile rates:

| Profile | Upper transfer rate |
| --- | ---: |
| Ordinary 8/12/16/32 GiB, plus 32 GiB Hynix | 6000 MT/s |
| 24 GiB HS, 32 GiB x8 HS, 48 GiB HS, 64 GiB x8/Rayson | 5500 MT/s |
| 16 GiB HS and 32 GiB Low | 4800 MT/s |

The source definitions are in O6 `mem_config/RS600/GlobalConfig.c` and
`default/{BoardIdMap,MemBiosSetup,QuickConfig}.c`. They establish profile ceilings,
not the instantaneous clock. DDR training precedes UEFI, and vendor DVFS can
change frequency later. There is no established rule that the selected speed
only takes effect at ExitBootServices.

For a particular board, collect its board/DRAM IDs, cold-boot training log and
actual DDR/DVFS measurements during UEFI and Linux. SMBIOS maximum/configured
speed fields alone are not clock measurements. The
[O6 manual](https://dl.radxa.com/orion/o6/docs/rad-doc-0123_radxa_orion_o6_user_manual__version_0.8_g148a184.pdf)
describes operation up to 5500 MT/s; a universal 6500 MT/s chip rating has not
been established. O6N part specifications must not be substituted for O6.

## DMA and the physical memory gap

The vendor map starts low DRAM at `0x80000000` and places capacity beyond the
30 GiB low bank at `0x8000000000`. The physical gap is not RAM and remains absent
from the UEFI memory descriptors.

`UpdatePcdDmaDeviceLimit` computes a scalar low-base-plus-capacity ceiling that
can fall inside that gap. Its `NonCoherentDmaLib` consumer uses
`AllocateMaxAddress` over actual descriptors, so it cannot allocate the hole.
The current policy conservatively excludes the high bank from this DMA path.
Widening it requires evidence of device address widths and translation paths;
it must not invent contiguous memory across the gap.

## Setup state and boot diagnostics

The corrected 1.2.4, 1.3.2 and 1.3.3 Unofficial initializers accept the current
`PlatformSetupVar` (234 bytes on 1.2.4, 238 on 1.3.x) and the five-byte
`NetworkStackVar`. A missing variable receives defaults. Earlier platform
records inserted fields within the packed structure. Two 221-byte releases
even disagree on the last byte (GPU maximum frequency or EC fan mode). The
222- and 224-byte records have distinct lengths in the retained sources, but
neither is a prefix of the current structure. The initializers preserve these
older records for explicit recovery. A 1.2.4 RTC power failure still resets
recognized platform and network records to defaults. It cannot override a
size or read error. The CPU-idle migration writes Setup before its completion
marker and retries a failed write on a later boot.

A stock 1.2.4, 1.3.2 or 1.3.3 installation can carry a two-byte `RadxaSetupVar`
(UFS power and SCMI). An older stock release used the same name, GUID and
length for CPU frequency and boost settings. Three-byte records have a
similar conflict. The corrected initializer returns `EFI_COMPROMISED_DATA`
and preserves the variable without installing its ready protocol. The ACPI
consumer also rejects incompatible layouts and attributes and uses in-memory
defaults without rewriting that record. A recognized record uses non-volatile
and boot-service access attributes. The thermal-capable firmware upgrades the
verified eight-byte Unofficial layout by retaining every saved byte and
appending the vendor ACPI thermal default. A valid current record needs no
rewrite.

If initialization stops after an upgrade, retain the firmware identity and a
backup of the variable with its name, GUID, attributes and raw bytes before
saving any changes in Setup. These variables have boot-service access only,
so capture them in the pre-boot environment. The known prior firmware can
interpret its own settings. If the operator
chooses fresh defaults, separately authorize removal of the affected variable
through a verified recovery environment. At the next initialization the
corrected firmware recreates that variable. Re-enter settings using their
names on the target firmware. Preserve the rest of the variable store,
including Secure Boot keys and boot entries. This recovery route still needs
board qualification.

Those repairs do not establish the cause of the reported intermittent BDS hang.
The [ACPI and BDS guide](acpi-upgrade-coverage.md#intermittent-bds-hang) describes
which logs and image identities to retain if it recurs. Full image updates,
variable-store changes and Secure Boot enrollment are separate operations.
