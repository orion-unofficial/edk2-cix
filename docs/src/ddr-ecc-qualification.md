# Orion DDR configuration and ECC qualification

## Full-image selection

On a maintained custom target leave `CIX_RELEASE` empty and use `TF_A=auto` or `vendor`. `ENABLE_INLINE_ECC=auto`
keeps the original configuration. Set `false` for a disabled control or `true`
for an experimental vendor-SE request. Both selections require the complete
8 MiB image, including rollback. The `+inline_ecc_false` and `+inline_ecc_true`
outputs include `inline-ecc.json` and omit OTA. Only MemIEcc and the BSET
checksum change in the supplied type-3 configuration. Link ECC, MTE, memory
admission and the vendor priming code remain unchanged.

The ordinary startup script passes `cix_flash_all.bin` to FlashUpdate. The
resident update protocol performs the write. Both CIX full-image loops cover
the DDR slot at 0x3f8000 (1.2) or 0x400000 (1.3) in 64 transfers of 128 KiB.
The corrected updater checks readback. Its presence in the incoming image
does not upgrade the running updater. Verify the applied image independently.
A legacy Setup save can write its own MemIEcc back to BSET. The corrected
Setup path reads the current SPI value before editing. Cold boot and check
the effective configuration before and after any subsequent Setup save.

A request alone says nothing about successful priming. Treat consistent
active vendor configuration as unverified. Positive failure evidence takes
precedence. Readback of a request, capacity loss and a quiet error log cannot
establish correction or full physical coverage. Require independent recovery
of the full image, isolated storage, external logging and explicit approval
for trials. Restore and check the disabled control afterwards.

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
priority-mode gates. Matching request and override values establish
persistence. SE feature selection and subsequent training determine the
programmed state.

Discover type 3 and its extent from the SPI directory. Radxa 1.2.1–1.2.4
place it at `0x3f8000` and 1.3.0–1.3.3 at `0x400000`.
Validate the CDCB blocks before interpreting BSET.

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

`candidate_ecc_status` distinguishes a missing +0x580 row from zero.
It separates Inline CE/UE, Link, writeback and scrub indications and
retains unknown bits. For each indicated Inline bank the decoder uses
the BSP's 40-bit controller address if both words are present. Check
capture validity, interleaving and the actual EFI map before attributing
an event to a physical page. Multiple-event bits supply no exact count.

When a matching CDOB is supplied, the report compares the saved Inline mode
fields with the declared active-channel mask. Complete coverage means every
declared channel has a mode sample. Effective protection remains unknown
without positive priming and protected-range evidence from the same boot.

Run `python3 -m unittest discover -s scripts -p test_inspect_ddr_config.py`
for decoder tests. For the vendor control-flow check on Linux with
Unicorn 2.1.4, use the exact O6 1.2.4 and 1.3.3 images pinned in
`scripts/ci/probe_vendor_inline_ecc.py` or the corresponding CI ZIPs.

```sh
python3 scripts/ci/probe_vendor_inline_ecc.py --legacy "$LEGACY" --later "$LATER"
python3 scripts/ci/probe_vendor_inline_ecc.py --ms-r1 cix_flash_all2_MGP1WSB_20260429.bin
```

## Priming and mode selection

Both Radxa SE generations write `+0x410[25:24]` mode 1, invoke mode-4
priming BIST, then enter mode 3 even after timeout or a nonzero failure
mask. This does not predict how often priming succeeds. The probe runs
the original instructions, then models an interlock at BIST return.
Only a fresh start, completion and pass on every active controller
with zero failure mask allow the final transition. The interlock stops
the emulator on failure. The default vendor SE remains unchanged.

For passive correlation add `--same-boot` only for a single identified cold
boot. Supply the matching flash image, CDOB, fitted capacity, saved
snapshot and controller row type. The decoder distinguishes a request
from `active-unverified` on consistent Radxa modes and geometry. This
allows provisional diagnostics without changing memory admission. Failed,
incomplete and contradictory observations cannot qualify protection.

