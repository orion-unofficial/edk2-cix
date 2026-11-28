# Orion DDR configuration and ECC qualification

## Offline inspection

Run from the build checkout. Use a board-matched SPI read or release image.
Setup and CDOB are optional. Supply the raw `PlatformSetupVar` data bytes
without the variable export envelope and the exact 24-byte CDOB record.

```sh
python3 scripts/inspect_ddr_config.py --flash stock-or-captured-spi.bin \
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
| Audio | 0xcde00000 | 0xd1000000 |

Check the FD at 0x84400000 and any runtime, ACPI, TEE or profile-specific
allocations against the map and their lifetimes. A 32 GiB board with
MTE off should go from a 30 GiB low span plus 2 GiB high span to a
28 GiB low span with Inline enabled. The firmware DMA ceiling, calculated
as `0x80000000 + (A << 20) - 1`, goes from 0x87fffffff in the gap to
0x77fffffff. Secure/shared and device reservations require independent
checks. The ceiling alone cannot express them. SMBIOS Type 19 also
advertises a linear span based on `TotalSize`. Use EFI for memory admission.

## Hardware sequence

Run only with separate hardware approval. Work on a spare board and
use external recovery or a proven board recovery path. Keep unrelated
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

For the kernel workstream, both Radxa SE generations and the inspected
MS-R1 SE register command `0x82000011`. In the retained images its handler
disables and unregisters SE DDR NVIC lines 219, 221, 223 and 225, with the
two-channel path acting on 223 and 225. The vendor caller sends no payload
and requests no reply. Callback presence establishes SE-side intent.
Completion, pending-event drain, exclusive AP ownership, resume
reacquisition and a reverse handoff need a vendor contract and physical
evidence. Stock DCT0–3 already describe AP GSIVs 239/242/245/248 and
`0x83c00000` shared CDOB. Their 0x20000 controller resource length exceeds
the TRM's 0x10000 per-aperture description. Hand off both facts when
validating resource use. [CIX vendor caller](https://github.com/cixtech/cix_opensource__linux/blob/2ec99ef99058b6dbcf4321975e5958fd216218ed/drivers/soc/cix/cix_dst/dst_ddr_exception.c)

For initial native EDAC, the minimum firmware-related input is effective
Inline ECC state for each active controller, expressed as enabled,
disabled or unknown. Establish the correction-mode semantics and when the
state is valid after initialization and resume. The existing candidate
`DDRC + 0x410[25:24]` may provide that input once its interpretation
and safe access are confirmed. Address decoding, rank attribution, syndrome
and effective Link ECC state can be investigated separately.
