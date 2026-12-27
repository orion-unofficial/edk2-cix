# Source checkpoint maintenance

Source checkpoints must reconstruct the named vendor release with a compatible
EDK2 uplift and complete custom overlays. Rendering or compilation alone does
not prove release fidelity. Keep source metadata, dependency checks and actual
build qualification together.

## Source changes and orchestration

Keep CI, source rendering, publication, host cache management, report collection
and regression orchestration on `build`. Propagate a helper into retained
Unofficial refs only when it executes inside the rendered firmware tree or is
compiled into firmware. Direct source-tree builds must retain their packaging
and signature guards; an outer output-copy check cannot replace those guards.

Select destination refs explicitly. Before importing a missing topic, compare
patch equivalence and classify it as already represented, release-specific,
obsolete, superseded or genuinely absent. Preserve imported vendor/component
bytes, checkpoint ancestry, required refs and protected compatibility tags.
See root `AGENTS.md` and `MAINTENANCE.md` for the ref and publication rules.

Use the campaign inventory for every fix. Check retained Radxa sources
against each supported EDK2 base, including point releases. Exercise
`maintained_lifts` in focused tests, deduplicating equivalent inputs after
resolving overlays. The former line tip uses the maintained checkpoint
selector for these checks. Preserve its historical selector separately.
Prefer shared fixes and test actual capabilities on both sides of transitions.
Retain an exception only while its implementation or replay contract requires it.
A smoke test of every lift complements signed builds at affected boundaries.

## Overlay completeness

EDK2 can resolve an INF from `src/` but select its module directory from a custom
overlay. Every referenced module sibling must therefore exist in the selected
overlay, including secondary application INFs and C sources. Byte-identical
companions should be symlinks to the matching imported files.

`scripts/ci/check_source_build_inputs.py` checks retained Unofficial refs,
using each maintained checkpoint or active line selected by the source model.
Manifest and lifecycle checks validate its identity and recorded provenance.
Other retained refs remain in the audit,
including normal and experimental overlays. It checks sibling INFs, symlinks,
literal DSC/FDF dependencies, package declarations, ASL headers, toolchain
selection and retained build contracts. It does not fully evaluate EDK2
conditionals or macro-generated paths; real compilation remains necessary.

The PCI option-ROM blacklist regression (`python3 -m unittest discover -s scripts -p test_pci_option_rom.py`)
compiles the production enumeration function and blacklist with synthetic PCI
topologies and a stub ROM loader. It checks opt-in per-function isolation and
fixes-disabled vendor behaviour. The default test fixture is the historical Radxa 1.3.2 /
EDK2 202608 checkpoint; use `SOURCE_TEST_REPO` and `SOURCE_TEST_REF` to select an
isolated candidate. Firmware builds and physical option-ROM qualification remain
separate checks.

## Release-specific interfaces

Preserve the selected EDK2 release's interfaces rather than copying a modern
implementation over every historical checkpoint. The structural checks include:

| Interface | Compatibility boundary |
| --- | --- |
| SMBIOS cache fields | Integer representation through 202508; struct representation from 202511 |
| LTO library and CPC namespace | ArmPkg GccLto and Arm CPC through 202405; newer location/namespace from 202408 |
| Vendor PSD type | `AML_PSD_INFO` before 202402; `CIX_AML_PSD_INFO` from 202402 |
| ArmLib, toolchain and capsule dependencies | Follow the selected base's paths, GCC/GCC5 tag and package availability |
| MPAM and console helpers on 202208 | Explicit custom compatibility header and older supported libfdt entry points |
| Console device-tree API | Public `libfdt.h` through 202505; `Library/FdtLib.h` wrappers from 202508 |

The Radxa 1.3 structural preflight rejects linker paths without the matching
AArch64 LTO archive. Custom DEBUG and RELEASE overrides must use
`BaseTools/Bin/GccLto` from EDK2 202408; older bases use
`ArmPkg/Library/GccLto`. Keep this correction inside the custom-mode gate.
`scripts/tests/test_source_lto_flags.py` executes the retained Make recipe for both
targets and firmware-fix states, and verifies that upstream mode adds no custom
overrides. Its optional `SOURCE_LTO_CANDIDATES` JSON list and `SOURCE_TEST_REPO`
variable allow maintainers to check unpublished candidate commits.

From EDK2 202508, the experimental `ConsolePrefDxe` overlay must use the public
`FdtPathOffset`, `FdtDelProp` and `FdtStrerror` interfaces from
`Library/FdtLib.h`. The older public `EmbeddedPkg/Include/libfdt.h` is absent;
the private copy inside `BaseFdtLib` is not a driver include directory. The
structural preflight checks this against the selected tree's headers and rejects
calls to removed interfaces before compilation. This migration preserves the
console handoff policy and applies only to the custom experimental overlay.