The independent source experiment in `scripts/experimental/sky1_se`
checks idle state, mode 1, geometry, fresh completion, pass, error status
and acknowledgement before enabling mode 3. A failure halts before CDOB
and AP release. The v1 `OrionPrime` record is 34 little-endian words in
SE SRAM. Decode the stopped simulation's `prime=` hex as binary with
`--se-prime`, the matching experimental BL1, CDOB and `--same-boot`.
`active-verified` in this record refers only to cold initialisation and
mode readback. The controller start and extent do not identify protected
AP pages, prove correction or establish current state after resume.
`OrionEccIrq` keeps the observed masks, last group and saturating group
count per controller before the existing SE acknowledgement. It adds no
MMIO or ownership transfer. The [isolated SE lab](https://github.com/orion-unofficial/edk2-cix/blob/7e9efe9ae8f2889d1c8dc562fdd7cf39a72a7363/scripts/experimental/sky1_se/README.md)
now exercises a versioned, read-only register mailbox in the simulator.
A real AP consumer needs exclusive transport ownership and an independently
bound current boot. Reset, suspend and loss of continuity invalidate the
session. The experimental service has no permanent ABI.

On all four 32 GiB simulator inputs the two-bit drop settings and DDRC
remap windows agree with the 30 GiB low aperture and high alias. The
disabled control places the last 2 GiB above the hole. The Inline trial's
28 GiB data range fits below it. However, the programmed BIST interval
per channel is `[0x20000000, 0x220000000)`. Its last 512 MiB are outside
the first controller window and below the second. Establish whether the
generator uses internal linear addresses or follows the AP remap before
attributing coverage. The saved-register decoder checks CTL555–570 when
available and leaves physical error addresses unresolved.

The later Inline getter reads a stored override. The matching SE enable
and disable helpers at BL1 offsets `0x29768` and `0x297b8` submit 1 and
0 at BSET byte `+0x2b` and propagate the writer result. The model
intercepts that submission. Neither helper configures a detection-only
mode. Inline bypasses the normal training DFS branch. Record the active
FSP, rate and DFS policy.

The optional MBIST caller prints BIST pass and failure lines. Inline
calls the BIST routine directly and discards its result. On both Radxa
paths, after the Inline call (BL1 offsets `0x251cc` and `0x1d0ec`),
the SE copies ECC status `+0x580` to ACK `+0x5a4` and BIST status
`+0x598` to ACK `+0x5bc` before installing the IRQ handlers.
The AP already depends on DDR when it runs. Neither a later status
snapshot nor an optional mode-4 pass line can recover the priming result.

Before training, the cold configuration helpers at `0x1df14` and
`0x1e8fc` clear `+0x410[25:24]` on each active controller even when
Inline is requested. Their Inline-only write of 2 targets the separate
field `+0x41c[27:24]`. The translated
driver names it the Inline ECC bank offset. Its `+0x420` settings enable
read caching and write combining. It separately sets writeback at
`+0x41c[8]` and scrub mode at `+0x494[16]`. None of these establishes
mode 2 semantics, returned-data correction or scrub coverage on Radxa.

The [April MS-R1 update](https://pc-file.s3.us-west-1.amazonaws.com/MS-R1/BIOS/cix_flash_all2_MGP1WSB_20260429.zip)
also ignores a failed return. Missing completion stays in the poll at
BL1 offset `0x265fe` with no local timeout. The probe stops after 64
samples. Its CDCB 1.6 has four four-channel profiles and inherits disabled
ECC defaults. Use board-matched training and geometry throughout.
MetaComputing FML13V04 shares the older Radxa SE window.

The [J721E driver](https://github.com/u-boot/u-boot/blob/ece349ade2973e220f524ce59e59711cc919263f/drivers/ram/k3-ddrss/lpddr4_if.h#L53-L57)
names detection and detection with correction separately. Its
[controller fields](https://github.com/u-boot/u-boot/blob/ece349ade2973e220f524ce59e59711cc919263f/drivers/ram/k3-ddrss/j721e/lpddr4_ddr_controller_macros.h)
include writeback, scrubbing and check-bit XOR controls, but the layout
differs. Sky1 mode 1 is a generation candidate and mode 2 remains a
detection-only hypothesis. Mode 3 is the vendor's final setting.
Disabling writeback or scrubbing cannot establish what a read returns.
Radxa Setup and BSET select disable, enable or inherit. The SE wrapper
tests the feature as a Boolean. Separate modes need an early SE path
with verified semantics. No safe Sky1 injection interface was established.

## Serial evidence

Capture **UART2** from power-on with an independent recorder. In all
three SE slices the logger writes the PL011 at SE `0x440d0000`, shared
with the AP console at `0x040d0000`. With Link ECC off and UART initially
enabled, the AP release tail keeps SE TX enabled and disables RX for
Inline. With ECC off it disables SE TX. The probe exercises that decision,
the IRQ handler and the formatter with synthetic registers. IRQ lines
include `IECC_SBE`, `IECC_DBE` and `ECC_SBE_RD`. A muted handler still
acknowledges the modelled causes. Physical visibility after AP takeover
and during a crash remains unverified.

The examined type-3 quick headers have `+4[30:27] = 0xf`. On the normal
configuration path this falls back to log level 1. The model sees IRQ
messages at level 1 but the Radxa BIST timeout line needs level 3.
Other filters and a full FIFO can suppress output. Preserve raw bytes.
Use `python3 scripts/diagnostics/inspect_ddr_config.py --se-uart uart2.bin`
on a saved raw stream. The decoder reports byte offsets for recognised
lines, distinguishes Inline and Link events, and retains four Inline words
only after a matching, uninterrupted detail line. A BIST timeout alone
does not identify the BIST mode.

For one Radxa boot, add `--check-se-uart` to exit nonzero on missing
or conflicting `[SE_FW]# drv_ddr_init` start/end markers, recognised
DDR initialisation errors, BIST or training failures, or DDRC interrupts
requiring review. Check the raw bytes at the reported offsets. A generic
IRQ can include scrub completion. Zero exit means only that these checks
found no stop indication. The end marker also follows an early return.
Loss of telemetry, unrecognised fragments and attribution across AP
takeover require separate review. Priming and protection remain unknown.

The later SE UART2 setup at BL1 `0x2f044` requests 115200 baud. It
derives the input clock in kHz by dividing 800000 by one plus
`0xa0030008[3:0]` in SE space. The Orion AP assumes 100 MHz. The SE
TX/RX decisions above change software flags only.

On O6, ACPI COM2 uses pads `0x57/0x58` at function 0, GSIV 330 and
APB/function clock IDs 248/265. The FCH reset IDs are 14/6 in that
order. COM2 supplies no reset method or SE arbitration. The AP PL011
library can disable and reprogram UART2 if attributes change. Even with
UEFI debugging on UART3, SerialDxe and SPCR select UART2. The stock
1.2.4 O6 with Linux 7.2.15 and replacement AML used this address for
both earlycon and the SBSA console at 115200. This confirms AP use only.

The AP's `PrePiStart` and subsequent UEFI checkpoints use
`CixBasePostCodeLibMmio` through `SerialPortWrite` and `PL011UartWrite`.
Stock Radxa routes them to UART3. The custom default uses UART2 and
already waits for TX empty and BUSY clear after non-empty writes.
Stock O6 1.2.4 progress output was observed truncated near configuration
initialisation. The cause and any physical fix remain open. EC output
and AP checkpoints cannot establish earlier SE training.

The later [SE crash collector](https://github.com/cixtech/cix_opensource__linux/blob/2ec99ef99058b6dbcf4321975e5958fd216218ed/drivers/soc/cix/cix_dst/se_crash_monitor/se_crash_drv.c)
can report `+0x580` but omits `+0x410`, the CE/UE capture banks, master
summary and ECC mask. BIST completion may already have been acknowledged.
Capture SE UART from power-on because RAM logging starts after DDR
initialisation. A quiet log cannot establish success. Correlate any abort
with same-incident status or logs before attributing it to ECC.

## Expected memory geometry

Both SE generations use the same formula on the four-channel
cold-boot path. `TotalSize` is nominal capacity less one eighth when Inline
ECC is enabled. With MTE disabled, `AvailableSize` equals `TotalSize`.
With MTE enabled, take `L = min(TotalSize, 30720)` in MiB and subtract
`64 + floor(L / 32)` from `L`. The two-channel post-CI path in both binaries
branches around the normal `AvailableSize` writer. Use a separate map
capture for harvested channels. The stock four-channel CONF profiles
(mask `0x0f`) cover 8, 12, 16, 24, 32, 48 and 64 GiB on O6. O6N starts
at 16 GiB. Use the decoder's `--capacity-gib` projection for the fitted
part. Link ECC alone should leave capacity unchanged. On 48 and 64 GiB
the MTE cap hides the entire Inline deduction from `AvailableSize`.
At 32 GiB the visible deduction with MTE is 1984 MiB.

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
34 MiB legacy aperture. Stock 1.2.4 leaves part of that range
unreserved. Inspect its actual map. A kernel AML override cannot create the missing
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

## Exploratory tester sequence

Obtain owner approval and informed tester consent before distribution
or experiments. Keep SE ownership. Use a spare board with independent
recovery and no persistent storage exposed to the test environment.

1. Record fitted DRAM, firmware selectors, full image, BL1/SE, type 3
   and BL33 identities. Prove restoration from two matching SPI reads,
   including Setup, directory and type-3 erase units. A type-7 OTA
   cannot restore BSET. Capture an ECC-disabled cold control.
2. Compare Inline only and the restored control on the same build.
   Hold both Link directions, optional MBIST and MTE off. Verify Setup,
   BSET, the unrelated fields and the cold-boot readback. Capture UART,
   effective mode, CDOB, EFI `memmap` and reservations before OS boot.
3. Prefer positive mode-4 completion and pass for every controller and
   rank. If that record is unavailable, consider an isolated exploratory
   boot only with corroborating training, mode and geometry, working
   telemetry, recovery and data isolation. Stop on any reported failure,
   timeout, unexplained map change, telemetry loss or integrity mismatch.
4. Use a disposable RAM environment. Exercise usable pages including
   high RAM with address, walking-bit and reproducible random patterns.
   Compare checksummed DMA with the same SMMU policy. Reserve firmware,
   live code and test buffers. Capture faults externally. After restoration
   recheck SPI, variables, training, geometry and integrity.

Repeated cold boots and sustained integrity support exploratory use.
For production establish protected ranges and parity exclusions, then
correlate an attributable Inline correction with independently known
data returned from DRAM. Qualify uncorrectable-error containment
separately. Any fault injection needs a safe contract and separate approval.

For Link ECC verify the fitted DRAM revision, per-FSP MR22 and DBI on all
ranks. Qualify each direction, both together and the Inline combination.
Check each MTE/Inline state independently. Revalidate effective state and
geometry across DFS, warm reset and resume before extending any claim.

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

Also require safe repeated disable and enable-before-disable handling
and agreement with Linux patch 72025 on ownership. Unknown capability
must leave the controller unchanged.

## SE identity and DDR interrupt handoff

Identify the executing SE independently of its version. Legacy and later
Radxa SE windows (`[0x1000,0x52000)` in BL1) differ, yet both return
`{0,2,0}` to `0x8200000f`. SMBIOS Type 45 exports the boot inventory at
AP `0x83e01000` (`beta2.0-4888f0b8d582` or `beta2.0-b212f86ffdf4`).
These self-reports need a fresh association with the exact executing
payload and a qualified command contract.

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
[CIX AP IPC client](https://github.com/cixtech/cix_opensource__linux/blob/2ec99ef99058b6dbcf4321975e5958fd216218ed/drivers/soc/cix/cix_ap2se_ipc.c)

The full Radxa DDR initialisation path calls the installer at BL1
`0x1f158` (legacy) or `0x1fb40` (later). It rebuilds the RAM dispatch
slots for active channels and enables the corresponding NVIC lines.
The short return path bypasses this step.

**If a handoff might have executed, an absent or ambiguous reply
forbids both retry and DDR status acknowledgement.** Require independent
proof that the SE handlers have relinquished ownership and a defined
disposition for pending events. Verify that cold-power recovery actually
restores the SE handlers. A [warm reset or resume](https://github.com/orion-unofficial/edk2-cix/blob/114fb20577bcc4038025de4e12bca60e04dd5212/plat/cix/sky1/sky1_pm.c),
kexec or driver reprobe cannot establish restoration. SE restart may
invalidate AP ownership.

## CDOB and controller access

CDOB 1.0 at SE `0x63c00000` maps to AP `0x83c00000` in the DCT0–3
shared EFI Runtime Services Data page. Check producer, lifetime and
both EFI and Linux reservations. Validate the 24-byte record's magic,
version, DDR type, channel mask (`0x0f` or harvested `0x0c`), ranks,
frequency and capacity against the board and map. Aggregate `EccType`
cannot distinguish Inline from Link or attest protection.

Both Radxa SE writers set CDOB byte 11 to 5 for any Inline or FSP2
Link ECC request, otherwise 3. Fixes-enabled SMBIOS Type 16 preserves
3 (None) and reports 2 (Unknown) for every other value. This avoids
advertising single-bit correction for Link alone or after a priming
failure. It leaves CDOB, the memory map and controller state unchanged.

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
before capture. Establish read side effects, mask polarity, capture
latching, overflow and same-bit arrival during acknowledgement. Agree how the AP
handles pending and non-ECC causes on the same controller line.
[CIX vendor DDR handler](https://github.com/cixtech/cix_opensource__linux/blob/2ec99ef99058b6dbcf4321975e5958fd216218ed/drivers/soc/cix/cix_dst/dst_ddr_exception.c)
