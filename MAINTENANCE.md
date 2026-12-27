# Repository Maintenance

This guide is maintained on the default `build` branch so that every complete
clone contains the information needed to integrate, qualify, and publish future
source updates. [`README.md`](README.md) remains focused on selecting, building,
staging, and understanding firmware; this document covers repository structure,
source development, upstream uplifts, publication, CI, and maintainer validation.

For CI, start with the [qualification guide](docs/src/maintenance-and-ci.md).
For building and using firmware, use the [handbook](docs/src/features.md).

## How do I publish an ordinary change?

For a documentation, workflow, build-orchestration, or other `build`-branch
change that does not move a retained `source/**` ref, use the normal Git flow:

```bash
git switch -c my-build-change build
# edit, test, and commit
git push -u origin my-build-change
```

A pull request or direct update to `build` runs the remote source-coherence gate
before either firmware matrix. The gate compares `config/refs-*.json` with the
actual branches and compatibility tags published by the repository. It does
not require the candidate build commit itself to exist on the remote, so an
ordinary topic branch remains a one-branch push.

Minimised-clone creation exports the clean checked-out commit as the clone's
`build` branch. A maintainer can therefore validate or share a topic-branch
candidate without first moving their local canonical `build` ref, and CI tests
the pull-request candidate rather than an older remote `build` commit.

Run the same check explicitly with:

```bash
make check-remote-source-coherence
```

The local `act` wrapper runs this check against the real remote before creating
its isolated snapshot. This prevents a locally present, unpublished source ref
from making `act` succeed when GitHub Actions would fail. For deliberate local
testing of an unfinished source update, set
`ACT_ALLOW_REMOTE_REF_DRIFT=1`; the wrapper labels that run as non-equivalent
to GitHub.

When the remote-coherence gate fails, the firmware matrices remain blocked so
they cannot report success against stale inputs. The source-model job still
runs its independent diagnostics. It first invokes
`make prepare-ci-source-refs WRITE=1`, which may repair runner-local ref names
only when the exact manifest-recorded commit objects are already present. This
can recover from a missing local ref name and lets later diagnostics continue,
but it cannot recreate a commit that was never uploaded. The source-model job
continues its test and lint steps after a failed preparation attempt, then
reports failure if any diagnostic failed.

Do not use `make refresh-source-metadata` as a CI recovery step. That command
describes the refs that happen to be local; using it against stale remote refs
would make the candidate metadata describe the wrong source instead of testing
the intended update.

## Where does container orchestration run?

The `build` checkout's `scripts/run_in_buildbox.sh` owns runtime selection,
container lifecycle, mounts, dependency preparation and shared cache locks.
`EDK2_CIX_FIRMWARE_ROOT` identifies the rendered firmware workspace separately
from the orchestration checkout. The delegated command runs in that workspace;
its Makefiles own compilation, trusted payload checks, signing and packaging.

The build-owned Make bridge keeps historical variant recipes on the host and
selects each variant's Bookworm or Trixie container separately. Recursive stage
and cache-statistics calls execute natively inside that container. The retained
recipes and their archive layouts remain source-owned. The Make bridge collects
and formats variant cache statistics with utilities from `build`.

Shared StandaloneMM renders carry a small container compatibility entry point
that finds the owning `build` checkout through Git. An independently exported
firmware tree can set `EDK2_CIX_BUILD_INFRA_ROOT` explicitly. Native direct
`firmware-build` remains a firmware-worktree entry point. The stock replay
entry point prepares its pinned environment from `build` and uses the rendered
tree's existing deterministic inputs and strict validators.

## Source assembly and compatibility transformations

Maintained Unofficial checkpoints own their StandaloneMM Make rules and
helper files. The renderer assembles pinned components and release
metadata. Use `make help-source-targets` for the primary combinations
selected by policy and the [trusted firmware guide](docs/src/standalone-mm.md)
for the independent secure-world selection. Unrelated Makefile
edits do not require changing a whole-recipe identity allowlist; trusted
payload, signing-helper and communication-interface checks remain enforced.

| Mechanism | Scope and maintenance decision |
| --- | --- |
| Pinned component replacement, overlays and release metadata | Necessary deterministic assembly; preserve source identities and vendor bytes. |
| Historical optional prerequisites, dependency packages and ASL flags | Explicit stock replay compatibility steps; retain their release plans and deterministic outputs. Reject ambiguous insertion anchors. |
| `radxa_source_compatibility.py` | One-time EDK2 interface ports, gated by actual consumers/providers; keep reviewed ACPI/AML and library bindings. |
| `stmm_release_port.py` / `stmm_release_platform.py` | Historical qualification ports with exact preimages and output tests. Primary firmware builds use prepared component files instead. |
| Historical StandaloneMM adapter | Repeated recipe/helper rewriting retained temporarily for supported unmigrated checkpoints. Next migration unit is one exact checkpoint and its effective recipe. |
| Measured BL33/FDF sizing and release logging configuration | Required build configuration with measured output checks; retain these features. |

Build-command locks use Python's `fcntl.flock` on macOS and Linux. Leave the
persistent `.lock` inode in place. Make recursion and the build-owned runner
check the inherited descriptor and its kernel lock. Setting an old
`EDK2_CIX_*_LOCK_HELD` flag has no effect on these entrypoints.
The runner holds the workspace before the shared buildbox cache. Container Make
commands acquire their own delegated lock while the host holds the outer locks.

The maintained targets use the verified workspace protocol. Some historical
202608 checkpoints, including the 1.3.2 port and the promoted 1.3.1 checkpoint,
also carry it. Render historical checkpoints afresh before building. For a
direct buildbox invocation in a rendered worktree, set
`EDK2_CIX_BUILD_INFRA_ROOT` to the matching build checkout.

The current runner rejects worktrees with historical directory-lock wrappers
before starting the container or staging signing files. Use an isolated,
single-writer worktree and separate cache for an unmigrated historical build.
Under `FIRMWARE_CACHE_ROOT`, maintained source builds use `buildbox-source`
for both `ARTEFACT_MODE=upstream` and `ARTEFACT_MODE=custom`. Deterministic replay
uses `buildbox-replay` with the retained source recipes and its own cache lock.
Each namespace has its own container identity file and cache mount. Existing
`buildbox-native` and `buildbox` caches are left in place and the new namespaces
populate on demand. Existing materialised historical worktrees are outside the
verified workspace lock protocol.

## How do I publish a source-model update?

A source integration or Unofficial import can deliberately move more than one
retained branch or compatibility tag. After the guarded update has refreshed
and committed the matching `config/refs-*.json` records, publish the complete
transaction with:

```bash
make publish-source-update
make publish-source-update WRITE=1
```

The dry run and write mode both compare the committed manifests with the remote
and infer every pending source branch and compatibility tag. Do not construct a
`SOURCE_REFS` list by hand. `SOURCE_REFS` remains only as an optional way to add
an explicit ref to the automatically discovered set. The publisher validates
the object and tree IDs, permits immutable Unofficial checkpoint corrections
only when explicitly recorded and ancestry-preserving, uses exact leases for
changed refs, and sends the build commit plus all pending refs in one atomic
push. Obsolete remote correction branches stop publication and require an
explicit migration. The publisher never deletes source refs. It can also resume
safely if an older, non-atomic publication left
the build metadata on the remote before its source refs.

