# Offline Sky1 SE qualification

This experiment replaces only the SE in a private BL1 envelope. It is
outside the normal firmware selector, replay and release paths.
[HeyMeco open](https://github.com/HeyMeco/edk2-cix-sky1/tree/b4f35820216a0709abca9ccb799820794b466ffa/firmware/se)
declares BSD-2-Clause-Patent and describes a function-by-function
translation of CIX's public debug ELF 2.0.2026W01.01, including generated
DDR and PVT tables. Retain that provenance and review rights before
redistribution. Mbed TLS keeps its own Apache-2.0 licence. No CIX ELF,
private key or compiled firmware is included here.

## Reproduce

Use native Linux storage. The tested Debian trixie arm64 tools were
gcc-arm-none-eabi 15:14.2.rel1-1, binutils-arm-none-eabi 2.44-3+23+b2,
libnewlib-dev 4.5.0.20241231-1, make 4.4.1 and Rust/Cargo 1.85.1.
The build reads pinned Git objects, applies source diffs in order and
checks both complete SE binaries. It never links a binary DDR
island. Choose fresh directories in a private workspace.

```sh
lab=scripts/experimental/sky1_se
git init "$HEY"
git -C "$HEY" fetch --depth=1 https://github.com/HeyMeco/edk2-cix-sky1.git b4f35820216a0709abca9ccb799820794b466ffa
git -C "$HEY" checkout --detach FETCH_HEAD
git -C "$HEY" submodule update --init --depth 1 mbedtls
bash "$lab/build.sh" "$HEY" "$OUT"
cix=$(python3 "$HEY/scripts/open/cix_debug.py")
# FLASH is an unchanged O6 or O6N simulator input, PRIVATE an existing
# ignored directory under .agent-work. Use the pinned CIX verifier.
for policy in 0 1; do
    bin="$OUT/out$policy/se_fw.bin"
    python3 "$lab/qualify.py" --use-pinned-cix-test-keys --se "$bin" \
        --se-sha256 "$(sha256sum "$bin" | cut -c1-64)" \
        --private-output "$PRIVATE/trial-$policy"
    python3 "$lab/compare.py" "$OUT" "$cix" --policy "$policy" \
        --bl1-dir "$PRIVATE/trial-$policy" "$FLASH"
done
```

Policy 0 forces Inline ECC off. Policy 1 requests it in RAM after CDCB
decode. Both keep board and DRAM detection in RAM, reject MTE changes
and deny SE QSPI writes including write-enable. Other boot stages and
existing persistent settings are outside this guarantee. No trial is a
release input.

The public CIX development keys match the retained Chain A verification
keys. The SE binaries are reproducible. RSA-PSS uses fresh salts.
Only the SE slot, its digest and two signatures may change. The vendor
PM, PBL and board configuration stay unchanged. The interpreter loads the
checked ELF directly with a private BL1 overlay on a disposable copy of
the SPI input. Software verification cannot establish ROM acceptance,
fused identity, signing authority or physical handshakes.

## What the checks establish

* The combined DDR, service and suspend trace has one extra divider read
  at repair group 20. Caller tracing identifies the idle watchdog counter
  in `service_idle_entry`. The repair writes and reply agree. Both
  mailboxes reject malformed hash requests before reading the parameters.
  CIX can hash stale input on the short request.
* CIX reuses its SRAM BL1 header for flash writeback. Reloading it adds
  a JEDEC configuration lookup and fuse mirror read at `0xb004015e`.
  On O6N in life cycles 5 and 7 the overwritten QSPI table can cause
  `0x9180` at the next configuration lookup. Restoring only that table
  in a simulator control removed the fault. The read-only builds also
  omit the writeback lookups. The runner checks these differences,
  requires all 18 secure rejection cases to reset and both positive
  cases to run. See [model limits](https://github.com/HeyMeco/edk2-cix-sky1/blob/b4f35820216a0709abca9ccb799820794b466ffa/firmware/se/differences.md).
* The four-channel 32 GiB fixture checks geometry, per-channel BIST
  controls, fresh completion and failure containment. The parallel
  deadline is 500 ms plus 1 s per GiB per controller, an engineering
  budget pending silicon timing. Failure halts before AP release.
  Each channel selects two 3584 MiB ranks from two 4096 MiB ranks.
  The [DDRC test](https://github.com/HeyMeco/edk2-cix-sky1/blob/b4f35820216a0709abca9ccb799820794b466ffa/firmware/se/ddr/MemUtil.c#L111-L148)
  starts at the [first remap base](https://github.com/HeyMeco/edk2-cix-sky1/blob/b4f35820216a0709abca9ccb799820794b466ffa/firmware/se/ddr/MemAddressMapping.c#L57-L96)
  and requests the gross 8 GiB. The selected 7 GiB fits in that 7.5 GiB
  window. The numeric 512 MiB overlap with the gap identifies neither
  check-bit locations nor missing AP pages. The [K3 LPDDR4 example](https://github.com/u-boot/u-boot/blob/ece349ade2973e220f524ce59e59711cc919263f/drivers/ram/k3-ddrss/k3-ddrss.c#L690-L713)
  primes gross capacity from zero with separate ECC range registers.
  Sky1 BIST placement relative to remap, physical coverage, correction
  and detection-only mode remain open.
* The lab-only REE register query returns a single 124-byte snapshot
  bound to a request challenge, compiled source fingerprint and
  boot discriminator derived from BL33 entropy. The emulator fixes
  that entropy for repeatability. The AP requires an independent boot
  identity and exclusive transport ownership. No production FID or ABI
  is assigned. IRQ groups are observed before SE acknowledgement.
  The differential runner feeds both replies into the freestanding C
  consumer and Python decoder. On both Radxa families SocDxe copies
  4 KiB from 0x83e00000 into the SocInfo protocol. `OrionOpenHandoff`
  uses only `SeHandoffData->SocInfo.Rng` at offset 32 for the boot hash.
  `OrionReadMailbox` follows the retained MailBoxLib register sequence
  with ordered callbacks, checks idle and fresh completion, and compares
  two copies before release. An ambiguous transaction quarantines the
  channel instead of forcing ready on timeout.

## AP integration boundary

`OrionAp.c` consumes an exclusive, clocked Device mapping supplied
by its owner. Only DSMC tx4, MBX0 UID 0, channel 10, with message RAM at
the start of the complete resource is accepted. The software test uses
RAM and the pinned SE register ISR with captured service replies. IRQ
delivery, register side effects, power management and ownership are
simulated. There is no device registration in ordinary builds.

On Linux use the CIX mailbox provider and firmware-node references.
Validate the effective resources, claim the entire block against other
clients, retain request storage until retirement and copy both views of
the same 31 words before completing TX or dispatching another request.
The provider must drain its own TX IRQ and quarantine ambiguous requests.
Use kernel I/O accessors in Linux. Keep MBX1 FIFO9, SCMI UIDs 6/7,
DCT interrupts and DDR acknowledgements outside this transaction.
Do not submit the query to a vendor SE. A firmware version string or
successful TX alone cannot identify or qualify the responder.

An early AP owner may pass the first validated v1 frame to a later
consumer without a runtime mailbox. `OrionImportBoot` requires a trusted
digest and challenge obtained independently of the frame, a measured
SE, a matching boot discriminator and an unbroken cold epoch. Seal the
immutable copy before publishing it, never the entropy. No safe unused
slot in SocInfo or CDOB is assumed. Reserving memory and authenticating
the independent context still require a platform producer. This path
needs one early response. With no mailbox at any stage a new signed SE
producer and an agreed handoff allocation would be required.

Invalidate the session before reset, suspend or ownership loss. Require
fresh independent nonces throughout a boot. Preserve the separate pre-ACK
Inline and Link masks and the shared saturating count per controller.
Repeated reads cannot supply EDAC error counts, physical addresses or
proof of returned-data correction. No permanent ABI is assigned.

## Independent vendor-SE control and request

Use an unmodified ZIP and adjacent tester-manifest.json from the frozen
2a64b558dad release. The lab checks both digests and the full image
against the accepted manifest. It never updates the release. Select
one policy per fresh private output directory.

```sh
python3 "$lab/vendor_trial.py" "$ZIP" --policy control-disabled --private-output "$PRIVATE/control"
python3 "$lab/vendor_trial.py" "$ZIP" --policy inline-experimental --private-output "$PRIVATE/request"
# Linux with Unicorn 2.1.4
python3 "$lab/probe_request.py" "$ZIP"
```

Only type 3 BSET MemIEcc and its checksum change. **This is persistent
configuration if installed.** Use full images for changes and rollback.
The ordinary custom selector uses the same BSET checks. Neither lab image is for
distribution. Require separate permission, independent full recovery
including BSET, isolated storage, external SE UART2 capture and the
[DDR trial checks](../../../docs/src/ddr-ecc-qualification.md). Verify
the actual cold-boot settings and restore the disabled control afterwards.

The probe supplies CDCB block lookup and modelled I/O. It executes the
Radxa override import and priming wrapper in the same feature state.
It does not execute the complete boot or fix the vendor's discarded
result. Only a consistent same-boot observation may be treated as
provisionally active. No memory admission or correction claim follows.
