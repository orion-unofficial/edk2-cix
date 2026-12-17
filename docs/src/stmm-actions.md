# StandaloneMM qualification workflows

Use the [shared O6 build](standalone-mm.md#building-the-shared-o6-integration)
for current development. The supported-firmware workflow accepts selected
O6 primary and reviewed boundary targets for signed-image checks. It verifies
the certificate chain, component pins and exact StandaloneMM FD embedded in
BL32. These runs produce encrypted evidence.

## What each check establishes

- Input preflight confirms exact source and component identities.
- Native compilation produces a component FD. Compare it directly with the
  FD extracted from the signed image before applying any runtime results.
- A signed-image check binds the selected components to that specific image.
  [Sky1 image checks](release-qualification.md#optional-sky1-emulator-check) stop at an EL3 boundary.
- [Modelled variable and NOR tests](standalone-mm.md#current-qualification-boundary)
  exercise the actual FD with simulated services. Compare ordered flash
  mutations and bytes, including the same interrupted states. A matching
  number of recoveries cannot establish equivalent behaviour.
- Fully linked execution requires initialisation, variable operations,
  close, reopen and subsequent communication through the linked session
  manager. Host-compiled functions and individual handoff probes cover
  only parts of this path.
- Board boot, UART, physical persistence, power interruption, suspend and
  Secure Boot each need separate hardware evidence.

## Offline lifecycle check

On Linux with `python3-unicorn`, a host C compiler, libc headers and
UBSan, use the selected OP-TEE source and matching uncompressed FD.

```sh
python3 scripts/ci/qualify_stmm_lifecycle.py --source "$OPTEE_DIR" --fd BL32_AP_MM.fd
```

This exercises host-compiled OP-TEE session functions and the AArch64
FD with modelled loading, transitions and NOR. Check communication
after close and reopen separately from persistence across a cold start.
Ordinary close can leave the partition alive. Neither this harness nor
reaching the BL32 entry proves linked BL32 initialisation or variable
service operation through the complete secure stack.

With the source NOR service, append `--program-errors` to exercise each
ignored program in a small variable update. The test checks the command
prefix against a successful update and reopens the store from cold.
If retiring the old header fails after the replacement is committed,
`EFI_DEVICE_ERROR` can accompany a durable new value. Verify the stored
value before considering a retry.

Run separately with `--pk-errors`, OpenSSL and `efitools` for authenticated
test PK enrolment and deletion on an empty modelled store. The test uses
disposable keys and checks each ignored program, immediate and cold
readback, and rejection of replay, tampering and a different signer.

The maintained EDK2 202611 `AuthVariableLib` matches upstream. During
boot services, `ProcessVarWithPk` commits PK before `UpdatePlatformMode`
updates the mode and saves the separate `SecureBootEnable` preference.
That last failure propagates even when PK has persisted. [UEFI 2.11
§8.2](https://uefi.org/specs/UEFI/2.11/08_Services_Runtime_Services.html)
requires complete, durable variable updates on success and specifies no
rollback across variables. Check PK and [effective mode](https://uefi.org/specs/UEFI/2.11/32_Secure_Boot_and_Driver_Signing.html)
before retrying. Cold initialisation restores a missing preference to 1
with PK present. After PK deletion a stale 1 leaves `SetupMode=1` and
`SecureBoot=0`.

Append `--verify-images cix_flash_all.bin` with `sbsigntool` and the
reviewed O6 202611 1.2.4 or 1.3.3 DXE payload. The test executes packaged
`Security2.FileAuthentication` after simulated EndOfDxe on fixed media,
using immediate and cold FD readbacks of `SecureBoot`, `db` and `dbx`.
It checks a trusted signer, an unrelated signer, a trusted signer before
and after revocation, and an unsigned PE. The samples never execute.

Add `--vendor-control-fd VENDOR.fd` to compare the pinned 1.3.3 FF-A 1.0
partition on fault-free changes and cold starts from source-service stores.
Two separate negative controls reproduce a **known vendor failure**.
Ignoring just the PK state-byte program yields `EFI_SUCCESS` yet cold
initialisation reverses enrolment or deletion and the corresponding
verification decision. The source NOR readback check catches that drop.
Reproducing the defect does not qualify vendor durability.

## Rehearse a controlled O6 trial

Use a private, decrypted [signed source-service bundle](https://github.com/orion-unofficial/edk2-cix/actions/runs/49670722027)
with `binding.json`, `dedicated.fd` and `cix_flash_all.bin`. The rehearsal
checks the two previously verified 202611 O6 image identities. Use the
Linux dependencies above with the Unicorn 2.1.4 wheel pinned in
`supported-firmware.yaml`. Debian arm64 2.1.1 crashed in `emu_start`.

```sh
mkdir "$OPTEE_DIR"
git archive b4cbc14151695885d190d1dae2aba87c527de697 core | tar -x -C "$OPTEE_DIR"
python3 scripts/ci/rehearse_stmm_trial.py --source "$OPTEE_DIR" --bundle "$BUNDLE"
```

The rehearsal uses synthetic NOR and disposable keys. After six control
boots it drops each program command of the initial authenticated dbx
write in turn. The service must report failure and preserve the previous
policy. A cold restart must still reject retired and tampered credentials.
The authorised retry must persist and resist replay on the next boot.
The packaged verifier checks all four image classes at each boundary.
No key, signed update or bootable output is saved.

For a separately approved physical trial use a consenting tester with
independent recovery, a verified full backup, isolated storage, continuous
UART logging and a disposable variable store. Bind the readback to the
reviewed image and record the running firmware, boot identity, FF-A
initialisation and variable service responses. Keep unrelated experimental
components out. Stop on any unexpected status, reset or readback.

1. Confirm Setup Mode and empty test key databases. Check a unique nonvolatile
   test variable through creation, replacement and deletion. Compare status,
   attributes and bytes immediately and after each cold start.
2. Establish the disposable KEK and db with a trusted recovery and test
   application before enrolling the test PK. Verify PK, SetupMode,
   SecureBoot and the boot-services-only preference independently. Confirm
   trusted image acceptance and rejection of unrelated and unsigned images.
3. Rotate KEK under PK. Reject replay, the retired KEK and a tampered update
   without changing policy. Accept the new KEK's dbx update and reject its
   replay. Verify denial of the previously trusted revoked sample while
   the independent test signer remains trusted. Check immediate and cold
   results again after authenticated PK deletion.
4. Restore and verify the original image, variables and boot policy.
   Power interruption and physical NOR faults require separate approval.

## Historical inputs

Reserve `stmm-release-matched.yaml` for release-native inputs pinned in
`config/stmm-ci.json`. Verify the published harness SHA and each
component identity before dispatch. Preflight and native compilation
alone leave qualification incomplete. Keep 202411/202502 heap failures
and the 202208 control's limited storage coverage scoped to those
inputs. Use the supported-firmware workflow for the shared component.

## Component review boundaries

The maintained OP-TEE port incorporates the reviewed session and
cryptographic corrections. When changing the port, compare against
[the reviewed upstream revision](https://github.com/OP-TEE/optee_os/tree/d92053d2b7a00b22c06284de998a94754d881b63)
and requalify CIX services, handoff, lifecycle and NOR on bound images.
Vendor binaries and historical images require independent evidence.

| Gate | Upstream evidence |
| --- | --- |
| Verify shared TA code before it becomes available to another loader. | [Loader advisory](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-54jj-33v3-rfjm) |
| Protect sessions during open and close, and bound shared-memory cleanup. | [Session lifetime](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-5q7r-j8cx-5phg), [cleanup bounds](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-65w8-6mrg-52g7) |
| Check the REE-FS TA version before accepting a secure-storage bootstrap TA. | [Bootstrap version check](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-q4gh-qp34-v4wx) |
| Enforce the mbedTLS raw RSA input bounds and authenticate the same ciphertext bytes used by AES-GCM decryption. | [RSA bounds](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-gmqx-wv87-4wcp), [AES-GCM correction](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-x5gf-gfcg-g325) |

The maintained TF-A includes the GICv3 corrections for SRE ordering,
redistributor writes and SCR_EL3 restoration. Stock 1.2.4 and 1.3.2
BL31 retain earlier sequences. Their role in deep-resume failure
remains unverified. See [Radxa issue 35](https://github.com/radxa/edk2-platforms/issues/35).

The maintained OP-TEE retains its secure-storage key derivation. Radxa 1.2.x
and 1.3.x use different vendor derivation paths, so replacing the maintained
recipe globally would require backend-specific migration evidence. The stock
1.3.3 TrustZone record's enabled range overlaps the signed BL33 allocation
when interpreted as a flash offset. The maintained source rejects normal
secure NOR storage on the 8 MiB Orion flash. This is separate from the
StandaloneMM variable-store partition.

The source BL31 applies revision-gated A520 and A720 reset workarounds and
disables TRBE on A520 r0p0 and r0p1. The DSU-120 2900952 workaround checks
DSU revision r2p0 and the hardware fix bit. The current OP-TEE dispatcher
does not save or restore EL2 GIC context in BL31. An EL2-context build
would need the A720 3699561 workaround at its `ICH_VMCR_EL2` accesses.
The linked checks establish code inclusion and guards. Physical cache,
tracing, memory stability and suspend/resume coverage remain outstanding.