For either Orion GitHub HTTPS URL, both dry-run and write mode verify newly
published commit attribution. Authenticated TianoCore release inputs keep their
upstream identities. Other newly introduced commits require the
`orion-unofficial` author and committer emails. `FORCE=1` skips this identity
check only. See the
[accepted identities and comparison rules](docs/src/source-checkpoint-maintenance.md)
before using that override.

Git cannot make a plain one-branch `git push` include changes made on other Git
branches. This automatic publisher is therefore the sole exceptional command
for a real multi-ref source update; ordinary build-branch changes continue to
use normal Git commands.

## How do I develop a firmware-source change?

1. Choose the source target you want to develop against by running
   `make help-source-targets`.
2. Materialise that source target.
3. Create a normal topic branch from the materialised firmware branch.
4. Build and test your change.
5. Import the finished change to the intended
   `source/unofficial/<line>/current` branch with `make import-changes`.

Example:

```bash
make render-release-branch \
  RELEASE=edk2-202611/radxa-1.3.3/unofficial \
  PERSIST=1
git switch -c my-change source/cache/release/custom/edk2-202611/radxa-1.3.3/unofficial
```

The supported workflows guard `source/base/**`, `source/vendor/**`, and
`source/port/**` refs by comparing them against the expected object IDs and
tree IDs in `config/refs-*.json`. Git itself does
not make those branch names immutable, so do not edit or move them by hand. If
a guarded ref moved unexpectedly, or is checked out in a dirty worktree, the
scripts abort before using it. Only `make integrate-source-release` should
create or advance those refs.

## How do I persist development changes to an Unofficial line?

Unofficial development changes are imported explicitly. Ordinary build and
render targets never rewrite mutable `source/unofficial/<line>/current` refs,
immutable release checkpoints, or historical `source/unofficial/edk2-stable*`
compatibility branches. Import targets default to the line selected in
`config/policies.json`; set `SOURCE_UNOFFICIAL_REF` when updating another line:

```bash
make import-changes \
  FROM_REF=my-change \
  SOURCE_UNOFFICIAL_REF=source/unofficial/1.3/current
```

The import and render tools also enforce shared source-tree policy checks. In
particular, files under `custom/overlay/` that are byte-identical to their
corresponding `src/` file must be Git symlinks rather than duplicate file
copies. This keeps overlay-only changes visible and prevents accidental drift
from being hidden inside mirrored directories. To run that check explicitly:

```bash
make verify-source-policy
```

When a change is propagated across EDK2 release branches, the import tools also
check whether any changed `custom/overlay/` path refers to a `src/` file that
was renamed or removed in another release branch. By default,
`SOURCE_LIFECYCLE_NORMALISE=exact` automatically applies only deterministic
fix-ups: exact object renames are retargeted, mirror symlinks for source files
that do not exist in an older release branch are dropped, and ambiguous cases
fail before any permanent ref moves. Set `SOURCE_LIFECYCLE_NORMALISE=validate`
to see where a rewrite would be needed without changing scratch trees, `mirror`
to allow only mirror-symlink fix-ups, or `off` to disable this layer.

Use `make import-changes` when the change was made on a materialised
`source/cache/**` branch, on a branch derived from a materialised source tree,
on a legacy source branch, or on any other broader tree. This is the normal
path after following the development example above. The importer finds the
source tree before the intended change, extracts only that diff, applies the
patch to one or more temporary scratch trees, and updates the real source refs
only after every target applies cleanly. A dry run still creates scratch trees
and tries the patch against each target so it can report whether the import is
clean. If the dry run succeeds, those scratch trees are removed. If it
conflicts, the scratch trees are kept under
`.worktrees/edk2-cix-tmp/operations/` at the shared repository root so
you can resolve and validate the candidate import before any permanent ref or
tag is moved.

For a topic branch created from a persistent materialised cache branch, a
retained source branch, or another unique retained fork point, the patch
extraction base is inferred:

```bash
make import-changes \
  FROM_REF=my-change
```

The reported `BASE_REF` is the tree used to extract the focused patch. It is
not necessarily the destination branch being updated. For example, a topic
branch forked from an older retained source line may correctly use that older
fork point as `BASE_REF` while still applying the resulting small patch to
the policy-selected line tip. If the dry run reports the expected base, changed
paths, and update target, re-run with `WRITE=1`. The successful dry-run output
prints a ready-to-copy command, followed by the minimum validation command to
run after the ref update. The command includes `BASE_REF` only if you provided
it explicitly:

```bash
make import-changes \
  FROM_REF=my-change \
  WRITE=1
```

For a branch whose base cannot be inferred unambiguously, provide the source
tree before the intended change:

```bash
make import-changes \
  FROM_REF=my-change \
  BASE_REF=<source-tree-before-my-change> \
  WRITE=1
```

After importing to the selected line tip, build and test that line's source
target. If the same focused project change should also apply to every retained
historical EDK2 compatibility branch, propagate it explicitly:

```bash
make propagate-release-branches
```

This target reads the previous selected line-tip commit from the last successful
import receipt under
`.worktrees/edk2-cix-tmp/operations/import-receipts/` or, if
needed, from that ref's local Git reflog. If neither is available, provide the
previous line-tip commit explicitly:

```bash
make propagate-release-branches \
  BASE_REF=<previous-line-tip-commit>
```

Run the command first as a dry run, then re-run with `WRITE=1` after checking
the output:

```bash
make propagate-release-branches WRITE=1
```

After testing the propagated release branches, move the matching release tags:

```bash
make update-release-tags
make update-release-tags WRITE=1
```

If one target conflicts, no `source/unofficial/**` branch or release tag
is updated. The failed dry run keeps the scratch trees and prints the operation
id, `BASE_REF`, `FROM_REF`, and the scratch path for each target. For generated
operation ids, the importer also creates an ignored root-level shortcut symlink
such as `1778182731` pointing at the scratch tree. Each scratch tree is a
normal detached Git checkout for the target being updated, not the `build`
branch and not `BASE_REF`. Inspect it directly:

```bash
git -C <scratch-tree-or-shortcut> status
git -C <scratch-tree-or-shortcut> diff --name-only --diff-filter=U
git -C <scratch-tree-or-shortcut> diff
```

If Git could not create conflict stages, the importer tries to keep the scratch
tree useful by applying whatever hunks it can and writing `.rej` files for
rejected hunks. In that case, use the `.rej` files and the source diff to apply
the intended change manually:

```bash
git -C /path/to/edk2-cix diff <BASE_REF>..<FROM_REF> -- path/to/file
```

If Git cannot create `.rej` files either, the output prints the extracted patch
stored under `.worktrees/edk2-cix-tmp/operations/.../change.patch`; use that
patch as
the manual source of truth.

