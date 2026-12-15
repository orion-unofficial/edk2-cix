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
```

## What proves Inline protection

Both vendor SE generations write `+0x410[25:24]` mode 1, invoke mode-4
priming BIST, then enter mode 3 even on timeout or a nonzero failure
mask. The probe executes the relevant vendor instructions with modelled
I/O. Optional MBIST and the training result cannot attest this step.
The later SE's Inline getter reads a stored override. Inline bypasses
the normal training DFS branch. Check runtime rate through supported
telemetry without forcing a switch.

Require a supported, non-mutating same-boot diagnostic from CIX for the
exact stepping. Record positive mode-4 completion **and pass** on every
active controller across the intended ranks and protected ranges, parity
exclusions, effective mode, active FSP, rate and DFS policy. Source SE
must stop or enter qualified recovery on timeout, failed or missing
results before exposing protected memory to the AP. Mode 3 alone cannot
admit the map. Require non-clearing error telemetry.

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

## Hardware sequence

Vendor-controlled Inline qualification and Linux interrupt ownership
are independent. Neither is authorised by offline results.

1. Admit an exact, recoverable spare four-channel 32 GiB O6 and its DRAM
   profile. Keep stock 1.3.2 RELEASE as the first control. Admit 1.3.3
   separately for the pilot because BL33 differs despite matching early
   payloads. Record the board, fitted parts, full image, BL1/SE, type 3,
   BL33 and all firmware selectors.
2. Require two matching independent SPI reads and proven recovery of the
   directory, Setup variable and type-3 erase units. A type-7-only OTA
   cannot restore BSET. Keep the OS and persistent data isolated.
3. Compare cold boots with ECC off, Inline only (`MemIEcc=1` through HII),
   then restored off. Keep both Link directions, optional MBIST and MTE
   off. At each change verify the Setup payload, BSET checksum, type-3
   readback and unchanged unrelated fields. Intercept automatic resets
   in Setup or the shell before a separate full power cycle.
4. Capture SE and AP UART from power-on, the effective-state diagnostic,
   authorised 24-byte CDOB and complete EFI `memmap` before the OS.
   Require channel mask `0x0f`, the expected 32768 to 28672 MiB transition
   and disappearance of high RAM. Check all reservations and the physical
   gap. Stop before OS boot on any missing or failed evidence, unexpected
   training, persistence or map result. Use approved recovery if necessary.
5. Only on an admitted map, compare CPU memory integrity up to the highest
   usable pages, checksummed storage/USB DMA, GPU, media and audio with
   the same SMMU policy. Compare faults and bounce behaviour. After
   restoring the baseline recheck SPI, variables, training and maps.
6. Require matched bench evidence or separately approved fault tests.
   Demonstrate correction with a known single-bit error, an attributable
   SE correctable event and the original data returned from DRAM.
   Qualify uncorrectable detection and containment independently.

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
