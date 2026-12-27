# Repository maintenance and CI

Use the [contributor guide](https://github.com/orion-unofficial/edk2-cix/blob/build/MAINTENANCE.md)
for repository layout, source work, ref publication, local workflow
reproduction and evidence retention. Use [verify a built image](release-qualification.md)
to interpret the checks for a specific artifact.

The source checks and their tests are retained by minimised exports.

## Qualification policy

`Firmware qualification` runs for every push to `build`, pull request targeting
`build`, merge queue candidate, and manual dispatch. It classifies the complete
candidate range. Documentation and licence changes alone stop after
classification. Source-quality changes can run the source gate with ref
coherence checks. Unknown or firmware-affecting changes run the full set.

- source-model tests, lint, minimised-clone reconstruction, BL1 signature
  checks and [Sky1 emulator self-tests](release-qualification.md#optional-sky1-emulator-check)
- overlay, symlink, and required build-fix checks across every retained
  Unofficial checkpoint
- primary custom targets through public `make build` on Trixie, using RELEASE
  and vendor trusted firmware. O6 covers all combinations of firmware fixes
  and experimental menus. O6N uses fixes on and menus off
- a packaged-image emulator check on a selected O6 control with image and
  bootloader digests
- additional O6 builds on the baseline and maintained EDK2 with Radxa 1.2.4
  and `CIX_RELEASE=1.2`, checking each packaged image and certificate chain
- current-source Trixie builds for O6 and O6N with fixes disabled and
  enabled. The O6 fixes-on job also builds a CIX V1.2 source-signed image
  and verifies certificates and BL1 identity
- exact replay on both boards using the shared EDK2 202208 tools for
  `stock_radxa_releases` and `replay_only_radxa_releases` in the qualification policy

`firmware_qualification_policy` keeps EDK2 202208 and Radxa 1.2.4 as fixed custom
baselines. The other custom axis values come from the deliberately selected
`unofficial_source_policy` line. Promotion
therefore changes the required four pairs together; missing source integrations
fail matrix enumeration. It does not automatically promote discovered tags.
The stock replay list is cumulative: add the promoted Radxa release and its
replay inputs while retaining earlier supported releases. Enumeration rejects a
current custom Radxa version missing from stock coverage, or a stock target
whose base is not its exact vendor ref.

One release-list request binds the pinned versions to package URLs for both
boards. A missing entry gets an exact tag lookup. A missing or ambiguous
package fails resolution. Scheduled and manual runs use the single-tag path.

Hosted builds start with the event commit. Rendering fetches all source tips
and source tags together because the immutable-ref check covers the full
inventory. Source qualification, staged candidates and StandaloneMM ancestry
checks need complete history. Full checkouts bind source names locally.
Remote source fetches have up to three bounded attempts. Local
`act` keeps its existing clone history and resource limits.

To claim full stock coverage at a candidate commit, require a successful
[pinned byte comparison](vendor-replay.md) for
every listed board and release at that commit.

On Mondays at 04:23 UTC, `Deterministic replay` compares rolling Bookworm
against the pinned replay for the selected vendor release and both boards.
It archives the resolved environment, package inventory and strict comparison
results. The pinned production environment stays in use after a rolling failure.

The stable `Qualification summary` job reports the result of every gate and
fails if any required gate failed. Branch protection should require that job,
not a matrix child whose displayed name may change. A run qualifies the
candidate tip represented by that run; it is not a claim that every historical
commit was independently built.

See the [checkpoint maintenance guide](source-checkpoint-maintenance.md) for
overlay completeness, release-specific interfaces and validation limits.

Pull-request runs are cancelled when superseded. Published build pushes,
manual builds, exact replays, and current-source matrices are not cancelled by
newer runs, so a later update cannot erase qualification of an already
published candidate. The reusable replay and current-source workflows omit
their own concurrency groups: the calling firmware-qualification run owns that
policy, avoiding a caller/callee concurrency deadlock. A direct dispatch with
no concurrency group is also allowed to finish independently.

`Build documentation` runs when its inputs change and deploys Pages only from a
push to `build`. Pull requests, merge-queue candidates, reusable calls, and
local `act` runs build and archive the site without deploying it.

Broader coverage uses deterministic source checks and targeted builds at
compatibility boundaries. A claim that either board boots requires physical
testing.
Use the supported firmware workflow's explicit secure-world cases for
signed-image binding and certificate-chain checks. These cases upload encrypted
evidence for authorised retrieval.

## Build-branch qualification

The source-quality job checks the source and build tooling. It can run
without compiling firmware or producing a new image. Look at the executed
jobs and their artifact receipts before attributing build evidence to a
commit. The `Build documentation` workflow renders this handbook.

The extended regression coverage includes:

- atomic publication and immutable-source-ref safeguards;
- event-driven qualification, matrix, concurrency, and documentation-deployment
  policy;
- upstream-monitor coverage and date-coupled source selection;
- native execution of the selected custom updater and setup callbacks with
  allocation, I/O, malformed-variable and readback failures injected;
- native PPTT cache-attribute checks against the selected ACPI structures; and
- configuration-protocol entry bounds, typed writes, allocation and installation
  failures, including requests through copied entry descriptors, invalid parser
  arguments and parser-buffer cleanup.

The native C tests use compiler warnings as errors and address/undefined-behavior
sanitizers. A source/header fingerprint groups identical retained variants and
runs the checks once for each distinct interface, including the legacy FMP and
ACPI 6.3 paths. They complement real firmware builds; they cannot prove the behavior
of binary flash utilities or establish successful booting.

### Warnings and audit differences

Custom builds retain compiler warnings as errors and fatal AutoGen warnings,
with the existing toolchain exceptions. The AArch64 `-Wno-lto-type-mismatch`
exception is also present in [EDK2's tool definitions](https://github.com/tianocore/edk2/blob/edk2-stable202608/BaseTools/Conf/tools_def.template):
mixed BASE/XIP and DXE alignment options can trigger this diagnostic for identical
GUID and packed-data declarations. It also disables that diagnostic for genuine
cross-object type mistakes; a passing link is not proof of LTO type correctness.
Keep the existing module contexts and alignment rules when investigating it.

Exceptions for variables used only by disabled debug macros and the intermediate
ELF's RWX segment remain explicit in the source build recipe. Upstream quiet mode
may suppress identified vendor diagnostics to preserve reproducible source and
artifacts; unknown warnings and errors remain visible. `V=1` exposes command
output, while `DEBUG=1` also exposes orchestration diagnostics.

ACPI and final-FV audit failures print a bounded list of changed fields and
retain the full differences in their JSON report. FFS entries are matched by
GUID so an inserted module does not make every following module appear changed.
These diagnostics do not relax the existing baseline comparison.

The local `act` commands for each build-branch workflow are documented in the
root guide. `make docs-build DOCS_BUILD_MODE=container` is the faster local
check when only documentation changed.

## Validation

Run the same checks locally before publishing a maintenance change:

```bash
make test
make lint
make docs-build DOCS_BUILD_MODE=container
```

Run the source-specific checks listed in root `MAINTENANCE.md` when a candidate
changes source refs, render logic, manifests, or CI.

## Extended signed and source matrix

The manually dispatched supported-firmware workflow takes an `edk2_release`
and, optionally, exact `build_keys` from that shard. Both boards are exercised
with the required standard and boundary configurations; the selected keys
limit the builds covered. Inspect the planned matrix on the exact checkout
and verify the harness identity before dispatch. The artifact validator
checks that the recorded rendered tree and firmware reports match the
selected source and image.

See [StandaloneMM qualification](stmm-actions.md) for workflows covering
trusted components. Use the [contributor guide](https://github.com/orion-unofficial/edk2-cix/blob/build/MAINTENANCE.md#how-do-i-publish-a-source-model-update)
for source publication and retention of the evidence.
