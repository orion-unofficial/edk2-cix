# PCIe SMMUv3 qualification on Orion O6/O6N

Keep translation and fault reporting enabled. Coordinate exclusive access
before testing and preserve verified recovery entries. Offline checks
cannot establish physical PCIe isolation or reliability.

## Verify the active route

The fixes-enabled ACPI default maps segment 0 RIDs `0x0000..0xffff`
identically through SMMUv3 at `0x0b010000` and on to ITS. The IORT ID
count encodes the number of IDs minus one. Radxa 1.2.4 already describes
PCIe translation. Without fixes the 1.3.3 root maps directly to ITS for
MSI, which leaves PCIe DMA untranslated by this route.

Check the [Setup policy](platform-settings.md#global-and-pcie-smmu)
and any [kernel replacements](acpi-upgrade-coverage.md). Require one
effective IORT with a valid checksum. The experimental `PIOR` variant
removes only PCIe translation and retains MSI and other mappings.
Radxa 1.3's global disable selects `SIOR` instead. `AcpiSocDxe` presents
the selected variant as IORT.

Trace the route on the running kernel.

1. `pci_for_each_dma_alias()` starts from `(bus << 8) | devfn` and
   accounts for quirks and upstream bridges. Transparent PCIe switches
   normally preserve RIDs. Conventional bridges can introduce aliases.
2. `iort_iommu_configure_id()` and `iort_iommu_xlate()` translate each
   alias and supply the device's IOMMU fwspec IDs.
3. `arm_smmu_insert_master()` tracks SID ownership per SMMU. Same-master
   duplicates are permitted. Cross-master collisions fail. Check
   [duplicate cleanup](https://github.com/torvalds/linux/commit/2888520bdcbe0599cfc77b2fad8dc6c95505a3cb)
   on error and removal paths.
4. `pci_device_group()` considers aliases, ACS and topology. Identical
   device IDs, a shared group or a shared TBU cannot establish a shared
   SID. Distinct SIDs alone cannot rule out peer DMA without ACS.

## Interpret faults

Record all four event words, timestamp and SMMU instance. Word 0 bits
63:32 contain the SID. Decode `0x02` as `C_BAD_STREAMID`, `0x07` as
`F_TRANSL_FORBIDDEN` and `0x10` as `F_TRANSLATION`. A zero address
word can be unused for that event. In [Radxa #24](https://github.com/radxa-pkg/edk2-cix/issues/24),
`0x0000010000000007` has SID `0x100` within the identity range.

Keep three hardware questions separate.

- For the reported 1.2.4 RTL8852BE faults at `61:00.0`, `0x6100` is
  the calculated RID. Compare actual IORT and domains before drawing
  conclusions from a fault-free 1.3.3 boot.
- [CIX #51](https://github.com/cixtech/cix-linux-main/issues/51)
  associates faults on `144d:a809` and `10ec:8126` with ASPM. CIX P1
  TRM section 7.5.6 describes A4 sequencing for L1.1/L1.2. Link wake and
  DTI/TBU state remain hypotheses.
- Simultaneous access to identical SSDs or NICs behind a switch needs
  separate testing, including ordinary fixes-enabled firmware with
  experimental settings off.

IORT `ATS_SUPPORTED` allows negotiation. Check SMMU support,
`pci_ats_supported()`, endpoint ATS, transaction type and STE.EATS.
Do not force translated traffic, bypass unknown streams or assume a
fixed boot SID list covers switch enumeration.

## Read-only collection

From the build checkout on a stable Linux system, collect the basic topology
and boot log before starting a workload. This collector reads system state
without writing PCI configuration, touching MMIO or changing bindings.

```sh
sudo python3 scripts/diagnostics/diagnose_pcie_smmu.py --collect > before.json
```

The command records topology, RIDs, effective IORT bytes, calculated
RID mappings, groups/domain type, ATS/ASPM/L1SS/ACS configuration (`lspci -vv`),
interrupts, boot identity and faults. It also records active ACPI root
associations, table digests, BAR resources, logical ports, per-device disk
counters and network interfaces. Keep captures private. Permission failures
remain explicit.
The optional drgn reader inspects kernel RAM for alias quirks,
calculated alias walks, observed fwspec IDs, installed-master stream IDs,
SMMU identity and STE words, including EATS. It recognises ARM64
6.18.60–6.18.62 and 7.2.15 layouts. Do not bind, unbind, hotplug
or reset devices during this non-atomic snapshot. Keep unavailable fields
unknown. A calculated SID cannot establish the wire SID.

Keep the IORT and event log from the same boot. Live collection rejects
replacement tables and saved logs. An incomplete record retains the event
header and any available words. Do not infer missing fields from a later event.

Use saved data for offline analysis.

```sh
python3 scripts/diagnostics/diagnose_pcie_smmu.py --iort IORT.dat \
    --events dmesg.txt --bdf 0000:92:00.0 --bdf 0000:93:00.0
python3 -m unittest discover -s scripts -p test_diagnose_pcie_smmu.py
```

## Populated O6 on stock 1.2.4

Use the kernel project's verified full-profile staging and one-shot recovery
workflow. Retain the working kernel entry and modules. Require exclusive
access and a working serial recovery contact. Reconnect to a different
boot ID and verify the kernel capture before starting any workload. Stop
on unexpected boot identity, missing devices, failed ownership checks,
storage errors or SMMU faults. Use the known-good entry at the next boot.
If the machine hangs before remote access, stop and arrange power recovery.
Kernel fallback cannot repair damaged firmware.

For the memory-only replacement, join the kernel's `capture-o6-boot.py`
JSON to two `--collect` snapshots around the read-only storage and network
workloads. Supply the previous boot ID and independently pinned kernel
release and Image SHA-256. Run offline from the firmware checkout.

```sh
python3 scripts/diagnostics/check_o6_pcie.py boot.json initial.json final.json \
    --previous "$previous" --release "$release" --image "$image_sha256"
```

This checks the five direct attachments below, SMMU mappings, loaded
tables, memory assignments and command bits. It requires read activity
on each storage controller and two-way traffic on at least one Ethernet
port. Counters include background activity. Verify workload data against
known hashes separately. A bound idle interface has no traffic evidence.

The separate stock 1.2.4 trial at kernel `9e691c0fc` additionally requires
`--pci-trial private-build.json --receipt-sha256 <trusted-digest>`,
release `7.3.9-cix-o6-acpi-fw1.2-arm64-64k-pci-trial` and
the independently verified Image hash. The receipt binds the private
configuration and live kernel notes. The checker pins the complete
18-table name-to-SHA256 map (sorted compact JSON), verifies the loaded
bytes and checks MSI, bridge windows and stable endpoint assignments.
For the stock O6 1.2.4 trial at `9e691c0fc562`, use `--bridge-registers INITIAL FINAL`
with both raw Type 1 captures when lspci omits the range. All five ports
retained Command 0407 and zero I/O registers despite Linux probing and
attempting closure. Forwarding remains unresolved. There were no assigned
port resources. All eight endpoint MMIO BARs occupied restored space.
Wired eg0 traffic and NVMe and SAS reads exercised three endpoints.
The other Ethernet port and Wi-Fi were bound only.
Endpoint I/O decoding and assigned I/O windows fail the trial.
The driver-first control at `a7697ff0c` already passed on both kernel
lines. All five endpoints used command 0x406 with DMA translation and
MSI while the control AML still advertised I/O. A stock trial exercises
the kernel replacement only. Native firmware needs separate qualification.

## Staged hardware gate

On stock O6 1.2.4 with Linux 7.2.15-cix and DSDT, ORIONO6, IORT and PPTT
overrides, all five generic roots had physical nodes. No PRC did. In PCI0
through PCI4 order the devices were SAS3008, Samsung 980, RTL8852BE and two
RTL8126s. All five UEFI low BAR placements in the first MiB moved beyond
the first two MiB. Three network port BARs initially used PCI addresses
`0x1000`, `0x2000` and `0x3000`. All five bridge quirks ran. The HBA
operated with I/O decode disabled. Later passive collection showed HBA
and NVMe reads and traffic on one Ethernet port. These observations do
not qualify PCI port transactions or the whole MMIO span.

First record exact board/revision, switch and endpoint IDs/revisions/firmware,
physical slots, firmware image hash and build receipt/payload pins, kernel
image/config/module hashes and ordered patch inputs. Verify the live IORT.
Require IOMMU groups and translated DMA domains. Reject passthrough.
Capture complete ancestry and both ends of **every** link.

| Stage | Topology | Workload after idle/enumeration admission |
| --- | --- | --- |
| 1 | Each affected endpoint directly attached, one at a time | Read-only storage or network I/O individually |
| 2 | Switch with each endpoint alone, one downstream port at a time | Same individual workload, repeat after idle |
| 3 | Switch with a mixed pair | Each device sequentially, then both concurrently |
| 4 | Switch with two identical endpoints | Each sequentially, then concurrently, exchange ports |

For each stage require five minutes idle, ten minutes sustained I/O per workload
and at least 100 cycles of ten seconds idle and one second traffic. Use
non-destructive reads of approved storage and a controlled network peer.
Record per-device bytes, throughput and errors. Require completed,
active workloads. Stop on faults, AER,
resets, data mismatches, timeouts, SID/group ownership changes or lost
devices. Preserve evidence. Reproduce once with the same inputs only
if safe and approved.

Keep quirk 80070 as the baseline. It affects the two target IDs and
immediate upstream link only. For the first reproducer and stage 4,
compare separately approved normal boots, `pcie_aspm=off`, `pci=noats`
and both. Check LnkCtl/L1SS/ClockPM on every hop because firmware
settings may persist. `pci=noats` does not disable controller DTI.

Require effective mappings, observed software SIDs, raw events, ATS and
link states, and successful individual and concurrent I/O. If the DTI
hypothesis remains, require a documented contract or hardware trace of
RID/SID, transaction type and TBU invalidation/restoration. Qualify
hotplug and suspend separately.

## Optional drgn admission

Use drgn **0.3.0** with the exact kernel build ID, config, unstripped
DWARF vmlinux and corresponding module debug files. BTF alone is
insufficient. Live compatibility still needs target qualification.

For live access require `CONFIG_PROC_FS=y`, `CONFIG_PROC_KCORE=y`,
`CONFIG_KALLSYMS=y`, preferably `CONFIG_KALLSYMS_ALL=y`, and readable
`/proc/kcore` under the target's existing security policy. Require
`CONFIG_DEBUG_INFO=y` with DWARF4 or DWARF5, `CONFIG_DEBUG_INFO_REDUCED=n`
and unsplit debug information (or a complete matching split-debug set).
`CONFIG_PCI`, `CONFIG_IOMMU_SUPPORT` and `CONFIG_ARM_SMMU_V3` must be enabled.
Do not change lockdown, capabilities, sysctls or boot parameters to force access.

Run the read-only admission probe first.

```sh
sudo drgn -k scripts/diagnostics/pcie_smmu_kernel_state.py --probe
```

It checks the kernel release/architecture and required debug types, without
walking devices or interpreting private state. Missing symbols/types or access
errors fail immediately. A passing probe does not prove all member layouts or
atomicity. Reject a false `snapshot_consistent`, which indicates changed
counts, pointers or IDs. Other races may go undetected. Require stable
topology and matching before/after boot IDs.
Failed or incomplete records must not be used to certify SID ownership.

After the probe passes, collect the kernel state and join it to another
collection from the same boot. Keep topology stable throughout.

```sh
sudo drgn -k scripts/diagnostics/pcie_smmu_kernel_state.py > kernel-state.json
sudo python3 scripts/diagnostics/diagnose_pcie_smmu.py --collect --kernel-state kernel-state.json > joined.json
```
