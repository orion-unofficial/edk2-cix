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
In this boot-service path a PK change can persist despite a subsequent
`SecureBootEnable` write failure. Cold initialisation restores a missing
flag to 1 when PK exists. A stale flag of 1 after PK deletion leaves
`SetupMode=1` and `SecureBoot=0`. Check the PK and effective mode before
any retry. These checks do not exercise image verification.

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
