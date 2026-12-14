# Orion DDR configuration and ECC qualification

## Offline inspection

Run from the build checkout. Use a board-matched SPI read or release image.
Setup and CDOB are optional. Supply the raw `PlatformSetupVar` data bytes
without the variable export envelope and the exact 24-byte CDOB record.

```sh
python3 scripts/diagnostics/inspect_ddr_config.py --flash stock-or-captured-spi.bin \
  --setup-var setup-payload.bin --setup-layout radxa-1.3 \
  --cdob cdob-record.bin --capacity-gib 32 > ddr-inspection.json
```

Use `radxa-1.2` for the 0xea-byte layout with `MemFreq` at 0x81.
The 0xee-byte 1.3 layout puts `MemFreq` at 0x82. The variable GUID is
`5e5b2abf-599a-4329-baa4-6d6eaaac8bc1` and the expected attributes are
`NV | BS` (0x03). Record the attributes with the original export. For
extracted inputs use `--memory-config` and optionally `--bl1`. A known
SE-window hash associates a BL1 payload with an examined generation.
Use the existing boot-chain validation and exact build receipt separately
to verify image provenance and signing.

The tool checks SPI and CDCB bounds, overlaps, block signatures, additive
checksums and the quick-config FEAT hash. It preserves profile masks and
reports raw BSET overrides, FEAT defaults and setup requests independently.
For these formats, 0xff means inherit for one-byte BSET overrides and
0xffff means inherit for frequency. For the three ECC fields 0 means
disabled and 1 means enabled. A setup/BSET comparison assumes that the
input images came from the same boot configuration and uses the updater's
priority-mode gates. A matching request and override establishes
persistence. SE feature selection and subsequent training determine the
programmed state.

The full-image SHA-256 values in the stock replay manifests identify all
16 reviewed O6/O6N vendor images from Radxa 1.2.1 through 1.3.3. Their type-3
entries contain CDCB 2.0 and pass the offline inspection above. Type 3 begins
at `0x3f8000` on the 1.2.x images and `0x400000` on the 1.3.x images. The
payload ranges from 1488 to 1552 bytes. Discover its extent from each image's
directory and validate its blocks before interpreting BSET. These observations
describe the packaged bytes. Training and real flash persistence require board
evidence.

