# Unattended custom release expansion

`scripts/integration/release_expansion.py` prepares custom source candidates and runs their
real public `make build` commands without an active agent. It never publishes
refs, changes the calling checkout's refs, or changes upstream build behaviour.

Each new plan freezes the EDK2 releases available at initialisation and
the runner's selected Radxa releases. Its default Radxa list covers 1.2.1
through 1.2.4, 1.3.0 and 1.3.1. This is a custom expansion batch with a
different scope from [stock replay](build.md#replay-a-published-vendor-release).
Each pair gets four combinations of fixes and experimental menus per selected
board. Both boards are selected by default. Logging uses `DEBUG_VERBOSE=false`
and the targeted INIT/error mask `0x80000001`.

## Start and monitor

Run from the build-branch checkout. Docker must be running, Git identity must be
configured, and Python 3.10 or newer is required. Commit tracked edits before starting. The runner records the input commit and
script hashes in its private snapshot. Use a durable directory
with at least 12 GiB free at each stage; the retained images alone can approach
7 GiB for the full matrix, with additional space needed for caches and sources.
Keep the computer awake for the run.

```bash
batch_dir="$PWD/.worktrees/release-expansion-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$batch_dir"
nohup python3 scripts/integration/release_expansion.py run --state "$batch_dir" \
  > "$batch_dir/console.log" 2>&1 &
echo "$!" > "$batch_dir/runner.pid"
tail -f "$batch_dir/console.log"
```

For O6 only, add `--boards O6` to the **first** invocation. `--edk2`, `--radxa`,
`--fixes` and `--settings` also accept comma-separated subsets. The platform
defaults to native Linux containers for the host architecture; explicitly select
`--platform linux/amd64` or `--platform linux/arm64` on the first invocation if
needed. Initialization freezes the plan; use a new state directory for different
inputs. The private snapshot continues to use its original source-preparation
and build runner even if the calling checkout is subsequently updated. Output
verification and rendered-worktree cleanup use the invoking checkout's audited
controller, so fixes to those checks can apply without changing the frozen build
inputs or recipe. Its script hash is recorded in `validator-history.json` and
newly accepted artifacts.

Progress includes the pair index, current configuration, elapsed time, most
recent tool output, pass/failure totals and log location. A separate terminal can
show the compact status, including all outstanding failures:

```bash
python3 scripts/integration/release_expansion.py status --state "$batch_dir"
```

`prepare` performs only source construction, provenance checks, overlay lifecycle
validation and source rendering. Run `run` with the same state later to compile.
The full build matrix is not started merely by requesting `status`.

## Results and resume

- `plan.json`: frozen inputs, original refs, selected axes and runner hashes.
- `progress.log`: concise append-only execution history.
- `summary.json`: current receipts and aggregate counts.
- `validator-history.json`: verifier revisions used with the frozen build runner.
- `jobs/<edk2>-<radxa>/prepare.log`: integration and source-validation details.
- `jobs/<pair>/<board>-fixes-<value>-settings-<value>/build.log`: complete build log.
- Each job has a `receipt.json`; successful build outputs retain the 8 MiB full
  flash image, `BuildOptions` and JSON validation/provenance reports.
- `repo/`: isolated repository containing new candidates, conflict refs and
  committed candidate metadata. **Retain it until the candidates are reviewed
  and imported or explicitly discarded.**

A failed source preparation blocks its pair; other independent pairs continue.
A failed build does not prevent the other configurations from running. No
signature, size, source-integrity or overlay checks are bypassed. A zero exit
from `make` is insufficient: the runner also verifies the output options, image
size, vendor BL1 acceptance and certificate report's binding to the image hash.
Compile/package success still does not establish successful booting on hardware
or prove that every automatically merged firmware change is semantically correct.
New candidates remain subject to review before promotion to maintained support.

### Compiler-cache reuse

The runner does not invoke `make clean` between cases. It uses one rendered
worktree for the configurations of each source pair and retains the compiler
cache under `cache/buildbox-source/ccache` across pairs. Identical compilation inputs
can therefore reuse cached compiler results. Changed build options invalidate
generated firmware output through the normal configuration stamp; this prevents
an earlier configuration's image from being mistaken for the new result.

Each case still runs the real build and packaging checks. Cache hits can reduce
compilation time, but source preparation, linking, ACPI generation, compression
and validation also contribute to runtime. Measure case timings and compiler
cache statistics before estimating the improvement for another matrix.

### Source compatibility checks

When the selected EDK2 removes ArmExceptionLib, preparation updates newly
constructed Sky1 source and custom descriptors to the replacement DXE library
only after checking its AArch64 sources. It also adds the GptLib and
ArmSmcccSocIdLib bindings when the selected PartitionDxe and SMBIOS processor
module INFs require those modern dependencies, checking their provider INFs
before changing the descriptors. These adaptations run together and preserve
existing default exception handlers, mirror symlinks and descriptor line endings.
Preparation also adapts custom FADT, DBG2 and SPCR producers when the selected
`AcpiLib.h` no longer defines their GAS initializer macros. It verifies the
replacement definitions in `AcpiHelperMacros.h`, adds that include, and uses
`ACPI_NULL_GAS` and `ACPI_GAS32`. Imported ACPI source remains unchanged; a
mirror requiring this adaptation becomes a regular custom overlay. Older headers
and already adapted overlays retain their exact bytes. Compile regression tests
use the real EDK2 headers and compare emitted table bytes across the transition.

When the selected EDK2 exposes `AmlCodeGenMethod` publicly, preparation also
adapts older CIX AML implementations that declare the same function private.
The custom module overlay removes only `STATIC` from that definition; unchanged
module files remain mirrors of the imported source. The adaptation checks the
reviewed function signature and body, and adds the overlay files to the custom
firmware build dependencies. Older headers and already compatible modules are
unchanged. The regression gate compiles the complete CIX AML module against
the selected EDK2 headers; full firmware qualification remains a separate step.

Their child commit records the candidate preimage and upstream changes.
Historical module INFs without those dependencies keep their original bindings.
Existing checkpoints needing an adaptation fail preflight and remain intact.
To qualify this correction after a frozen batch fails, start a new batch with the
affected EDK2/Radxa selections; retain the original receipts, plan and source refs.

Radxa 1.3 source preparation replays custom changes from the nearest valid
checkpoint of the same Radxa version while keeping vendor-port selection
independent. The batch runs the structural preflight before registering a
candidate. It catches cleanly merged overlay regressions such as references to
removed SMBIOS providers, incorrect CPU performance groups, stale O6 FDF
layouts, and missing PCIe SMMU build/menu hooks. Canonical O6 FDFs use an ordinary
overlay and an experimental mirror. The canonical family covers configured
EDK2 releases with Radxa 1.3.0/1.3.1 by deriving the expected complete FDF from
each candidate's own source FDF, preserving its module paths and semantic body.
It rejects unknown layout syntax, absent source modules and custom body changes
requiring review. Explicit historical profiles retain the experimental-only
202605 layout. Family coverage is a structural check; the separate input checks
establish source provenance, and build qualification remains required.

New Radxa 1.3 candidates normalize the two custom O6 FDF paths after release
metadata and EDK2 library adaptation, before structural validation and checkpoint
registration. Normalization requires the existing custom FDF's complete body to
match its own source body after the reviewed field changes; extra custom content
stops preparation for review. The child commit records the input commit and
source FDF blob. Existing checkpoints are validated without rewriting them.

The initial RELEASE capacity is project policy (`0x1f4000`, DEBUG `0x400000`),
independent of EDK2 version. Adaptive builds still use the selected firmware
catalog's bounds and validate the actual signed FIP before packaging. The
preflight also checks that custom O6 USB VBUS consumers retain matching MUX1
PinGroup producers. The check can be run directly:

```bash
python3 scripts/integration/validate_radxa13_source.py --repo . \
  --revision source/unofficial/1.3.1/edk2-stable202208 \
  --edk2 202208 --radxa 1.3.1
```

Rerunning `run` resumes unattempted work and verifies previously passed images
before skipping them. Failed/interrupted work stays visible without being
repeated automatically. After examining its logs or supplying a resolution:

```bash
python3 scripts/integration/release_expansion.py run --state "$batch_dir" --retry-failed
```

Previous failed attempts are archived; a retry has a fresh output directory.
The runner has an exclusive process lock. Ctrl-C or SIGTERM stops its active
child process group and retains resumable state. A disk-space stop is resumable
after freeing space; it does not delete anything automatically to obtain space.
Exit status is 0 when the requested stages pass, 1 when cases need review, and
2 for a batch-level problem. Interruptions return 130.

To review and retry one pair before a wider retry, keep the frozen batch plan
and select just that pair:

```bash
python3 scripts/integration/release_expansion.py run --state "$batch_dir" \
  --only-pair 202208/1.2.2 --retry-failed
```

The selected command succeeds when that pair's source and all selected builds
pass, even if other pairs still have failures. The global `summary.json` and
status output continue to show the complete batch.

### Recovering a version-verification failure

The batch explicitly passes `DEBUG_PRINT_ERROR_LEVEL=0x80000001`. Its version
therefore contains `+mask80000001` even with `DEBUG_VERBOSE=false`, for example
`1.2.4+fixes+experimental+mask80000001` or `1.2.4+mask80000001` with both features
disabled. Earlier runners incorrectly expected versions without this suffix.

After stopping the runner with Ctrl-C or SIGTERM, invoke the corrected script
from the build-branch checkout:

```bash
python3 scripts/integration/release_expansion.py revalidate --state "$batch_dir"
python3 scripts/integration/release_expansion.py run --state "$batch_dir"
```

`revalidate` recovers only completed builds whose `make` returned zero and which
failed the version check. It checks the frozen recipe and source, the exact
requested mask and feature flags, image size, BL1 acceptance and the certificate
report's image hash again. Original receipts are archived beside each recovered
case; firmware images, source refs and the frozen plan remain unchanged. It runs
no compilers. Genuine build failures and source conflicts remain visible and
need separate review; its exit status describes revalidation, not the whole batch.

An interrupted in-flight build still requires `--retry-failed` to compile again.
Recovered cases are verified and skipped on resume. The same exclusive lock
protects revalidation; do not run it concurrently with the batch or edit the
private runner/hash records to bypass that protection.

The cleanup check also compares any Git-reported modified rendered files with
their raw indexed bytes and executable modes. Some imported CRLF files appear
modified only because their historical bytes conflict with an `eol=lf`
attribute; byte-identical files can be removed as generated worktrees. Real
edits, deletions, staged changes and untracked files remain protected.
Before removing a rendered worktree or resuming a build, cleanup retires this
batch's Docker buildbox if it bind-mounts a batch worktree. The next build then
creates a fresh container against the current checkout rather than reusing a
stale mount.

## Conflict resolution and ref preservation

Preparation first reuses a valid exact checkpoint or baseline-compatible legacy
source. Missing tuples replay the nearest usable earlier Radxa delta on the same
EDK2 base; if necessary, the same Radxa release is ported from an earlier EDK2.
Existing exact checkpoints that fail provenance require review and are never
silently replaced. No current-line policy, original source ref or release tag
is advanced. New refs are recorded with their manifests using a recovery journal.

Conflicts are kept as `batch/conflicts/...` refs inside the private repository,
with their source-port notes in the pair's job directory. Their clean generated
checkouts are removed to avoid retaining a multi-gigabyte tree for every conflict.
The receipt gives the exact ref. Recreate a working tree when reviewing it:

```bash
git -C "$batch_dir/repo" worktree add --detach \
  "$batch_dir/review-conflict" refs/heads/batch/conflicts/<pair>/<commit>
```

After resolving the real source files and committing, put the resulting commit
in `resolutions.json`, for example:

```json
{
  "202211/1.2.2": {
    "unofficial_ref": "<resolved-commit>",
    "unofficial_stage": "auto"
  }
}
```

Vendor-port resolutions use `port_ref`. The unofficial stage can be `source`,
`overlay`, or `final` when the conflict notes require an explicit stage. Resolve
patch conflicts by reconstructing and mechanically regenerating the patch;
never hand-edit patch hunks. Then rerun with `--retry-failed`. The batch does not
guess conflict resolutions or need a person to babysit successful compiles.

Completed ports use their manifested checkpoints. New source or overlay
conflicts stop for review. The checkpoint tests read the resolved files directly
from the pinned source commits. They check the O6 CPU performance references,
PCD makefile flags and escaping, mixed certificate and signature database
provisioning, capsule linkage and reset fallback with host stubs.

For a new qualification batch, `--build-jobs=N` records a compiler job count
without changing source refs or packaging concurrency. For example, use
`--build-jobs=4` on a four-CPU Linux buildbox. The batch forwards this count to
EDK2 and BaseTools compilation for custom builds. Vendor helper compilation
retains its existing settings, including serialization of recipes with clean
and build goals. Existing frozen
batches retain their recorded settings; changing the count requires a new
state directory. The default leaves the source build's existing policy intact.

`unofficial_stage: final` accepts a fully reviewed tree only with exact identity
bindings. Use the maintained checkpoint as the parent, including fixes already
integrated by descendant-only checkpoint maintenance. Its commit/tree identity
and exact vendor-port binding must match the recorded source metadata. Mutable
line tips cannot replace this checkpoint provenance. Record the actual Git
parent and regenerate a frozen resolution if that parent identity changes;
do not create a correction branch to hold the parent in place.
For example, when a reviewed 202208/1.3.0 commit is parented to the
202208/1.3.1 checkpoint, record its actual parent and vendor port rather than
the automatic source seed:

```json
{
  "202208/1.3.0": {
    "unofficial_ref": "<reviewed-commit>",
    "unofficial_stage": "final",
    "unofficial_final_commit": "<reviewed-40-hex-commit>",
    "unofficial_final_tree": "<reviewed-40-hex-tree>",
    "unofficial_final_parent_ref": "source/unofficial/1.3.1/edk2-stable202208",
    "unofficial_final_parent_commit": "<parent-40-hex-commit>",
    "unofficial_final_parent_port_ref": "source/vendor/radxa/1.3.1/edk2-stable202208",
    "unofficial_final_parent_port_commit": "<parent-port-40-hex-commit>",
    "unofficial_final_destination_port_ref": "source/vendor/radxa/1.3.0/edk2-stable202208",
    "unofficial_final_destination_port_commit": "<destination-port-40-hex-commit>",
    "unofficial_final_destination_source_ref": "source/unofficial/1.3.0/edk2-stable202208"
  }
}
```

The batch checks the resolved commit, tree, single parent, parent checkpoint's
recorded vendor port, and destination port commit before accepting the final
tree. It writes the reviewed parent source and port into candidate provenance.

## Storage and cleanup

The private clone hard-links Git objects where possible but has independent refs
and no Git alternates dependency. Generated build worktrees are removed after
each pair. Successful outputs discard duplicate archives while retaining the
tested image and reports. Caches, the named Docker buildbox, conflict notes,
failed outputs and private source candidates remain available for review.
`SCRATCH-PATHS.txt` records their locations. Do not prune the original source refs
or delete the private repository before preserving new work worth retaining.

## Build-policy boundaries

The runner uses normal RELEASE gating, retains the vendor trusted firmware and
does not enable enlarged layouts. See [BL33 sizing](debug-layout.md) when
qualifying verbose logging separately. Batch success produces reviewable source
candidates; it does not publish releases or promote support policy.
