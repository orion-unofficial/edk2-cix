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
The build reads pinned Git objects, applies the three source diffs in
order and checks the complete SE binary. It never links a binary DDR
island. Choose fresh directories in a private workspace.

```sh
lab=scripts/experimental/sky1_se
git init "$HEY"
git -C "$HEY" fetch --depth=1 https://github.com/HeyMeco/edk2-cix-sky1.git b4f35820216a0709abca9ccb799820794b466ffa
git -C "$HEY" checkout --detach FETCH_HEAD
git -C "$HEY" submodule update --init --depth 1 mbedtls
bash "$lab/build.sh" "$HEY" "$OUT"
cix=$(python3 "$HEY/scripts/open/cix_debug.py")
python3 "$lab/compare.py" "$OUT" "$cix" "$FLASH"
```

Supply a full retained O6 or O6N 1.2.4 or 1.3.3 SPI input for emulation.
The interpreter loads the checked ELF directly. The differential test
uses CIX debug firmware on the same peripheral model. It expects no new
differences for ordinary DDR and suspend and exactly six additional
read sites per controller for Inline ECC. The cold-boot suite forces
optional MBIST before priming, injects status and timing faults, and
checks the actual halt path, mode writes, UART, CDOB and IRQ bookkeeping.
A simulator timeout fails the test.

## Private signing

With the pinned CIX verifier already available, the following command
verifies both envelopes in memory. Add `--private-output` with a new
ignored directory under `.agent-work` only to retain private BL1 files.

```sh
python3 "$lab/qualify.py" --use-pinned-cix-test-keys --se "$OUT/out/se_fw.bin" \
  --se-sha256 9c011e38c4eb8cea8a2881aa757534ae1f5a14d7657b9ec00aee3a5a81edc61f
```

The published CIX development keys correspond to the retained Chain A
verification keys. RSA-PSS uses fresh salts. Only the SE slot, its digest
and two signatures may change. The board-specific CDCB stays outside BL1.
Matching public keys and passing software verification cannot establish
ROM acceptance, fused identity, signing authority or physical compatibility.

The wider combined DDR and service tests show a clock-divider read
difference on memory repair group 20. The source now rejects a short
hash request on both mailboxes independent of prior traffic. The CIX
debug reply varies. Secure life-cycle 5 and 7 comparisons also differ
by one read of the fuse mirror at `0xb004015e`. These suites remain
unqualified. See [upstream differences](https://github.com/HeyMeco/edk2-cix-sky1/blob/b4f35820216a0709abca9ccb799820794b466ffa/firmware/se/differences.md)
for the model's crypto and boot ROM limits. The vendor PM and PBL bytes
are preserved. Their physical handshakes and real DRAM training remain
untested.
