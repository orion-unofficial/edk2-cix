# Bootloader1 Validation

The public build-branch Makefile checks BL1 inputs before compilation and the
BL1 payload inside completed full flash images before mirroring or installing
them. The same checks cover staged firmware and distributable archives.
Direct invocation of a historical firmware source tree's Makefile does not
include this build-branch gate.

## Build checks

1. **Whole-file integrity, mandatory on every host.** The selected source file
   must match its committed bytes and the reviewed vendor-payload catalogue.
   The packaged BL1 must match the selected source payload. SHA-256 and length
   cover the entire BL1 file, including padding.
2. **Vendor signature verification.** The pinned CIX tool runs natively on
   x86-64 Linux. Other hosts use Docker or Podman with a pinned `linux/amd64`
   container image and the host's configured emulation support. A verification
   rejection fails the build. An unavailable download, executable, container
   runtime, or emulation setup produces a warning and the build continues.

After a successful launch probe, verification failures, crashes, missing
success output and timeouts fail the build. When execution is unavailable
the build still requires an exact catalogue match. Reject every unknown
or changed byte sequence, including locally rebuilt BL1s.

Pin the tool SHA-256 on every use, whether downloaded into
`.cache/edk2-cix/bl1-vendor/` or supplied through `EDK2_CIX_BL1_TOOL`.
Container verification uses read-only inputs without network or hardware
access.

The host writes `bootloader1-validation.json` under
`.cache/edk2-cix/bootloader1-validation/` per source tree, board and
target. Successful builds mirror it alongside the firmware without
changing container-owned directories. Direct validation accepts
`--report`. Check `acceptance_basis` for `approved-vendor-hash-fallback`.
Hosted source qualification and native supported-firmware qualification
require successful execution. Each build runner fetches the proprietary
verifier directly before compilation and rechecks its digest on reuse.
Transient network failures retry the download with bounded backoff.
Only the public ACPICA source archive enters the shared input cache.

Only execution verifies signatures against the reference keys.
Neither check reads board eFuses or establishes board-specific rollback,
revocation or lifecycle acceptance.

## Why both checks are needed

The executable is available from CIX’s
[BL1 tool directory](https://github.com/cixtech/cix_proprietary__cix_firmware/tree/9162ccf45c71b309cf303ec93775f2ffb1ba25bc/common/cix_tools).
It is distinct from this project's portable `cix_package_tool`, `fiptool`, and
later-stage certificate tools.

The published
[production configuration](https://github.com/cixtech/cix_proprietary__cix_firmware/blob/9162ccf45c71b309cf303ec93775f2ffb1ba25bc/common/cix_config/evb/cix_bl1_rsa3072_product.json)
specifies RSA-3072 PSS with SHA-256, but its named public-key files are absent.
The checked-in verification configuration retains that schema and points to
two public keys extracted from the pinned CIX 2026Q1 stock image. The keys are
fixed reference inputs. They are never taken from the candidate being checked.
No private keys are supplied or required for verification.

The vendor verifier can accept changes outside authenticated content,
including trailing bytes. Whole-file comparison rejects those changes.
Keep `Firmwares2` alternatives with different root keys outside this
catalogue.

## Repeat verification offline

Run from the build-branch checkout.

```bash
# Native on x86-64 Linux, emulated container on other supported hosts.
python3 scripts/ci/qualify_bootloader1_signatures.py --download

# Explicitly use an amd64 container, including on an Arm host.
python3 scripts/ci/qualify_bootloader1_signatures.py --download --runner docker

# Check a supplied file or extract and check BL1 inside a full flash image.
python3 scripts/build/validate_bootloader1.py --image /path/to/bootloader1.img
python3 scripts/build/validate_bootloader1.py --flash-image /path/to/cix_flash_all.bin

# Audit retained source refs without executing the vendor tool.
python3 scripts/build/validate_bootloader1.py --check-source-refs
```

The explicit qualification command fails if the tool cannot run: its purpose
is to demonstrate that vendor verification was actually exercised. CI supplies
`--allow-unavailable` to apply the ordinary build policy on its x86-64 Linux
runner: unavailable tools warn, while signature rejection fails. The JSON
report distinguishes these outcomes. CI also runs the mandatory source-reference
audit and regression tests.

When importing a new BL1, review its vendor provenance, qualify it against the
fixed reference keys, and deliberately update `config/bootloader1-payloads.json`.
Do not automatically approve unknown hashes, regenerate keys from a candidate,
or equate successful signature verification with board compatibility.