For conflicts where one side is a symlink and the other is a regular file,
especially under `custom/overlay/`, Git's default conflict view can be
misleading because a symlink side is displayed as only the symlink target
string. The importer writes a symlink-aware conflict report for each
conflicted scratch tree and prints the report path. You can also regenerate
the report:

```bash
make inspect-import-conflicts OP_ID=<operation-id>
```

The report labels `base`, `ours`, and `theirs`, identifies symlink/file
conflicts, expands symlink targets where possible, compares expanded symlink
content with regular-file conflict stages, and writes expanded stage files next
to the report for manual inspection.

For conflicts with Git index stages, the optional resolver can open every
conflicted file in `vimdiff` with symlink stages expanded to their target
content:

```bash
make resolve-conflicts OP_ID=<operation-id>
```

The resolver writes only to the paused scratch tree under `.cache`, stages the
resolved files there, and never moves source refs or tags. If the edited
resolution exactly matches an expanded symlink side, the resolver preserves the
symlink by default instead of accidentally materialising the overlay file. Use
`CONFLICT_EDITOR=<command>` to use a different editor, `CONFLICT_PATHS=...` to
restrict the batch to selected paths, or `PRESERVE_SYMLINKS=0` if you really do
want matching symlink content materialised as a regular file.

If you do not use the resolver, edit the conflicted or rejected files manually,
remove any `.rej` files once they are no longer needed, then stage the resolved
files with `git add` inside that scratch tree. The importer refuses to finalise
while `.rej` files remain, so rejected hunks cannot be silently left behind.
When all printed scratch trees are resolved and staged, validate the candidate
commits without moving refs:

```bash
make import-changes CONTINUE=1 OP_ID=<operation-id>
```

If the operation id starts with a unique numeric prefix, `OP_ID` may use just
that prefix. For example, `OP_ID=1778182731` resolves to
`1778182731-my_topic_branch` when no other paused import
shares the same prefix.

The continue step commits each resolved scratch tree and reports the candidate
commits. If any target is still unresolved, the import remains paused and no
refs move. Once the candidates are ready, deliberately move the requested
`source/unofficial/**` refs in one guarded transaction:

```bash
make import-changes CONTINUE=1 OP_ID=<operation-id> WRITE=1
```

Abort without moving refs:

```bash
make import-changes ABORT=1 OP_ID=<operation-id>
```

If several stale `import-changes` operations are present and all can be
discarded, remove them in one step:

```bash
make import-changes ABORT_ALL=1
```

Use `make import-unofficial-commits` only when `FROM_REF` is already a topic
branch based directly on the `source/unofficial/**` branch being updated. This
tool advances or replays commits that were developed on an unofficial source
branch; it deliberately rejects generated `source/cache/**` refs and topics
based on materialised cache refs.

Dry run an already-unofficial-based topic first:

```bash
make import-unofficial-commits \
  FROM_REF=my-change
```

Then update the unofficial source branch deliberately:

```bash
make import-unofficial-commits \
  FROM_REF=my-change \
  WRITE=1
```

To apply the same finished topic branch to every release-specific branch,
ask the importer to propagate it:

```bash
make import-unofficial-commits \
  FROM_REF=my-change \
  PROPAGATE_RELEASE_BRANCHES=all
```

If the dry run reports the expected replay range and release-branch list, re-run
with `WRITE=1`:

```bash
make import-unofficial-commits \
  FROM_REF=my-change \
  PROPAGATE_RELEASE_BRANCHES=all \
  WRITE=1
```

Propagation prepares all candidate release-branch commits under
`.worktrees/edk2-cix-tmp/operations/import-unofficial/` before moving any permanent
refs. If one release branch conflicts, no `source/unofficial/**` branch is
updated. Resolve the conflicts in the scratch tree printed by the command, then
continue:

```bash
make import-unofficial-commits CONTINUE=1 OP_ID=<operation-id> WRITE=1
```

Or abort without moving refs:

```bash
make import-unofficial-commits ABORT=1 OP_ID=<operation-id>
```

The key variables are:

- `FROM_REF` is the topic branch or commit containing your finished change.
- `BASE_REF` is the source tree before the intended change.
  `make import-changes` infers this for topics based on a unique
  `source/cache/**` branch, selected `source/unofficial/<line>/current`, or
  retained branch fork point. Pass it explicitly only when the importer reports
  ambiguity or cannot find the intended base.
- `SOURCE_UNOFFICIAL_REF` is the full unofficial source branch to update. It
  defaults to the policy-selected `source/unofficial/<line>/current` ref and
  must stay under `source/unofficial/`.
- `PROPAGATE_RELEASE_BRANCHES=all` replays or applies the imported change onto
  every `source/unofficial/edk2-stable*` release branch.
- `UPDATE_RELEASE_TAGS=1` may be used with
  `PROPAGATE_RELEASE_BRANCHES=all` to move the matching
  `source/unofficial/edk2/stable-*` tags only after every replay has
  succeeded. The safer staged workflow is to omit it, test the propagated
  release branches, then run `make update-release-tags` separately.
- `SOURCE_LIFECYCLE_NORMALISE=off|validate|mirror|exact` controls deterministic
  overlay path normalisation while propagating changes across EDK2 release
  branches. The default is `exact`.
- `COMMIT_MESSAGE` sets the commit message used by `make import-changes`.
  Literal `\n` sequences are treated as separate `git commit -m` paragraphs.
- `COMMIT_MESSAGE_FILE` reads the `make import-changes` commit message from a
  file and is mutually exclusive with `COMMIT_MESSAGE`.
- `SIGNOFF=1` adds a `Signed-off-by` trailer with `git commit -s`.
- If neither `COMMIT_MESSAGE` nor `COMMIT_MESSAGE_FILE` is set, the importer
  inherits the full commit message from the `FROM_REF` tip commit.

For each supported EDK2 release, the repo keeps two related records of the
unofficial project changes:

- an unofficial source branch, such as
  `source/unofficial/edk2-stable202608`, which is a normal source branch known
  to apply cleanly to that EDK2 release
- an unofficial release tag, such as `source/unofficial/edk2/stable-202608`,
  which marks the commit known to apply to that EDK2 release without colliding
  with the branch name

Here, an EDK2 release means the upstream EDK2 code together with its matching
`edk2-platforms` and `edk2-non-osi` companion sources. Some unofficial changes
apply unchanged across several EDK2 releases; others need small adjustments
because upstream files moved or changed.

For example, if the same unofficial source commit works on both
`edk2-stable202502` and `edk2-stable202505`, both release tags may point at
that commit. If `edk2-stable202508` needs an extra adjustment, the importer
pauses at that release branch and lets you resolve the release-specific conflict
before it updates any branch or tag.

Release tags must remain reachable from retained `source/unofficial/**`
branches, rather than becoming tag-only orphan commits. The tags deliberately
use the non-colliding `source/unofficial/edk2/stable-*` namespace while the
matching branches use `source/unofficial/edk2-stable*`.

`FROM_REF=source/unofficial/<line>/current` and
`FROM_REF=source/unofficial/edk2-stable*` are rejected for propagation by
default. Use a normal topic branch as the input. Maintainers can use
`ALLOW_SOURCE_REF_FROM=1` with an explicit `BASE_REF` for recovery workflows,
but ordinary development should not need this escape hatch.

