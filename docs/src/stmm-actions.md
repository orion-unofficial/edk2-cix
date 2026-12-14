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

Preserve the identities of tested inputs, controls and material failures.
A successful candidate run covers only the selected candidate. Verify the
effective changes and requalify any maintained descendant whose inputs
differ. Preserve essential evidence before CI expiry. Recreate generated
outputs from pinned inputs when practical.

## Maintainer procedure for historical release-native inputs

Use `stmm-release-matched.yaml` only for the release-native cases in
`config/stmm-ci.json`. Its preflight and native compilation stages always
leave overall qualification incomplete. For the current shared 202611
component use the supported-firmware workflow instead.

For an approved dispatch, use the exact published build SHA. Check the
selected ref immediately before dispatch. Each job verifies that the
checkout, workflow and requested harness resolve to that commit.

```bash
PUBLISHED_HARNESS_SHA='<full 40-character SHA of the approved published commit>'
test "$(gh api repos/orion-unofficial/edk2-cix/git/ref/heads/build --jq .object.sha)" = "$PUBLISHED_HARNESS_SHA" &&
gh workflow run stmm-release-matched.yaml --repo orion-unofficial/edk2-cix \
  --ref build -f selection=maintained -f stage=preflight \
  -f harness_sha="$PUBLISHED_HARNESS_SHA"
```

Choose `case_key` for one recorded case or leave it blank for all cases
in the selection. Candidate inputs must be available at their recorded
identities. Never substitute a maintained branch tip for a missing object.
Review the applicability report and per-case receipts before choosing
`stage=native-compile`. Ineligible cases block compilation. O6N requires
separate source integration and controls.

The native stage uses the pinned compiler recipe unless the manifest
selects a reviewed compiler image. Platform, source-port and vendor
regressions run before compilation. They stage the legacy header and
DEPEX patch from the pinned 202608 StandaloneMM source and check their
exact bytes. The aggregate rejects missing, duplicate, stale or
contradictory results. The historical native 202411 and 202502 heap
failures and the limited storage coverage of the 202208 boundary
control remain specific to those cases.

For example, the [historical 1.2.4 native compile](https://github.com/orion-unofficial/edk2-cix/actions/runs/47400365972)
produced an FD different from the one in the signed descendant previously
used for transport review. Reusing that descendant's results would have
qualified the wrong payload.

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
redistributor writes and SCR_EL3 restoration. The historical 202608
transport review found the earlier sequences in the reviewed 1.2.4 and
1.3.2 BL31s, including the two stock binaries.
Their SHA-256 hashes are
`aa083218bd9923e4c96df4a5f5d8a0e97dbcb259ca165319821f66f51f67e3f6`
(1.2.4) and `331b6e998e0c398a0df307d70135cb7744ca0366baafbb705fca2db863b9247c`
(1.3.2). Causation of a particular board's deep-resume failure remains
unverified. [Radxa issue 35 and upstream fixes](https://github.com/radxa/edk2-platforms/issues/35)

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