For an existing CIX crash capture use `--snapshot ddr.txt` or
`--snapshot ddr-einfo.bin --snapshot-format binary` with the extracted
`ddr_einfo` record. Both produce raw offset, type and value triples.
Add `--snapshot-controller-type` only when the capture provider confirms
which row type uses controller byte offsets and supply the matching
recognised BL1. The optional decode reports candidate fields at +0x410
bits 25:24, +0x268 bits 8 and 16 for FSP1, and +0x26c bits 16 and 24 for
FSP2. An Inline mode of 3 matches the final enabled path in the inspected
SE binaries. Link bits require the active FSP, the capture phase and
matching DRAM MR22 for each active rank/channel. Preserve the original dump
and its provenance. [CIX crash snapshot format](https://github.com/cixtech/cix_opensource__linux/blob/2ec99ef99058b6dbcf4321975e5958fd216218ed/drivers/soc/cix/cix_dst/se_crash_monitor/se_ddr.c)

When a matching CDOB is supplied, the report compares the saved Inline mode
fields with the declared active-channel mask. Complete coverage means every
declared channel has a mode sample. Effective protection remains unknown
without positive priming and protected-range evidence from the same boot.

Run the decoder tests with
`python3 -m unittest discover -s scripts -p test_inspect_ddr_config.py`.
Optional `ORION_DDR_TEST_*` paths in the test module accept the exact retained
images indicated by their SHA-256 values. The tests cover raw CDOB and
snapshot decoding with synthetic records. A vendor capture with a confirmed
type map and collection phase is still needed. [Minisforum MS-R1 release image](https://pc-file.s3.us-west-1.amazonaws.com/MS-R1/BIOS/cix_flash_all2_MGP1WSB_20260429.zip)

## Expected memory geometry

The inspected old and later SE use the same formula on the four-channel
cold-boot path. `TotalSize` is nominal capacity less one eighth when Inline
ECC is enabled. With MTE disabled, `AvailableSize` equals `TotalSize`.
With MTE enabled, take `L = min(TotalSize, 30720)` in MiB and subtract
`64 + floor(L / 32)` from `L`. The two-channel post-CI path in both binaries
branches around the normal `AvailableSize` writer. Use a separate map
capture for harvested channels. The stock CONF profiles used for this
table all specify channel mask 0x0f.

| Nominal GiB | Total with Inline MiB | Available with MTE only MiB | Available with Inline and MTE MiB |
| ---: | ---: | ---: | ---: |
| 8 | 7168 | 7872 | 6880 |
| 12 | 10752 | 11840 | 10352 |
| 16 | 14336 | 15808 | 13824 |
| 24 | 21504 | 23744 | 20768 |
| 32 | 28672 | 29696 | 27712 |
| 48 | 43008 | 29696 | 29696 |
| 64 | 57344 | 29696 | 29696 |

O6 has all listed profiles. O6N starts at 16 GiB and omits 8 and 12 GiB.
Link ECC alone is expected to leave these sizes unchanged. On 48 and
64 GiB the MTE cap hides the complete Inline deduction from
`AvailableSize`, while `TotalSize` still reflects it. At 32 GiB the
deduction visible in `AvailableSize` with MTE is 1984 MiB.

Treat `AvailableSize` as the span budget before firmware reservations.
With `A = AvailableSize` in MiB the low range starts at `0x80000000`
and spans `min(A, 30720)` MiB. The high range starts at `0x8000000000`
and spans `max(A - 30720, 0)` MiB. The low range ends no later than
`0x800000000`, exclusive. Audit the complete EFI descriptor map against
both windows, excluding the gap. Check these half-open Orion reservations
against the exact profile and the appropriate EFI memory types.

| Reservation | Start | End |
| --- | --- | --- |
| Secure | 0x80000000 | 0x82500000 |
| Shared, including CDOB at 0x83c00000 | 0x82500000 | 0x84400000 |
| GOP framebuffer | 0x84800000 | 0x85000000 |
| Firmware shared | 0x85f00000 | 0x86000000 |
| GPU when reserved by the profile | 0xbce00000 | 0xbde00000 |
| Audio, Radxa 1.3 family | 0xcde00000 | 0xd1000000 |
| Audio, fixes-enabled Radxa 1.2 family | 0xcde00000 | 0xd0000000 |

The 1.3 audio aperture is 50 MiB. Fixes-enabled 1.2 reserves the full
34 MiB legacy aperture. Stock 1.2.4 does not reserve that whole range;
inspect its actual map. A kernel AML override cannot create the missing
producer reservation or prove prior HiFi5 quiescence.

Check the FD at 0x84400000 and any runtime, ACPI, TEE or profile-specific
allocations against the map and their lifetimes. A 32 GiB board with
MTE off should go from a 30 GiB low span plus 2 GiB high span to a
28 GiB low span with Inline enabled. The firmware DMA ceiling, calculated
as `0x80000000 + (A << 20) - 1`, goes from 0x87fffffff in the gap to
0x77fffffff. Secure/shared and device reservations require independent
checks. The ceiling alone cannot express them. Maintained fixes-enabled
firmware reports separate low and high SMBIOS Type 19 ranges from CDOB
`AvailableSize`, excluding the physical address hole. Use EFI for memory
admission and verify the reported ranges against the actual board map.

## Hardware sequence

Use a recoverable test board with a verified SPI backup. Plan
independent recovery before changing DDR training. Keep unrelated
firmware variables, OS data and boot media out of the experiment.

A 64 GiB Minisforum MS-R1 owner reports silent corruption with ECC off
on both factory firmware and `MGP1WSB_20260429`. The reported failure
matrix includes a generic ARM64 kernel and a separate MTE-disabled run.
With Inline ECC enabled on `MGP1WSB_20260429`, the owner observed
synchronous external aborts at 5500, 4800 and 3200 MT/s. That behaviour
is consistent with detection of an uncorrectable error. The correction
algorithm, successful single-bit correction and the cause of the aborts
remain unverified. [CIX BIOS issue #5](https://github.com/cixtech/bios/issues/5)

1. **Pin the image and recovery.** Start with the exact Radxa 1.3.2
   RELEASE full image for the board. Later compare matched Unofficial 1.3.2
   RELEASE inputs on that board, first using vendor trusted firmware and
   then the older CIX 2026Q1 SE selection. Record board revision, DRAM
   markings and capacity, artifact receipt, BL1/SE-window, BL33, full-image
   and type-3 hashes and all trust/profile selectors. In a matched
   Unofficial pair, keep the source target, compiler, variables backend
   and StandaloneMM choice fixed where supported. Record all required
   trusted-chain changes. Use retained controls where they match and admit
   a matched build only when needed. Keep the stock image as a distinct
   control. The retained 202608 old-SE candidate is offline evidence.
   [Radxa release 1.3.2](https://github.com/radxa-pkg/edk2-cix/releases/tag/1.3.2)
2. **Capture a recoverable baseline.** Take two independently read, matching
   full SPI images and retain the actual type-3 erase unit(s), directory,
   original setup variable and recovery inputs. Check SPI geometry and that
   recovery can restore BSET on this board. The stock 1.3.2 OTA contains
   only type 7, so restoring BL33 alone cannot restore BSET. Keep both
   read and write Link ECC, Inline ECC and optional MBIST explicitly
   disabled. Check MTE off through a supported method or the cold-boot
   CDOB geometry and hold the remaining DDR options fixed. If MTE control is
   unavailable, record that limitation and choose a baseline with an
   observable capacity delta. Save, compare HII/varstore and BSET, cold boot,
   and collect baseline SE and AP UART, CDOB and UEFI `memmap` output.
3. **Change Inline ECC alone.** Save `MemIEcc=1` through HII. Check a
   read-back of the type-3 erase unit against the baseline, the BSET
   checksum, the setup variable and the unchanged other DDR fields.
   If Save forces a reset, intercept it in Setup or the shell and verify
   persistence before a separate full power cycle. Cold boot into the
   UEFI shell. Capture the log
   from power-on through training and record ECC mode, initialization or
   priming completion and errors where emitted. Keep optional MBIST
   disabled. SE internally uses BIST mode 4 for Inline priming. If
   RELEASE omits those messages, record the status as unavailable.
4. **Admit the map before normal OS boot.** Collect CDOB through an
   authorised reader for the shared RAM record and collect the complete
   EFI map. Check both capacities and boundaries against the table,
   all fixed and dynamic reservations, and absence of usable pages in
   the gap or beyond the predicted ends. Stop at an inconsistent write,
   unexpected training or map failure and use the established recovery
   path. On the 32 GiB MTE-off control, require the expected 4096 MiB
   reduction and disappearance of high DRAM.
5. **Exercise the admitted map.** Use a disposable OS and the existing
   board qualification harness. Run CPU memory integrity tests over
   allocated RAM, with coverage of the highest usable low and high pages
   where present. Verify sustained storage/USB DMA with end-to-end checksums,
   GPU allocation and workload, and media/audio paths that use fixed
   reservations. Use equivalent SMMU configuration on baseline and
   candidate. Compare IOMMU faults, DMA mappings or bounce behaviour,
   memory-test failures and device regressions. Capture normal firmware
   DMA workload results where the preboot path is available. Successful
   workloads establish stability and map compatibility. Correction and
   reporting require separate evidence.
6. **Restore and extend.** Restore the explicit baseline through HII and
   verify SPI, BSET, varstore, cold training and both memory maps. If HII
   cannot return to the original state, use the approved exact recovery
   path and verify the saved erase unit. For Link qualification first get
   exact DRAM part, revision, per-FSP MR22 and read/write DBI requirements
   from the vendor. Qualify read Link only, write Link only, then both.
   Follow with Inline plus Link, all four MTE/Inline states, DFS transitions
   and suspend/resume. Capture the firmware's applicable effective state
   and map after each transition. Use separately approved procedures for
   any future fault qualification.

## Firmware evidence needed for an effective-state diagnostic

Ask CIX for the exact controller revision and per-stepping field
definitions, including an agreed vendor capture type and timing. Obtain
the active FSP selector and a supported way to observe MR22 and DBI on
every enabled channel and rank without altering DDR state. Establish which
accesses are permitted at each privilege level, their width and side
effects, clock and power prerequisites, and sampling consistency across
DFS and resume. Prefer a CIX-provided post-training snapshot over direct
host access. The public TRM aperture, ACPI resources and the similar
Denali IP name cannot establish access semantics. [CIX P1 documentation](https://dl.radxa.com/orion/docs/)

## DDR low-power control

Keep the vendor Enabled policy by leaving the bootloader's DDR configuration
untouched. The register state on a particular machine requires independent
evidence. In the recorded CIX 1.2 TF-A source, `CIX_SIP_SVC_SET_DDRLP`
(`0xc2000010`) invokes `sky1_set_ddrlp`. Zero saves controller state and
disables low power. A nonzero argument writes back saved state. The saved
values start at zero, so an unsolicited restore can change the controller
even before the first disable.

The SiP UID, service version and call count do not identify this capability
or its current state. The stock BL31 binaries have their own identities.
Keep the override hidden for these configurations. A future control needs
an identified BL31, explicit read-only capability discovery and validated
save/restore semantics. Probe neither argument of the existing setter.

## SE identity and DDR interrupt handoff

The hashes identify saved payloads. The SE window is BL1 file range
`[0x1000,0x52000)`. The offsets below are BL1 file offsets. Thumb code
at file offset 0x1000 maps to SE runtime address 0x20000000.

| Payload | BL1 SHA-256 | SE window SHA-256 |
| --- | --- | --- |
| Radxa 1.2.4 `Firmwares` | `92fe13e4aee7fe5d18e3cc8a7f693c7d02d0b2d62739c2c031e31b9f1bb6eb5d` | `1df4ec5da0595da2b3fe3d21a411d25b66481eb5127f8b69a4090cc46a26285d` |
| Radxa 1.2.4 `Firmwares2` | `ed15fa1ec411437812af1830816d624138824a1c6bafd64d5400a9da4f969676` | same as Radxa 1.2.4 |
| CIX 2026Q1 `Firmwares` | `04be52c3a0df73fe4461cd5b41a5fe1be0e9d02a3b22cb0dd2514e305f102c74` | same as Radxa 1.2.4 |
| MetaComputing FML13V04 | `6412e4d7ad8472aa71f20c291a1bcc22072413e0c5a3e6ba7b56bce4a254a706` | same as Radxa 1.2.4 |
| Radxa 1.3.2 and 1.3.3 `Firmwares` | `fcddd093649e243b16e0b9f92ec3bec7e68e03fe78fed2c594952f0eefd72f15` | `ec76b91419856f3a76da35afd3ba558a40f525af6c517d7fe4783e7bf96070d5` |
| Radxa 1.3.2 and 1.3.3 `Firmwares2` | `f7472148853fc795b60a4829c26ee64f04173eb14fc24f3eb7c8a42eea5651c0` | same as Radxa 1.3.2 |
| Minisforum MS-R1 `MGP1WSB_20260429` | `7b1e83adddabf774bbab475cc60cc0e5afb6d19c255b19848230717e0a209412` | `a6587fda681a495ad1afdbf3fda3157c68627c506865cb8dd0087045f5c87bbf` |

| SE generation | SE boot inventory string | `0x8200000f` callback | `0x82000011` callback | Register-mailbox dispatch / ACK store |
| --- | --- | --- | --- | --- |
| Legacy Radxa / CIX / MetaComputing | `beta2.0-4888f0b8d582` | `0x2e540` | `0x2ec54` | `0x28570` / `0x2859c` |
| Later Radxa | `beta2.0-b212f86ffdf4` | `0x2e560` | `0x2ec74` | `0x285b8` / `0x285e4` |
| April MS-R1 | `beta2.0-4c559380f5ef` | `0x2e520` | `0x2e608` | `0x2d308` / `0x2d334` |

All three version callbacks return the same 12-byte tuple
`{errcode=0, major=2, minor=0}`. TF-A documents the query on its secure
AP-to-SE mailbox. The SE boot paths build the inventory string at SE
`0x63e01000` using the Radxa literal pool at `0x3904`–`0x391c` or the
MS-R1 pool at `0x194c`–`0x1964`. Radxa 1.3.2 `ShMemLib.lib`
maps `SMEM_VER_SE` to AP `0x83e01000` (128 bytes). `FwVersionDxe`
reads it and exports the SE component through SMBIOS Type 45. This is
a self-reported boot inventory string. Admission needs a supported,
fresh association with the exact loaded payload and a separately
qualified command contract. [CIX TF-A mailbox](https://github.com/orion-unofficial/edk2-cix/blob/114fb20577bcc4038025de4e12bca60e04dd5212/plat/cix/sky1/drivers/mailbox/mailbox.c)

The AP client sends words `8` and `0x82000011` asynchronously and
requests no reply. A queue token can precede delivery. The examined SE
register-mailbox path masks configurable interrupts with PRIMASK,
dispatches synchronously, then raises its generic ACK, including on an
unhandled command. The DDR callback disables 223/225 for two channels
and additionally 219/221 otherwise. It uses NVIC ICER, zeroes the RAM
dispatch slots, and issues barriers. There is no active-handler check,
NVIC pending clear, controller status or mask access, or AP routing
change in this callback. The writes repeat the same local state at a
fixed topology. Retry after ambiguous submission has no supported
semantics. No ownership query or reverse handoff was identified.
Independent proof of relinquishment and a pending-event contract are
required for admission. [CIX AP IPC client](https://github.com/cixtech/cix_opensource__linux/blob/2ec99ef99058b6dbcf4321975e5958fd216218ed/drivers/soc/cix/cix_ap2se_ipc.c)

Later Radxa DDR initialization reaches `0x22b68` via `0x19616`,
`0x1d2dc` and `0x1fb4a`. It installs and enables SE handlers by
active mask and can acknowledge controller status through `0x1d0e8`.
A cold-power recovery check must independently observe restored SE
handlers. TF-A's normal system reset requests a warm reset, and system
resume has a separate SE mailbox path. The PM payloads contain DDR DFS
and retention paths. An SE restart that runs DDR IRQ initialization can
invalidate AP ownership. Reboot, kexec and driver reprobe do not prove
restoration. [CIX TF-A reset and resume](https://github.com/orion-unofficial/edk2-cix/blob/114fb20577bcc4038025de4e12bca60e04dd5212/plat/cix/sky1/sky1_pm.c)

## CDOB and controller access

The SE writes CDOB 1.0 at SE `0x63c00000`. The legacy signature
literal is at `0x1f220`. The later Radxa and MS-R1 writers are at
`0x1fbac` and `0x28f3c`. Radxa maps `SMEM_INFO_MEM` to AP
`0x83c00000`, the DCT0–3 shared page within an EFI Runtime Services
Data allocation. An archived Orion O6 1.2.4 Linux boot lists it as
reserved. On the pilot verify the actual EFI and Linux maps, producer
and record lifetime. Validate the 24-byte record, including magic,
version, DDR type, channel mask, plausible ranks and frequency, and
capacity consistent with the board and EFI map. Prefer the four-channel
`0x0f` case. The vendor two-channel mask is `0x0c`. CDOB supplies
aggregate geometry, and its ECC byte combines Inline and Link policy.
The April MS-R1 DSDT (SHA-256
`a8f27c65aceb30eb32d92946e25e75da073eee17c0b93176554b8085d5fcb321`)
has the Orion DDR and mailbox wiring. The retained MetaComputing DSDT
has the mailbox and lacks the DDR controller devices.

The AP level-high GSIVs 239/242/245/248 map to DDRC0–3 at
`0x0c010000 + n * 0x20000`. Limit mapping to 64 KiB. The second 64 KiB
advertised in each ACPI resource covers another hardware block. SE
word accesses use its `+0x40000000` peripheral alias. The BSP uses
`readl` and `writel`. AP nonsecure permissions, clocks and read side
effects require qualification for every active controller. [CIX P1 TRM](https://dl.radxa.com/orion/docs/CIX-P1-Technical%20Reference%20Manual-Public-font%20Inter-20260521.pdf)

The BSP uses `+0x574` bit 1 as the ECC summary and names `+0x5c8`
as the ECC mask without consulting it. The later SE table at
`0x439ec` and handler at `0x1f950` corroborate `+0x580` bits
0–1 for Inline CE and 2–3 for Inline UE, capture pairs
`+0x438/+0x43c` and `+0x428/+0x42c`, and acknowledgement via
`+0x5a4`. The SE captures before acknowledgement and reads the ACK
register before OR-ing in a cause. The BSP writes its status snapshot
before capture. Confirm mask polarity, capture latching, overflow and
same-bit arrival during acknowledgement with CIX. The multiple bits
indicate coalescing without supplying an event count. Agree how the AP
handles pending and non-ECC causes on the same controller line.
[CIX vendor DDR handler](https://github.com/cixtech/cix_opensource__linux/blob/2ec99ef99058b6dbcf4321975e5958fd216218ed/drivers/soc/cix/cix_dst/dst_ddr_exception.c)

## Inline mode and crash evidence

All three builds clear `+0x410[25:24]` on the disabled path, write mode
1 before Inline BIST priming, and OR in mode 3 after the call on active
controllers. The mode 1 / mode 3 instructions are `0x1fd38/0x1fd7a`
(legacy), `0x20720/0x20762` (later Radxa) and `0x272cc/0x2730e`
(MS-R1). Mode 2 at this offset remains undefined in the evidence.
Model checks of the two retained Radxa SE generations reached mode 3 even
when BIST priming failed or timed out. A mode-3 capture therefore needs
independent evidence of successful priming.
Qualify successful initialization, per-controller read access, codeword
and correction guarantees, range coverage and validity after DFS,
warm reset and resume before reporting effective protection. Basic
controller-level CE/UE reporting has a separate admission gate.

The April MS-R1 AP-watchdog path at `0x17a80` captures through
`0x17c04` and can export a DDR record through `0x17cac`.
Later Radxa has the corresponding capture/export at `0x16080/0x16128`.
The layout has a type-0 local RCSU `+0x408` row and 16 type-1 DDRC
rows for the status and ACK banks, including `+0x580`. It omits
`+0x410`, the CE/UE capture banks, master summary and ECC mask.
Vendor RDR registers a RAM buffer and exports CRC-checked records.
Correlating a synchronous external abort with a DDR UE requires a
same-incident snapshot or SE UART capture. Collection and persistence
across reset need qualification. [SE crash collector](https://github.com/cixtech/cix_opensource__linux/blob/2ec99ef99058b6dbcf4321975e5958fd216218ed/drivers/soc/cix/cix_dst/se_crash_monitor/se_crash_drv.c)