## How do I update upstream EDK2, Arm TF-A, OP-TEE, CIX, or Radxa sources?

Use `make integrate-source-release`. Without `WRITE=1`, it validates arguments
and prints the refs it would create or reports that the requested immutable ref
is already integrated.

Examples:

```bash
make integrate-source-release TYPE=upstream COMPONENT=edk2 RELEASE=edk2-stable202608
make integrate-source-release TYPE=upstream COMPONENT=tf-a RELEASE=v2.7
make integrate-source-release TYPE=vendor VENDOR=cix RELEASE=1.2
make integrate-source-release TYPE=vendor VENDOR=radxa RELEASE=1.2.1 EDK2_BASE=edk2-stable202208 REF=<vendor-ref>
make integrate-source-release TYPE=vendor VENDOR=radxa RELEASE=1.3.1 EDK2_BASE=edk2-stable202608 RADXA_SOURCE=port REF=<ported-ref>
```

When the dry run is correct, add `WRITE=1`. The same change updates
`config/refs-*.json` with the new object IDs and tree IDs before being
committed.

Published `source/**` branches may be present in a clone only as
`origin/source/**` remote-tracking refs. Plain `git branch` lists local branches
only; use `git branch -r` or `git branch -a` to inspect those refs. Repeating an
integration whose target and recorded upstream provenance already match is an
idempotent no-op in both dry-run and `WRITE=1` modes.

`TYPE=upstream` is for base components: `edk2`, `edk2-platforms`,
`edk2-non-osi`, `tf-a`, or `op-tee`. `TYPE=vendor` is for a vendor integration
target. `VENDOR=radxa` records an actual Radxa-published source tree under
`source/vendor/radxa/**` or this project's port of that source tree under
`source/port/radxa/**`. `VENDOR=cix` updates the CIX release bundle, whose TF-A
and OP-TEE contents are tracked as separate internal components so future
Arm-upstream uplifts remain possible.

The CIX bundle records original vendor provenance. To start an experimental
uplift of one CIX component to a newer Arm upstream:

1. Integrate the Arm base you want to try:

   ```bash
   make integrate-source-release TYPE=upstream COMPONENT=tf-a RELEASE=v2.12 WRITE=1
   make integrate-source-release TYPE=upstream COMPONENT=op-tee RELEASE=4.4.0 WRITE=1
   ```

2. Create a normal topic branch from the selected Arm base and port the CIX
   component changes onto it.
