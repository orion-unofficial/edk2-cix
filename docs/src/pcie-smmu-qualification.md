# PCIe SMMUv3 qualification on Orion O6/O6N

PCIe SMMU re-enablement is **not hardware-qualified** by this procedure or
by successful firmware/table compilation. Keep translation and fault reporting
enabled throughout qualification. Firmware flashing, boot-parameter changes,
reboots and hardware stress require separate authorization.

## What the sources establish

The 202608/1.3.2 comparison uses the versioned checkpoint
`source/unofficial/1.3.2/edk2-stable202608`. Resolve the exact commit,
tree and component pins for each comparison. The active 1.3 line moves
independently of this checkpoint.
`CommonDefines.h` enables PCIe SMMU only when the firmware-fixes compiler define
is present. `Iort.aslc` then maps segment 0 RIDs `0x0000..0xffff` identically to
SMMUv3 at `0x0b010000`; its SMMU-to-ITS mapping is also an identity range.
The IORT ID-count field is a count **minus one**, not a SID mask.
With fixes disabled the PCI root maps directly to ITS for MSI; that is not
PCIe DMA translation. The root advertises `ATS_SUPPORTED` in both variants.

Account for the [PCIe Setup control](#setup-control) on experimental
builds and for the global SMMU setting on Radxa 1.3. In
`Platform/CIX/Sky1/Drivers/AcpiSocDxe/AcpiSocDxe.c`,
the globally disabled path replaces the IORT with the generated `SIOR`
table, renamed to IORT with a recalculated checksum. Consequently, neither a
firmware version string nor a build option proves the effective OS mapping.
Kernel ACPI table overrides must also be accounted for.

In the maintained Linux implementations the path is:

1. `pci_for_each_dma_alias()` starts with `(bus << 8) | devfn`, includes explicit
   kernel alias quirks, and walks upstream bridges. Ordinary PCIe root,
   upstream and downstream ports preserve the RID. PCI/PCI-X translation
   bridges can introduce aliases.
2. `iort_iommu_configure_id()` maps each alias through the segment's IORT node;
   `iort_iommu_xlate()` supplies the resulting IDs to the IOMMU fwspec.
3. `arm_smmu_insert_master()` tracks SID ownership **per SMMU instance**.
   Same-master duplicates are accepted; another master's ownership collision
   is rejected. Vendor/device IDs do not participate in this lookup.
4. `pci_device_group()` accounts for DMA aliases and ACS/topology isolation.
   Sharing a group does not prove sharing a SID. Distinct SIDs do not prove
   isolation against PCIe peer-to-peer traffic when ACS is absent.

Thus two ordinary endpoints behind a transparent switch should retain distinct
SIDs even if their vendor/device IDs match. Actual alias quirks, conventional
bridges, a non-identity firmware mapping, or hardware RID/SID rewriting need
separate evidence. No inspected maintained source establishes a Sky1 mechanism
that intentionally collapses all endpoints behind a normal switch. The public
CIX P1 TRM (20260521), chapter 6, describes shared TBUs and DTI; sharing a TBU
does not itself imply sharing a SID. It does not provide the missing PCIe
RID-to-SID/retention contract.

## Separate the failure classes

- Event `0x02` is `C_BAD_STREAMID`; `0x07` is `F_TRANSL_FORBIDDEN`;
  `0x10` is `F_TRANSLATION`. Preserve all four event words, the SMMU instance,
  timestamp and kernel log. Word 0 bits 63:32 contain SID. Other fields are
  event-specific: an all-zero address word alone does not establish DMA to zero.
- [CIX issue #51](https://github.com/cixtech/cix-linux-main/issues/51) records
  repeatable ASPM-correlated translation faults on `144d:a809` and `10ec:8126`
  with firmware 1.2.4. This supports investigating link wake and DTI/TBU state;
  it does not prove a specific sequencing defect. TRM section 7.5.6,
  printed pages 7-35/7-36, associates A4 with L1.1/L1.2 and requires additional
  sequencing, without establishing the corrective sequence for these faults.
- [Radxa issue #24](https://github.com/radxa-pkg/edk2-cix/issues/24) labels
  `0x07` incorrectly. Its quoted raw `0x0000010000000007` has SID `0x100`,
  within the 16-bit identity range. A driver message about covering 25 of 32
  possible SID bits does not establish that this event is a SID-range fault.
- IORT `ATS_SUPPORTED` permits normal endpoint ATS negotiation; it does not
  force STE.EATS for a non-ATS endpoint. Normal Linux gating additionally
  checks SMMU support and `pci_ats_supported()`. The latter respects `pci=noats`.
  A controller's DTI-generated translated traffic could therefore remain even
  with `pci=noats`. Confirm transaction type and STE.EATS, rather than inferring
  them from the presence or absence of an endpoint ATS capability.

The frequently cited `arm,boot-active-sids`, `cix,pcie-ats-override` and ACPI
bypass adaptations are visible in the
[Sky1-Linux downstream patch set](https://github.com/Sky1-Linux/linux-sky1/tree/57e018a398248d7e5e4d798610df79a557c0629f/patches).
They are not present in the examined CIX-main pin or maintained 6.18/7.2 overlay.
The first preinstalls bypass STEs; the override forces EATS_TRANS independently
of endpoint ATS. Neither is an acceptable unqualified import: bypass removes
translation for unclaimed streams, while accepting translated traffic requires
verified controller ownership, address semantics and invalidation handling.
The fixed ten-SID boot list also cannot describe arbitrary switch enumeration.
The maintained ebuilds explicitly exclude CIX's global SMMU suspend and vendor
PCIe driver patches. Do not attribute their behaviour to the maintained driver.

## Upstream cleanup versus shared-SID support

[b00d24997a11](https://github.com/torvalds/linux/commit/b00d24997a11c10d3e420614f0873b83ce358a34)
accepts duplicate SIDs belonging to the same master and is present in both
examined stable sources. Their rollback/removal loops still contain the defect
addressed by
[2888520bdcbe](https://github.com/torvalds/linux/commit/2888520bdcbe0599cfc77b2fad8dc6c95505a3cb):
an uninserted duplicate node can be erased as if it were the tree root,
discarding other SID owners. A backport must initialize empty nodes after
sorting where sorting exists, and skip them in **both** erase loops.
This is relevant to aliasing and lifecycle/error paths, not proof of the
reported steady-state switch or link-power failure.

The [NXP shared-SID RFC v7](https://lists.openwall.net/linux-kernel/2026/10/30/1346)
adds shared ownership, grouping, CD-table and STE lifecycle changes for
constrained configurations such as i.MX95 platform devices. Its standalone
duplicate-cleanup prerequisite is separable. Do not import the shared-ownership
series to explain identical PCIe devices without observing a real shared SID
and validating the hardware contract and isolation implications first.

## Read-only collection

Run these manually on an authorized, stable Linux target. They do not write
PCI configuration, access MMIO, bind drivers or change boot settings. Capture
before and after each phase; keep UART logging during any approved stress run.

```sh
sudo python3 scripts/diagnostics/diagnose_pcie_smmu.py --collect > before.json
sudo drgn -k scripts/diagnostics/pcie_smmu_kernel_state.py > kernel-state.json
sudo python3 scripts/diagnostics/diagnose_pcie_smmu.py --collect \
    --kernel-state kernel-state.json > joined.json
```

The first command records topology, RIDs, effective IORT bytes, calculated
RID mappings, groups/domain type, ATS/ASPM/L1SS/ACS configuration (`lspci -vv`),
interrupts, boot identity and faults. Permission failures remain explicit.
The drgn reader requires matching unstripped vmlinux and module debug types;
it reads kernel RAM only, recording alias quirks, calculated alias walks,
observed fwspec IDs, installed-master stream IDs, SMMU identity and STE words,
including EATS. It supports the audited ARM64 6.18/7.2 layouts. Its live debug
compatibility still requires target qualification. Do not bind/unbind, hotplug
or reset devices while taking this non-atomic snapshot. An unavailable field
must remain unknown; a calculated SID is not a measured wire SID.

Keep the IORT and event log from the same boot. Live collection rejects
replacement tables and saved logs. An incomplete record retains the event
header and any available words. Do not infer missing fields from a later event.

For saved inputs, without accessing the target:

```sh
python3 scripts/diagnostics/diagnose_pcie_smmu.py --iort IORT.dat \
    --events dmesg.txt --bdf 0000:92:00.0 --bdf 0000:93:00.0
python3 -m unittest discover -s scripts -p test_diagnose_pcie_smmu.py
```

## Setup control

With firmware fixes and experimental UEFI settings enabled, `PCIe SMMU`
selects the PCIe IORT mapping. It defaults to enabled. In ACPI mode on Radxa
1.3 it follows the global SMMU setting and is greyed out when global SMMU is
disabled. Radxa 1.2 has no global SMMU Setup control. DT mode hides the PCIe
setting. The versioned variable leaves the existing Setup layouts intact.
Saving a changed value and leaving Setup requests a cold reset. Discarding
the pending edit leaves the stored value and reset state unchanged.

Disabling PCIe SMMU retains PCIe MSI routing and all non-PCIe mappings.
The ordinary fixes-enabled image still needs the identical-endpoint test.

## Staged hardware gate

First record exact board/revision, switch and endpoint IDs/revisions/firmware,
physical slots, firmware image hash and build receipt/payload pins, kernel
image/config/module hashes and ordered patch inputs. Require effective IORT
and a translated DMA domain, not identity/passthrough or missing IOMMU groups.
Capture complete ancestry and both ends of **every** link.

Include the ordinary fixes-enabled configuration with experimental settings
disabled in the identical-endpoint case. Record each endpoint independently
while both are active behind the same switch. Identical device IDs alone do
not establish shared stream IDs.

| Stage | Topology | Workload after idle/enumeration admission |
| --- | --- | --- |
| 1 | Each affected endpoint directly attached, one at a time | Read-only storage or network I/O individually |
| 2 | Switch with each endpoint alone, one downstream port at a time | Same individual workload; repeat after idle |
| 3 | Switch with a mixed pair | Each device sequentially, then both concurrently |
| 4 | Switch with two identical endpoints | Each sequentially, then concurrently; exchange ports |

For each stage start with five minutes idle, then ten minutes sustained I/O
per workload, then at least 100 idle/burst cycles (ten seconds idle, one second
traffic). These are bounded screening thresholds, not a lifetime reliability
claim. Use non-destructive reads of an approved storage target and a controlled
network peer. Retain per-device byte counts, errors and throughput; a hung or
inactive workload is not a passing zero-fault run. Reproduce a failure once
with the same inputs before changing one variable, unless damage or hangs
make that unsafe. Stop on a new fault, AER error, reset, data mismatch, timeout,
group/SID ownership change or lost device; preserve the evidence.

Use the existing targeted quirk unchanged as the initial baseline. On the first
reproducer and on the identical-pair stage compare a 2×2 set of separately
approved boots: normal parameters, `pcie_aspm=off`, `pci=noats`, and both.
`pcie_aspm=off` can leave firmware-established link settings in place; verify
actual LnkCtl/L1SS/ClockPM on all hops. `pci=noats` is not a DTI disable switch.
Do not mask event reporting or use permissive mappings for any comparison.

The targeted 80070 quirk only acts on the two endpoint IDs and their immediate
upstream link; it does not disable root-to-switch or other switch links, cover
other endpoints, establish resume correctness, or prove containment of DTI
traffic. Its direct-attachment observations are insufficient for stage 4.

Before claiming a safe re-enablement path, obtain: matching effective mappings
and observed software SIDs for every device; full raw faults and their timing;
STE.EATS and endpoint ATS state; verified link-state comparisons; successful
independent and concurrent I/O; and CIX documentation or a hardware trace of
RID/SID, translated/untranslated transactions and TBU invalidation/restoration
if the DTI/power hypothesis remains. Suspend/resume and hotplug are additional
gates if those capabilities will be supported. No physical O6/O6N result may
be inferred from source, host tests, table compilation or emulation.

### drgn admission prerequisites

Use drgn **0.3.0** for the planned probe (its PCI helper and Program/type APIs
were inspected); no earlier minimum or live target compatibility is qualified.
The ebuild patch series does not establish the installed kernel configuration
or availability of its debug files. Obtain the exact running kernel release,
image build ID, config and matching **unstripped DWARF vmlinux**, plus matching
module debug files where relevant. A similarly named distribution kernel is
not sufficient. BTF alone is not the qualified input for this reader.

For live access require `CONFIG_PROC_FS=y`, `CONFIG_PROC_KCORE=y`,
`CONFIG_KALLSYMS=y`, preferably `CONFIG_KALLSYMS_ALL=y`, and readable
`/proc/kcore` under the target's existing security policy. Require
`CONFIG_DEBUG_INFO=y` with DWARF4 or DWARF5, `CONFIG_DEBUG_INFO_REDUCED=n`
and unsplit debug information (or a complete matching split-debug set).
`CONFIG_PCI`, `CONFIG_IOMMU_SUPPORT` and `CONFIG_ARM_SMMU_V3` must be enabled.
Do not change lockdown, capabilities, sysctls or boot parameters to force access.

After separate approval, first run this non-invasive admission probe:

```sh
sudo drgn -k scripts/diagnostics/pcie_smmu_kernel_state.py --probe
```

It checks the kernel release/architecture and required debug types, without
walking devices or interpreting private state. Missing symbols/types or access
errors fail immediately. A passing probe does not prove all member layouts or
atomicity. Full records carry `snapshot_consistent`; detected count/pointer/ID
changes invalidate the record. This detects some races, not every concurrent
mutation; stable topology and matching before/after boot IDs remain mandatory.
Failed or incomplete records must not be used to certify SID ownership.