The 202208/1.2.4 and 202208/1.3.1 custom checkpoints start from their matching
Radxa sources. A generic older checkpoint plus a new version string is not a
valid replacement. Input provenance and exact vendor-payload checks reject
such aliases before they can produce a misleading firmware label.

## Uplift checkpoints to a new EDK2 base

Use the [EDK2 stable-release uplift](https://github.com/orion-unofficial/edk2-cix/blob/build/MAINTENANCE.md#upstream-edk2-stable-release-uplift)
to create a checkpoint for one Radxa release or enumerate all maintained
release pairs. A historical line can receive checkpoints independently of
its former development tip. After qualification, use `PROMOTE_EXISTING=1`
to select an existing checkpoint for an active line.

## Correct a checkpoint

Prepare and validate a descendant containing only reviewed source changes, then
use the integration entry point, for example:

```bash
make integrate-source-release \
  TYPE=unofficial RELEASE=1.3.1 EDK2_BASE=edk2-stable202608 \
  REF=<reviewed-descendant> ALLOW_REPLACE=1 WRITE=1
```

Without `WRITE=1`, this is a dry run. Non-descendants and checked-out checkpoint
branches are rejected. The original object remains an ancestor and is recorded
as `maintenance_base_object_id`; this command does not move a development line.

Use the same guarded correction for an already recorded project-generated
Radxa port. The command takes the materialised descendant directly.

```bash
make integrate-source-release \
  TYPE=vendor VENDOR=radxa RADXA_SOURCE=port RELEASE=1.3.2 EDK2_BASE=edk2-stable202605 \
  REF=<reviewed-descendant> MATERIALISE=0 ALLOW_REPLACE=1 WRITE=1
```

The port correction preserves the original port and its derivation fields.
Correct and verify the matching Unofficial checkpoint separately.

Refresh affected generated caches and manifests, run the qualification gates,
and publish matching source refs with the build metadata using the coordinated
publication workflow in `MAINTENANCE.md`.

Rendered-tree expectations must include release-metadata transformations, even
when a generated cache branch is absent. Hash the final rendered tree rather
than reusing the input checkpoint's tree hash.

### Maintained StandaloneMM component

The shared StandaloneMM component has its own source history. Advance
the 202611 component with a reviewed descendant and matching
`config/refs-cix.json` metadata. Leave the historical 202608 component
pinned for its own checkpoints.

```sh
make integrate-source-release TYPE=unofficial COMPONENT=standalone-mm \
  EDK2_BASE=edk2-stable202611 REF="$reviewed_descendant" ALLOW_REPLACE=1 WRITE=1
```

This form requires an explicitly mutable `unofficial-component` record. It does
not move firmware checkpoints or development lines. Publication also checks
component ancestry and sends its ref with the build metadata in the same atomic
transaction. Rewinds and unrelated replacement histories remain rejected.

### Maintained trusted components

Use `source/unofficial/cix/<cix-release>/<component>/<arm-release>`
for the maintained component. OP-TEE uses `3.17.0` and TF-A uses `v2.7`.
Each suffix names the upstream base in `base_ref`. The CIX release names
the platform donor in `vendor_ref`. StandaloneMM follows its actual EDK2
base in `source/unofficial/stmm/edk2-stable202608` or `edk2-stable202611`.

In `config/refs-cix.json`, `secure_world_profiles` binds each role explicitly.
The 202611 profile uses both maintained CIX components and the 202611 MM.
The legacy profile pairs the frozen OP-TEE at
`source/unofficial/history/cix/1.2/op-tee/3.17.0` with the 202608 MM.
This preserves the earlier 3.17.0 tip and its qualified pairing. Historical
recipes still use their recorded object IDs. The two former CIX refs ending
in `edk2-stable202611` are frozen for existing consumers.

Independent TF-A follows the profile specified by `independent_tf_a`.
The embedded producer still uses the original string in its cache and
receipt format. Resolve the source through the profile and verify the
rendered tree and content digest. The receipt string alone cannot identify
a revision.

A new upstream line needs its own base, reviewed component record and
explicit profile selection. Adding a version must never change an existing
selection implicitly. Keep a separate immutable `source/port/cix/**` only
for a distinct reviewed port needed independently of maintained work.

#### Updating a maintained line

Use the same descendant-only operation for an existing maintained CIX OP-TEE
component, selecting its CIX release and Arm base explicitly:

```sh
make integrate-source-release TYPE=unofficial COMPONENT=op-tee VENDOR=cix \
  RELEASE=<cix-release> ARM_BASE=<arm-release> \
  REF=<reviewed-descendant> ALLOW_REPLACE=1 WRITE=1
```

For TF-A use `COMPONENT=tf-a VENDOR=cix RELEASE=1.2 ARM_BASE=v2.7`.
The target must descend from the recorded upstream base.
It must have exactly one `unofficial-component` record in `refs-cix.json`
with an explicit `immutable: false`. The live commit and tree must match that
record. The candidate must retain the old component as an ancestor and contain
the applicable platform sources (the StandaloneMM loader for OP-TEE).
Qualify ABI and firmware compatibility independently. Without `WRITE=1`, neither the ref nor the manifest changes.
Write mode uses an exact ref lease and restores the manifest if the ref update
fails. It leaves vendor/base refs, firmware checkpoints, compatibility tags and
qualification state unchanged. The normal coordinated publication and exact
descendant qualification requirements still apply separately.

### Maintained checkpoint branches

Integrate fixes into their named release checkpoint with the descendant-only
workflow above. Import active development changes into the configured
`source/unofficial/<line>/current` branch. A checkpoint update does not require
a separate current correction or identity alias. Keep historical EDK2
compatibility branches in their own lineage and carry applicable topics into
them explicitly; they are not aliases for a particular Radxa checkpoint.

Do not create permanent per-fix `source/unofficial/corrections/**` branches.
Maintain the named source parents directly. Export omits the obsolete correction
namespace; source validation and publication reject remaining correction refs.
The publisher never deletes source refs. A future source-model migration must
prove replacement trees and obtain the required authorization for removal.
Keep migration evidence outside the published build tree, and update live source
pins in place rather than introducing identity aliases or mapping ledgers.

Run the source-policy and lifecycle checks, release-input checks,
`make verify-build-matrix`, `make verify-manifest-integrity`, actual rendered-tree
verification and minimised-clone reconstruction. For a ref migration, compare
all selected rendered tree IDs before and after and prove all retired objects
remain reachable before removing refs. Publish with the default dry run of
`make publish-source-update`, then `make publish-source-update WRITE=1` and
`make check-remote-source-coherence`. These checks establish source preservation;
firmware runtime behavior still requires hardware qualification.

Publication to `https://github.com/orion-unofficial/edk2-cix.git` or
`https://orion-unofficial@github.com/orion-unofficial/edk2-cix.git` checks the attribution
of commits newly introduced to the destination,
including commits behind pending source branches and tags. The check uses the
effective push URLs, including explicit push URLs and Git URL rewrites. Commits
reachable only through staged qualification branches are still checked. Other
previously published history is excluded. The check fetches missing advertised
objects without creating local or tracking refs.
For pending immutable TianoCore EDK2 base inputs, the publisher also verifies
the commit and tree in `config/refs-edk2.json` against the public stable tag
(peeled for annotated tags). For `edk2-platforms` and `edk2-non-osi`, it
repeats the recorded master selection at the matching tag's committer time.
These queries use the canonical TianoCore HTTPS repositories. A missing ref,
redirected Git URL or inconsistent pin aborts the transaction. Commits
reachable from the verified input keep their original attribution. Reconstructed
vendor and local integration commits still undergo the ordinary identity check.

Shallow clones must fetch complete history before using the check.
For commits subject to the attribution check, both emails must be `orion-unofficial@protonmail.com`,
`orion-unofficial@users.noreply.github.com`, or
`275841278+orion-unofficial@users.noreply.github.com` (the account's numeric ID).
Display names and current
Git user settings do not establish commit attribution. A failure reports the
commit IDs and offending identities and aborts before the atomic push, in both
dry-run and write mode. To intentionally bypass this check, use
`make publish-source-update WRITE=1 FORCE=1`. Other publication checks remain
mandatory. This guard checks stored commit attribution; it does not authenticate
the account used by Git to push.

For source ownership audits, `verify-source-lifecycle` accepts
`FROM_PORT_REF=<recorded-vendor-port>` alongside `FROM_REF`. It verifies the
source record's commit/tree and exact vendor-port binding, against the maintained checkpoint. A custom `src/` file absent
from that genuine baseline remains a project addition, even when a regular
overlay also overrides it. This is ownership classification only; it does not
replace custom source bytes as merge preimages or create vendor files.
Destination collisions require review even when differing only in whitespace.
A mirror of a custom addition requires that exact addition in the destination.
Original vendor-source deletions retain the ordinary fail-closed checks.

## Validation and expansion

Run `make test` and `make lint`, including all-checkpoint input checks and the
minimised-clone reconstruction. Compiler tests cover logging-only RELEASE
headers while keeping assertions and DEBUG-only helpers excluded. Configuration
regressions exercise sequential builds and stale-output guards. The
[CI policy](maintenance-and-ci.md) defines the required full build matrix;
structural checks continue to cover every retained checkpoint.

The primary custom matrix covers all fixes and menu combinations on O6
and the ordinary fixes-enabled configuration on O6N. Stock replay separately
covers each release selected by policy on both boards. These gates do not
qualify every debug mask, distro, core order or host toolchain, and packaging
does not prove boot behavior on hardware.

Use the [unattended release-expansion runner](release-expansion.md) to prepare
additional source pairs and collect actual build results without changing the
maintained policy or publishing candidates automatically.