3. For a maintained line, record the reviewed commit under
   `source/unofficial/cix/<release>/<component>/<arm-base>`. Follow the
   [component and profile rules](docs/src/source-checkpoint-maintenance.md#maintained-trusted-components).
   Only create a separate immutable checkpoint if the reviewed port has an
   independent consumer. In that case use the vendor port operation below.

   ```bash
   make integrate-source-release \
     TYPE=vendor VENDOR=cix RELEASE=1.2 \
     COMPONENT=tf-a ARM_BASE=v2.12 \
     REF=<ported-tf-a-ref> WRITE=1
   ```

   The recorded ref is `source/port/cix/1.2/tf-a/v2.12`. Use
   `COMPONENT=op-tee ARM_BASE=4.4.0` for OP-TEE.

4. Record any additional source refs or metadata needed for the derived
   source-target list to select the uplifted component ref, render the
   resulting source target, and run the same build/audit qualification used for
   EDK2 releases.

Record the Arm base and CIX donor separately in `config/refs-cix.json`.
Select the reviewed components explicitly in the compatibility profile.
An upstream version change requires a fresh integration review.

Radxa non-release updates use the same vendor integration path. First update or
fetch the vendor source branch into a local ref, then give the source
release branch a release-like name that records the most recent release plus the
vendor commit, for example:

```bash
make integrate-source-release \
  TYPE=vendor VENDOR=radxa \
  RELEASE=<current-release>+<short-commit> \
  EDK2_BASE=edk2-stable202208 \
  REF=main
```

For Radxa vendor refs, `MATERIALISE=1` is the default. This recursively
flattens a submodule-shaped vendor source ref before the
`source/vendor/radxa/**` or `source/port/radxa/**` source ref is recorded, so
the retained source tree contains ordinary file content rather than gitlinks.

Vendor CI workflow changes are handled separately from firmware source changes.
The build branch has its own GitHub Actions workflows, so upstream Radxa
`.github/workflows` files are not executed directly here. Run this check after
integrating any new Radxa vendor source ref:

```bash
make check-vendor-workflow-drift
```

If it fails, inspect the changed vendor workflow files and port any relevant
intent to `.github/workflows/` on this branch before updating
`config/vendor-workflow-baseline.json`. Preview the mechanical metadata update
with:

```bash
make refresh-vendor-workflow-baseline
```

After the review and any required CI port, record that decision with:

```bash
make refresh-vendor-workflow-baseline REVIEWED=1 WRITE=1
```

The refresh groups releases carrying byte-identical workflow snapshots and
creates a new baseline only when workflow content changed. This keeps vendor CI
changes visible without inheriting vendor workflows that assume the old
submodule-based `main` branch layout.

The snapshot also checks the contents and modes of `.github/common/Makefile`
and `debian/rules`. Review other adjacent vendor build inputs against the two immutable
vendor refs. This includes the build entry points, dependency declarations,
and Git LFS metadata outside the workflow directory.

```bash
git diff --name-status <previous-vendor-ref> <new-vendor-ref> -- \
  Makefile src/Makefile .github/common .github/local .devcontainer \
  debian/control debian/rules devenv.yaml devenv.nix devenv.lock \
  ':(glob)**/.gitattributes' ':(glob)**/.lfsconfig'
```

Source integration rejects unresolved Git LFS pointer blobs in the Git tree.
The rendered and minimised repositories use the admitted payload bytes.

### Radxa firmware release uplift

Every Radxa release, including the release currently used by a development
line, has its own immutable raw vendor ref. There is no special case that hides
or deletes the `1.2.1` source. From a `build` branch worktree, fetch and record
the new vendor tag first:

```bash
git fetch --no-tags \
  https://github.com/radxa-pkg/edk2-cix.git \
  refs/tags/<new-release>

make integrate-source-release \
  TYPE=vendor VENDOR=radxa \
  RELEASE=<new-release> \
  EDK2_BASE=edk2-stable202208 \
  RADXA_SOURCE=vendor \
  REF=FETCH_HEAD

make integrate-source-release \
  TYPE=vendor VENDOR=radxa \
  RELEASE=<new-release> \
  EDK2_BASE=edk2-stable202208 \
  RADXA_SOURCE=vendor \
  REF=FETCH_HEAD \
  WRITE=1
```

The integration materialises submodules, creates
`source/vendor/radxa/<new-release>/edk2-stable202208`, and records the fetched
tag commit as `upstream_ref` in `config/refs-radxa.json`. Existing matching
releases are idempotent. An existing immutable ref with different contents or
provenance is rejected rather than silently replaced.

Next carry one maintained Unofficial line across the adjacent Radxa delta. Run
the complete command as a dry run first:

```bash
make uplift-radxa-release \
  FROM_RELEASE=<previous-release> \
  TO_RELEASE=<new-release> \
  LINE=<major.minor> \
  EDK2_BASE=edk2-stable202608 \
  CIX_RELEASE=1.2
```

When the plan is correct, add `WRITE=1`. The target:

1. replays only the adjacent raw vendor delta onto the previous EDK2 port
2. records `source/port/radxa/<new-release>/<edk2-base>`
3. carries the previous Unofficial delta onto that port
4. records immutable
   `source/unofficial/<new-release>/<edk2-base>` provenance
5. advances only `source/unofficial/<major.minor>/current`
6. updates that line's policy, renders its source target, and verifies the
   complete source-target matrix

For an ordinary same-line uplift, the source is the exact checkpoint for
`FROM_RELEASE`. The retained `1.3` line was historically initialised from the
reviewed `1.2` tip with this deliberate override:

```bash
make uplift-radxa-release \
  FROM_RELEASE=1.2.4 \
  TO_RELEASE=1.3.0 \
  LINE=1.3 \
  FROM_UNOFFICIAL_REF=source/unofficial/1.2/current \
  EDK2_BASE=edk2-stable202605 \
  CIX_RELEASE=1.2 \
  WRITE=1
```

Subsequent `1.3.x` uplifts use the effective maintained predecessor automatically.
The matching active line and selected corrections take precedence over the exact
checkpoint. Pass `CHECKPOINT_ONLY=1` to carry the release onto an additional
EDK2 base without moving the active line. The native vendor EDK2 202208 base
uses the new raw vendor ref directly. `MAKE_DEFAULT=1` may select the updated line immediately, but
the safer staged workflow is to qualify both boards first and then run:

```bash
make select-unofficial-line LINE=<major.minor>
make select-unofficial-line LINE=<major.minor> WRITE=1
```

Mechanical source and overlay changes are automated. If either port contains a
genuine source conflict, no permanent target ref moves. The tool preserves a
worktree, identifies whether the conflict is in the source or overlay stage,
and prints the resume command. Resolve and commit the reviewed choice there,
then rerun with `PORT_REF=<commit>` or `UNOFFICIAL_REF=<commit>`. Normally the
resume stage is recovered from the commit trailer; use
`UNOFFICIAL_REF_STAGE=source|overlay|final` only when deliberately overriding
that detection.

Completed stages are idempotent. `SKIP_RENDER=1` and `VERIFY=0` are recovery or
diagnostic controls, not the normal release path. `ALLOW_REPLACE=1` is reserved
for a reviewed correction to an already recorded immutable ref.

Qualify the resulting line with both boards and both custom-fix states before
selecting it as the default:

```bash
make buildbox-firmware-build \
  RELEASE=edk2-202608/cix-1.2/radxa-1.3.1/unofficial-1.3.1 \
  FIRMWARE_BOARD=O6 ENABLE_FIRMWARE_FIXES=true
make buildbox-firmware-build \
  RELEASE=edk2-202608/cix-1.2/radxa-1.3.1/unofficial-1.3.1 \
  FIRMWARE_BOARD=O6N ENABLE_FIRMWARE_FIXES=true
make buildbox-firmware-build \
  RELEASE=edk2-202608/cix-1.2/radxa-1.3.1/unofficial-1.3.1 \
  FIRMWARE_BOARD=O6 ENABLE_FIRMWARE_FIXES=false
make buildbox-firmware-build \
  RELEASE=edk2-202608/cix-1.2/radxa-1.3.1/unofficial-1.3.1 \
  FIRMWARE_BOARD=O6N ENABLE_FIRMWARE_FIXES=false
```

### Upstream EDK2 stable release uplift

Use `make uplift-edk2-release` to record a new stable EDK2 base and its
Unofficial checkpoints. Run the command first with the default `WRITE=0`,
then with `WRITE=1` after reviewing the selected releases and inputs.

```bash
make uplift-edk2-release EDK2_BASE=<new> FROM_EDK2_BASE=<previous> RADXA_RELEASE=all
make uplift-edk2-release EDK2_BASE=<new> FROM_EDK2_BASE=<previous> LINE=1.2 RADXA_RELEASE=all
make uplift-edk2-release EDK2_BASE=<new> FROM_EDK2_BASE=<previous> RADXA_RELEASE=1.3.3
```

Omit `RADXA_RELEASE` to select the current release of the configured `LINE`
or the default line. `FROM_EDK2_BASE` defaults to the relevant current policy
base. Pass it explicitly for bulk work and reproducible reruns. Bulk selection
uses the maintained Radxa and Unofficial manifests and qualification policy.
Every selected release needs its own recorded Radxa source and Unofficial
checkpoint on the previous base.

The target imports the three common EDK2 components and ports the retained
compatibility branch once. Each selected release then gets its own Radxa port
and Unofficial checkpoint. An active single-release uplift can include the
previous line tip for that exact tuple. Checkpoint-only uplifts use the
release-specific checkpoint or recorded historical line tip. `SKIP_RENDER=1`
skips refreshing generated custom branches. The matrix derives available
targets from source refs and manifests independently of the default selection.

Bulk and historical operations default to `UPDATE_CURRENT=0 UPDATE_POLICY=0`.
The active single-release command defaults to updating both. Set both to zero
to prepare its checkpoint for qualification. Bulk invocations reject selection
changes. The companion imports select the latest `master` commit at or before
the stable EDK2 commit timestamp. Record the reason for any explicitly pinned
companion exception and reuse the same pin on reruns.

A genuine conflict leaves a worktree and README identifying its release and
stage. Resolve and commit there, then rerun with `COMPATIBILITY_REF=<commit>`
for the common stage, `RADXA_REF=<commit>` for the vendor port or
`UNOFFICIAL_REF=<commit>` for Unofficial. In bulk add
`RESUME_RADXA_RELEASE=<release>` for either per-release stage. The resolution
is checked against the handoff's inputs. Completed stages are reused after
identity and provenance checks. Correct existing checkpoints with the guarded
descendant correction workflow.

After qualification, select one existing reviewed checkpoint:

```bash
make uplift-edk2-release EDK2_BASE=<new> RADXA_RELEASE=1.3.3 \
  PROMOTE_EXISTING=1 UPDATE_CURRENT=1 UPDATE_POLICY=1
```

Rerun with `WRITE=1` to apply the preview. Promotion preserves the checkpoint
commit and rejects a current tip whose changes are absent from that checkpoint.
Updating only one of current or policy requires the other to already select
the same checkpoint or tuple.

The lower-level targets remain available:

- `make promote-unofficial-compatibility` ports the retained EDK2 compatibility
  source and records its matching compatibility branch and tag.
- `make promote-unofficial-release` promotes one unofficial source tree to one
  new EDK2 base. Use it directly when you need to inspect or test that stage in
  isolation.
- `make render-release-branch` materialises one configured source target and
  refreshes the generated tree-ID manifest.
- `make extract-vendor-delta` remains a read-only inspection/reporting helper.
- `make import-changes`, `make import-unofficial-commits`,
  `make propagate-release-branches`, `make inspect-import-conflicts`, and
  `make resolve-conflicts` remain for project-source changes across existing
  Unofficial line tips and retained historical EDK2 compatibility branches.
  They are not firmware-release or EDK2-base uplift targets.

After the orchestrated uplift has completed, qualify the result before
publishing:

```bash
make test-local
make deterministic-replay \
  REPLAY_VERSION=1.3.1 \
  REPLAY_INPUT=/path/to/edk2-cix_1.3.1_all.deb
```

`make test-local` includes matrix, metadata, lifecycle, minimised-clone, help,
workflow-drift, and identity checks. The deterministic replay intentionally
uses the pinned `edk2-202208` vendor source target; it proves the enhanced
uplift tooling did not drift the byte-identical upstream replay path while the
new current target moved forward.

Publish the resulting build metadata commit and its source refs atomically with
the source-model publisher described above. It is a dry run unless `WRITE=1`
is explicit:

```bash
make publish-source-update
make publish-source-update WRITE=1
```

The publisher infers every pending ref from the committed manifests; do not
construct a `SOURCE_REFS` list manually. It requires a clean `build` checkout,
checks each recorded object and tree ID, refuses replacement of an immutable
remote source ref, and sends `build` plus the inferred source refs in one atomic
push. Mutable Unofficial refs use exact force-with-lease expectations.

Maintenance documentation and regression tests live on `build`, so they are
published with the implementation and metadata they describe. There is no
separate test branch to align or publish.

The persistent `source/cache/release/**` branch created by the render stage is a cache.
Once the tree ID has been recorded and validation passes, it may be deleted
without losing the ability to regenerate the source target.

`make help-source-targets` lists source targets derived from the available
EDK2, Radxa, CIX, and unofficial refs.

To create a smaller bare repository containing only the build branch plus the
non-cache source refs and tags required for deterministic reconstruction, use:

```bash
make create-minimised-clone DIR=/path/to/edk2-cix.minimal.git
```

The destination directory must be empty or absent. Generated `source/cache/**`,
legacy, private, and diagnostic branches are omitted from the export. The
exported repository's default branch/`HEAD` is set to `build`, so a normal
clone checks out the firmware build interface rather than an unborn or legacy
branch.

To prove that a minimised export can be cloned normally, validated, and used to
render the default source target, run:

```bash
make verify-minimised-clone
```

This creates a temporary verification workspace under the shared repository's
`.worktrees/edk2-cix-tmp` directory and removes it when the check completes.
Set `KEEP=1` to retain that workspace for inspection, or `DIR=<path>` to choose
an explicit workspace directory. Set `EDK2_CIX_TMP_ROOT=<path>` when all source
porting and verification scratch for a run should share another explicit root.
Delegated command output is streamed to the terminal and therefore to the
GitHub Actions log. While a delegated command remains active, the verifier also
prints a heartbeat every 30 seconds. `V=1` additionally prints each delegated
command line.

The cloned export runs the same publication quality gates as `make test`,
including unit, source-policy, source-lifecycle, metadata, vendor-workflow, and
identity checks. Only the nested minimised-export invocation is skipped to
avoid recursion.

## How do I materialise a source target?

Normal build targets render or reuse a detached cache automatically. To create
a persistent branch for inspection, development, or CI, render a configured
source target explicitly:

```bash
make render-release-branch \
  RELEASE=edk2-202611/radxa-1.3.3/unofficial \
  PERSIST=1
```

The prefixless name shown by `make help-source-targets` is the documented input
form. A full internal name such as
`source/cache/release/custom/edk2-202611/radxa-1.3.3/unofficial` is also
accepted. A persistent render creates or verifies the corresponding generated
`source/cache/release/**` branch.

Versioned aliases can be persisted in the same way. For example,
`RELEASE=edk2-202611/radxa-1.3.3/unofficial-1.3.3` creates or verifies
`source/cache/release/custom/edk2-202611/radxa-1.3.3/unofficial-1.3.3`.

If an explicit Unofficial import changes the rendered tree, rebuild and replace
the persistent branch deliberately:

```bash
make render-release-branch \
  RELEASE=edk2-202611/radxa-1.3.3/unofficial \
  PERSIST=1 REBUILD=1 FORCE=1
```

That command also refreshes the source-target tree-ID metadata in
`config/refs-source-target-cache.json`.

Then validate it:

```bash
make verify-release-branch \
  RELEASE=edk2-202611/radxa-1.3.3/unofficial
```

Materialised refs are generated mechanically from `source/base/**`,
`source/vendor/**`, `source/port/**`, and `source/unofficial/**` release
branches. They may be stored as
`source/cache/release/**` branches for convenience, but ordinary build and
validation targets regenerate them when those branches are absent.

Inside a rendered firmware tree, lower-level targets such as `make -C src help`,
`make -C src preflight`, and board-specific validation targets are available.
Prefer the top-level build-branch targets unless work specifically needs to run
inside that rendered tree.

Unofficial checkpoints retain the project source carried across releases. At
render time, `VERSION` and `debian/changelog` are aligned with the immutable
`source/vendor/radxa/<release>/edk2-stable202208` release source. This prevents
an older checkpoint's package identity from being mislabeled as the selected
Radxa release while preserving the checkpoint and its provenance unchanged.

The expected custom tree hash includes these metadata changes, including for
targets without a retained cache-manifest record and targets selected through a
mutable line policy. CIX-labelled targets and versioned aliases use the same
calculation. Explicit historical manifest hashes remain integrity checks.
`make test-local` checks every supported custom target against an independently
constructed Git index, and exercises rendering and Makefile delegation in fresh
clones without generated cache refs. These checks do not compile firmware or
qualify it for booting on a device.

A configured build variation is supported only when all of its source inputs
are recorded locally. At a high level, this means:

- the selected EDK2, `edk2-platforms`, and `edk2-non-osi` base refs are present;
- the Radxa vendor changes are available for that EDK2 release;
- any selected CIX component refs are present under
  `source/vendor/cix/<cix-release>/`;
- the Unofficial project source branch for the selected EDK2 release is present;
- `source/base/edk2/edk2-stable*` refs declare the supported EDK2 release set
  from `202208` onward;
- `config/refs-*.json` records the source and rendered tree IDs needed to verify
  the target; and
- the build policy records the relevant distro defaults and replay availability.

Run `make verify-build-matrix` to check that the derived build matrix and
available refs agree.

## How is the source model represented?

The firmware tree is built from several layers rather than from one permanent
monolithic branch.

`source/base/**` branches contain upstream sources, such as EDK2, TF-A, and
OP-TEE, at recorded versions. For EDK2 releases, the separate upstream `edk2`,
`edk2-platforms`, and `edk2-non-osi` repos are combined into generated
`source/cache/base/edk2/**` skeleton caches when needed. Those cache refs are
not required source data when `config/refs-edk2.json` and the referenced
component refs are present. The base-cache tree IDs are derived from that EDK2
ref metadata rather than stored in a separate manifest.

`source/vendor/cix/**` branches contain source and payload trees published by
CIX. CIX publishes OP-TEE under a `tee` directory, but this source model
records that component as `op-tee`. `source/port/cix/**` branches are reserved
for this project's reviewed ports of those components to a newer Arm upstream
base.

`source/vendor/radxa/**` branches contain source trees actually published by
Radxa for a recorded EDK2 base. `source/port/radxa/**` branches contain this
project's deterministic ports of a Radxa release to later EDK2 bases. For
example, Radxa `1.2.1` was published on `edk2-stable202208`, while
`source/port/radxa/1.2.1/edk2-stable202605` records the same vendor intent
ported forward to EDK2 `202605`.

Raw `source/vendor/**` refs preserve the vendor's materialised content and Git
file modes exactly; they are the byte-level provenance record. In editable
`source/port/**` and `source/unofficial/**` trees, files introduced or changed
by the supported integration, uplift, and import commands are canonicalised:
text uses LF line endings with no trailing horizontal whitespace, text files
without a shebang are non-executable, scripts with a shebang keep their
executable bit, and binary files are left byte-for-byte and mode-for-mode
unchanged. Untouched upstream-base files are not mass-rewritten. The split
between exact vendor refs and canonical changed files in workable refs makes a
second parallel "normalised vendor" branch namespace unnecessary.

`source/unofficial/**` branches contain this project's branded Unofficial
firmware changes as normal source trees. Mutable development tips are explicit
per release line; the sole actively maintained tip is currently
`source/unofficial/1.3/current`. The older `source/unofficial/1.2/current` tip
and its exact checkpoints remain retained historical records. Immutable uplift
checkpoints use `source/unofficial/<radxa-release>/<edk2-base>`, for example
`source/unofficial/1.3.1/edk2-stable202608`. The default line is selected by
`config/policies.json`; no unqualified `source/unofficial/current` ref is used.
The older `source/unofficial/edk2-stable*` branches and matching tags are
retained historical EDK2 compatibility records for focused source-change
propagation, not firmware-line tips.

Render plans are derived from the selected source target name and available
source refs, then verified against the ref metadata in `config/`. They can
include an explicit `materialise_submodules` step. If gitlinks remain after all
configured steps have run, the renderer attempts recursive submodule
materialisation using the nearest recorded `.gitmodules` mapping and writes a
submodule report under `.cache/edk2-cix/reports/`. The report records which
paths were flattened, the commit IDs and recorded URLs, and the `.gitmodules`
file that supplied each mapping. It is normally only a diagnostic aid and can
be ignored after a successful build, but is useful when checking that a
rendered branch contains ordinary files rather than active submodules.

`source/cache/release/**` branches are generated materialised firmware trees,
not required source inputs. Generated Git caches always live under
`source/cache/**`. Use `make prune` to report cache branches that are safe to
remove and `make prune DELETE=1` to delete only verified cache branches. Use
`make clean` to remove stale transient filesystem caches and `make realclean`
to remove all transient filesystem caches. Neither target deletes Git refs.

Preserve Git tags attached to GitHub release records, including tester
prereleases and drafts. For approved remote cleanup, use explicit refnames
and exact leases. Do not use `git push --mirror` or `git push --prune` against
production from a cleanup checkout or a minimised clone. Those operations
can delete published tags absent from that checkout.

The source-target tree-ID manifest records canonical rendered trees. Versioned
Unofficial aliases, such as `/unofficial-1.2.1`, are derived from the matching
canonical `/unofficial` target for the same EDK2/CIX/Radxa combination and must
resolve to the same tree.

## How are help listings kept current?

`make help-source-targets` uses an untracked runtime cache under
`.cache/edk2-cix/help/`. It records the source refs and tracked help-generation
inputs used to build it and refreshes itself when those inputs change. No
generated help cache is committed to the repository.

The first refresh in a new clone may take several seconds. The helper prints a
`[help-cache]` status line before the slow work so the command does not appear
to have hung. Refresh or validate the cache explicitly with:

```bash
make refresh-help-cache
make check-help-cache
```

`make test` also runs `make check-help-cache`; this checks the generation path
without requiring any cache file to be staged or committed.

## How do I test a floating upstream tip instead of the latest release?

Integrate the upstream component using an explicit `REF` or a release-like name
chosen for the experiment, then render a test source-target branch that
references it.

```bash
make integrate-source-release TYPE=upstream COMPONENT=edk2 REF=<upstream-object> RELEASE=floating-test WRITE=1
```

Floating-tip tests should use clearly named experimental refs and should not
replace stable `source/base/**` refs until the release mapping and validation
results are recorded in `config/`.

## How do I work when an upstream remote is unavailable?

The renderer can reconstruct source from a complete local ref set without an
upstream source remote. Ordinary builds can still need access to container,
build dependency and vendor-tool downloads.

The fallback order is:

1. Use a generated `source/cache/release/**` cache if it exists.
2. Regenerate the selected source target from source refs and manifests.
3. For source integration only, contact the external upstream/vendor remote if
   required objects are missing.
4. Fail only if required source data is unavailable locally and remotely.

There is no separate offline mode flag. The scripts try to proceed from local
data first and warn or fail only when missing objects make the requested
operation impossible.

## How does CI work?

The default `build` branch is the GitHub Actions control plane. GitHub discovers
scheduled and manually dispatched workflows from the default branch, so these
entry points live there with the implementation they exercise:

- `Firmware qualification` runs on every build push, pull request, merge-queue
  candidate, and manual dispatch. Firmware-affecting candidates run source
  tests and lint, EDK2 202208 and the current maintained EDK2 against Radxa 1.2.4
  and the current maintained Radxa release through public `make build` for
  O6 with all fixes and experimental menu combinations, plus fixes-enabled
  O6N with experimental menus off. CI also runs the current-source matrix
  and replays both the stock and replay-only release lists on both boards. Changes confined to source-quality
  diagnostics run source-ref coherence and the native quality gate without
  rebuilding firmware. The classifier compares the firmware jobs and workflow
  inputs with the base before treating a controller change as source-only.
  Documentation/licensing-only changes stop after classification.
- `Supported firmware release matrix` derives its targets from the public
  source model and `firmware_qualification_policy` in `config/policies.json`.
  It compiles and packages each selected target; it also retains failure logs.
  The [checkpoint guide](docs/src/source-checkpoint-maintenance.md) records
  source-input regression checks and the distinction between structural
  validation and completed compilation.
  An explicit signed secure-world dispatch builds selected O6 primary or
  reviewed ABI boundary targets, verifies component and image binding, and
  uploads only encrypted artifacts.
- `Manual firmware build` renders and builds one selected current source target
  using explicit workflow inputs.
- `Current-source firmware validation` provides the reusable and manually
  dispatched O6/O6N, fixes-off/on Trixie matrix.
- `Deterministic replay` provides the reusable and manually dispatched O6/O6N
  replay of a selected stock Radxa release from its historical EDK2 `202208`
  vendor base. Manual dispatch follows the upstream profile by default.
  Qualification combines `stock_radxa_releases` and `replay_only_radxa_releases`.
  The weekly run compares rolling Bookworm with the pinned replay of the
  default release on each board.
- `Upstream versions` runs weekly and when
  relevant configuration or tooling changes.
- `Build documentation` builds the mdBook site when its inputs change. Only a
  push to `build` deploys Pages; pull requests, merge-queue candidates,
  reusable calls, and local `act` runs build without deploying.

This maintenance guide and the extended regression suite live on `build` and
are retained by minimised exports. `make test` discovers the extended checks
alongside the rest of the source-model tests, so a build candidate cannot drift
away from tests held on another branch.

The stable `Qualification summary` job is the branch-protection target. It
reports every gate and fails when any required result fails. Superseded pull
request runs are cancelled; published pushes, manual runs, current-source
matrices, and exact replays are allowed to finish.

The lint suite checks JSON, YAML, Markdown, shell scripts, and Python scripts
in the build branch using the same `make lint` target available locally.
Dependabot is configured for GitHub Actions updates on the repository default
branch. If a minimised clone is pushed as its own repository, that default
branch should be `build`.

The build branch is the CI control plane. Workflows may render and test a
selected firmware tree, but the workflow logic itself lives here rather than
inside `source/unofficial/**`. Keeping CI here makes it visible from the
default branch, avoids hidden behaviour in rendered source trees, and keeps
vendor workflow changes reviewable as source inputs rather than executable
policy.

The inherited Radxa `main` workflows are retained as vendor source data under
`source/vendor/radxa/**`, but they are not run by this branch. Vendor
packaging, release, and linked-issue workflows assume Radxa's upstream
repository process and are not useful for normal firmware builds here.
`make check-vendor-workflow-drift` detects changes to those vendor workflow
files so the build branch workflows can be reviewed and updated deliberately.

Product documentation is kept under `docs/` so documentation-specific
`book.toml`, `theme/`, `devenv*`, and helper scripts do not clutter the
build-branch root. Build it with:

```bash
make docs-build
```

`make docs-build` defaults to `DOCS_BUILD_MODE=auto`. It uses the host
`devenv`/`cargo` toolchain when those tools are available, and otherwise falls
back to the same documentation container used by `make docs-workflow-local`.
Use `DOCS_BUILD_MODE=host` to require a host-only build or
`DOCS_BUILD_MODE=container` to force the container path.

The generated site is written to `.cache/edk2-cix/docs/book/html/`. Tool
downloads, Cargo state, and temporary files used by the documentation build are
also kept under `.cache/edk2-cix/docs/`.

To check upstream versions locally:

```bash
make check-upstream-versions
make check-upstream-versions UPSTREAM_VERSION_MODE=advisory
make check-upstream-versions UPSTREAM_VERSION_ONLY=edk2,radxa
make check-upstream-versions UPSTREAM_VERSION_ONLY=edk2:release
```

Every configured source remote must have a freshness check or an explicit
`monitor: false` record with a reason. This includes EDK2 and its Platforms and
Non-OSI companions, Radxa, CIX BIOS, bootloader1, TF-A and OP-TEE forks, Arm
TF-A and OP-TEE, and Microsoft Secure Boot payloads. Tooling checks cover the
pinned Actions, `act`, runner image, Nix, and documentation tools.

Release freshness is separate from branch-head drift. EDK2 Platforms and
Non-OSI retain their strict date-coupled selection rule. The Radxa package
release gate compares the upstream tag commit with the retained source
provenance. Separate O6 and O6N advisory rows identify the latest tag
whose pinned Platforms tree contains the board's DSC and FDF. Those rows
describe source availability. Published package contents and hardware
qualification have separate evidence.

CIX Community BIOS and bootloader1 GA remain mandatory compatibility checks.
If the advertised BIOS branch lacks a Community marker, the exact Community
commit must still be available from CIX with its recorded versioned subject.
The summary reports this as a detached baseline. The bootloader1 GA check
continues to compare the GA series independently.

The CIX candidate rows follow the advertised history and compare recognised
release subjects with an observed reference. They verify the BIOS bundle's
gitlinks against the advertised component histories. Q3 RC2.3 is a published
candidate. Its EDK2 commit still carries the Q2 RC4 label, while Platforms and
Non-OSI advanced. The ODP O6 advisory verifies PR #108 and compares the
current main branch's gitlinks with the advertised CIX bundle. A changed,
unclassified or inaccessible publication requires review. The live history scan
is bounded to 100 commits per branch. If the observed reference falls outside
that window, the check reports unverified history.

The Arm TF-A and OP-TEE releases embedded in the CIX bundle are intentional
vendor baselines. Newer upstream releases remain advisory until a separately
qualified CIX port is available.

The same checker also reports advisory freshness for local build infrastructure
pins such as the repo-managed `act` version, pinned GitHub Actions major
versions, the tagged local `act` runner container image, and the documentation
workflow's Nix base image. The scheduled GitHub Actions workflow
runs in `policy` mode and publishes a summary table. In that mode, stale
checks marked `strict` in `config/upstream-versions.json` fail the workflow,
while advisory checks report warnings without failing. The summary flags
incomplete advisory coverage separately from the mandatory check result. Use
`UPSTREAM_VERSION_MODE=strict` when you want stale non-advisory source or
tooling pins to fail while advisory branch-head drift still reports without
failing.

To try GitHub Actions locally with `act`:

```bash
make gha-act-list
make gha-act-dry-run ACT_WORKFLOW=.github/workflows/upstream-versions.yaml
make gha-act-run ACT_WORKFLOW=.github/workflows/upstream-versions.yaml ACT_JOB=upstream-versions
```

The wrapper downloads a pinned `act` binary into `.cache/edk2-cix/tools/act/`,
verifies the release checksum, and stores `act` cache data under
`.cache/edk2-cix/act-cache/`.

When invoked from a clean linked Git worktree, the wrapper creates an isolated
local clone for `act`, projects its local and retained remote-tracking source
refs into the canonical branches a published minimised repository exposes, and
binds that disposable snapshot while mounting the shared object store read-only.
This lets `actions/checkout`, nested Docker validation, and
workflow fetches update the disposable clone without moving refs in the
developer's repository. If a normal clone has another local filesystem
repository as `origin`, that exact repository is also mounted read-only;
network remotes need no extra mount. GitHub-only QEMU setup and artifact-upload
steps are skipped under `act`; the local Docker engine must already support the
selected buildbox platform. Documentation runs use the reproducible docs
container under `act`, while GitHub continues to qualify the pinned Nix path.
`.worktrees/` remains untracked host-side scratch state and is never included in
a commit or uploaded as an Actions artifact.

## Validation checklist

For normal firmware building, the build target itself performs the necessary
preflight checks. When changing source refs, source-target manifests, or
materialised branches, run:

```bash
make test
make lint
make verify-build-matrix
make verify-manifest-integrity
make verify-minimised-clone
make check-identity-integrity
make verify-identity-integrity
make check-ref-integrity
make check-help-cache
make check-vendor-workflow-drift
make ref-report
```

For a materialised branch, also run:

```bash
make verify-release-branch RELEASE=edk2-202611/radxa-1.3.3/unofficial
```
