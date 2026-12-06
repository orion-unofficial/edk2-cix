# Historical release-matched StandaloneMM Actions preparation

The manually dispatched `stmm-release-matched.yaml` workflow preserves the
independent historical release-native StandaloneMM cases. Use the supported
firmware workflow's secure-world cases for the maintained shared 202611
implementation. This historical workflow supports input preflight and native
compilation only. A green preparation run does not qualify firmware or change
production support guards.

`config/stmm-ci.json` pins the historical workflow's inputs and acceptance
criteria. It covers four Radxa 1.3.1 cases and the EDK2 202608 O6 RELEASE
checkpoints for Radxa 1.2.4 and 1.3.2. Eligibility continues to come from the source manifests and
policies. Each source and component has an exact commit/tree pin. Maintained
selection must match the live source ref and `refs-unofficial.json`. The
superseded 202208, 202411 and 202502 cases instead verify the exact published
historical manifest pin and its ancestry in the current declared source.
The 202608 cases also retain their original manifest pins when the live
normal-world checkpoint advances for the SCMI provider metadata correction.
Candidate selection uses isolated objects and
never falls back to a maintained tip. EDK2, platform and non-OSI trees, native DSC,
component, reviewed CryptoPkg blob, stage-specific helper/test hashes and harness commit are
recorded in each result. Native libraries, GCC/GCC5 selection and vendor executable
hash checks remain in the existing native compiler helper.

The manifest distinguishes these input states:

- `qualified-candidate`: an isolated candidate passed its specified historical
  offline tests with pinned inputs. It needs a new attempt if inputs change.
- `integrated-unqualified`: equivalent candidate changes have been reviewed and
  incorporated in a maintained descendant, whose complete acceptance is pending.
- `qualified-descendant`: that exact maintained descendant and pinned inputs have
  independently passed every applicable required criterion.
- `not-integrated`: the selected maintained source still needs the candidate
  changes. It can be inspected but native compilation is blocked by this adapter.

Integration status requires focused source/patch-equivalence review; ancestry
alone does not establish it. Update pins and reviewed state in place after the
normal descendant integration workflow. No CI preflight or native compile emits
`qualified-descendant`. Results distinguish the input's state from this attempt's
`passed`, `failed`, `blocked`, `unverified` or `incomplete` criteria and always retain
`qualification: incomplete` in this preparation workflow. Every full qualification
must bind the exact source/tree/dependencies, helper/test-suite identities, image
and firmware hashes to reproducible evidence for every required criterion.

## Dispatching the historical preparation workflow

Publish the qualification tooling on the build branch after local review.
Input-only preflight uses the standard library and Git, and consumes no native
helper modules, local images, session evidence or unpublished candidate objects.
The build branch's native host tooling consists of `qualify_stmm_releases.py`,
`stmm_release_platform.py`, `stmm_release_port.py`, `stmm_vendor_control.py`,
`test_stmm_release_platform.py` and `test_stmm_vendor_control.py`, plus the
maintained `test_stmm_release_port.py` regressions. The compiler entry point
retains its existing `reconstruction_common.py` dependency. Actions calls
`compile_case()` with exact objects through the adapter; it does not use the
standalone matrix CLI's source-selection defaults. These host files do not
change rendered firmware sources or integrate a component descendant.

For `native-compile`, each case fetches the required source refs, checks the
exact harness/workflow/checkout identity, establishes isolated scratch, then
executes the native platform, source-port and vendor regression suites. Every
suite must pass before the adapter can invoke compilation. The adapter records
the same three native test files in its test-suite identity. Workflow tests
execute the gate's shell commands with a command stub and prove that failure in
any suite prevents reaching compilation. The gate runs only for
`native-compile`; `preflight` still uses the standard library, Git and adapter
tests without importing native modules or requiring their test fixtures, source
ports, compiler tools or images.

Native preparation regressions use exact maintained firmware commits from the
CI manifest for EDK2 202208, 202411, 202502 and 202608. They cover GCC5/GCC,
legacy mode 10 and modern mode 12, both retained vendor directories, privileged
cache/MMU bindings, malformed inputs and byte-level source-port postimages.
Legacy tests use hash-bound copies of the reviewed header and generated DEPEX
patch under `scripts/tests/fixtures/stmm-source-port/`; this avoids requiring
unpublished candidate objects on the runner. Those fixtures do not install the
missing files in the maintained component. The port tests check the actual
preimages and preserve original source and patch line endings.

Host preparation tests perform no native firmware compilation, emulator or NOR
execution. A passing host test does not change a case's `not-integrated` state
or establish firmware qualification. Maintained compilation requires a reviewed
integrated source and current source/component pins. The historical release-native EDK2 202502 case retains its own incomplete
qualification. The shared 202611 route has separate evidence.

The original failures in run `39028460047`, job `117384260914`, were repaired
in build ancestry. Baseline run `39953414390` passed source-model tests, lint,
required diagnostics and minimised-clone validation. This does not cover a new
publication revision or any StandaloneMM WIP/candidate/descendant. Before an
approved push, run the existing source-model, lint, source/identity/helper policy
and minimised export/clone gates against the isolated publication snapshot in an
adequately provisioned Linux environment. Preserve the normal publication checks
and commit identity requirements. A preflight success cannot waive those gates.
Publication requires separate authorization.

GitHub requires the dispatchable workflow to exist on the default branch, which
is `build`. Publishing it only on a topic branch cannot bootstrap dispatch.
The [manual workflow documentation](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)
describes the default-branch requirement and branch selection. The
[dispatch API](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)
accepts a branch or tag ref; the UI branch selector does not select an arbitrary
commit SHA. For the first run, publish the complete infrastructure commit to
`refs/heads/build`, then use `--ref build` with its explicitly reviewed full SHA:

```bash
PUBLISHED_HARNESS_SHA='<full 40-character SHA of the approved published commit>'
test "$(gh api repos/orion-unofficial/edk2-cix/git/ref/heads/build --jq .object.sha)" = "$PUBLISHED_HARNESS_SHA"
gh workflow run stmm-release-matched.yaml --repo orion-unofficial/edk2-cix \
  --ref build -f selection=maintained -f stage=preflight \
  -f harness_sha="$PUBLISHED_HARNESS_SHA"
```

These are post-publication instructions, not authorization to execute them.
There is no publication SHA until the isolated change has been committed and
reviewed; local HEAD or a qualified firmware candidate cannot supply it.
If `build` advances before dispatch resolves the ref, the run must fail the SHA
guard. Each job checks out `github.sha` explicitly and requires the checked-out
commit, `github.workflow_sha` and `harness_sha` to agree. The workflow revision and
harness revision are thus the same commit. Firmware subjects remain the separate
exact source/component pins in `config/stmm-ci.json`; fetched branch names are
only availability and movement checks. Moved maintained refs require review and
repinning, never automatic selection of their new tips.

The first run evaluates maintained input identities and leaves full acceptance
outstanding. Inspect all selected per-case artifacts and the aggregate, including
`qualification: incomplete`, before approving another stage. Publishing the host workflow requires no source-ref changes, candidate-object publication or new tags.
The existing build-branch CI still classifies scripts/config/workflows as build
affecting and may start its normal firmware qualification jobs on an approved
push. This migration does not suppress or replace those jobs.

A candidate preflight additionally requires authorized immutable transfer of its
isolated firmware/component/OP-TEE objects. The workflow currently fetches only
published required source refs: objects missing from that fetch fail visibly.
Do not replace the candidate with whichever source happens to be available.
There is no 502 full-source candidate; candidate mode deliberately enumerates
only the three existing candidates. The maintained preflight includes 502 and
its full qualification remains outstanding.

For a bounded maintained run, set the workflow input `case_key` to
`202608-radxa-1.3.1`. Leave it blank to require every case in the selected
population. Both the planner and summary use the exact key. An unknown key,
a candidate without an isolated input, or any missing, extra or stale result
fails the corresponding gate. Local `matrix` and `aggregate` calls accept
the same selector through `--case`.

The workflow defaults to `board=O6`. Selecting `board=O6N` records a blocked
applicability report for every requested case and stops before compilation.
The shared and release-native firmware routes currently admit O6 RELEASE.
O6N requires reviewed source integration and its own full-image and storage
control. Historical O6 controls keep their existing source and board identities.

The applicability artifact also identifies maintained sources without eligible
native integration. A native request that includes such a case stops before
queueing any compilation. All six maintained tuples remain selectable for O6
source-input preflight.

## Compiler input for native compilation

With `compiler_image` unset, Actions explicitly requests `--build-compiler`.
Each eligible case builds its compiler after source and resource checks, using
the pinned Linux amd64 Debian base and signed Trixie snapshot in
`scripts/stmm-compiler.Dockerfile`. This keeps the image on the case runner.
A separate image build and transfer would add an archive and another job
dependency. Preflight and ineligible cases exit before compiler preparation.

Before use, the adapter checks the recipe and probe hashes and records the
Buildx version, build log, Docker image ID, descriptor digest when exposed
by Docker, runtime-config fingerprint and ordered layer IDs. The config
fingerprint identifies the inspected Docker runtime configuration. It is
separate from the OCI config blob digest. The offline
probe checks the installed package inventory, signed snapshot and downloaded
package hashes, compiler versions and both ELF machine types. A fresh build
may yield different OCI bytes. Its receipt identifies that build and its output.

For local qualification, use a reviewed immutable Docker image ID from
`local_compiler.retained_image_ids`. A mutable tag or an unreviewed image ID
is rejected. If transferring the image, use `docker image save`, record the
archive SHA-256 at export and transfer that receipt independently. On the
consumer, verify it with `sha256sum --check` before loading into a scoped Docker
daemon. Retain the archive checksum and load log with the attempt. The adapter
independently checks the loaded ID, runtime-config fingerprint, layer IDs and offline probe.

```sh
python3 scripts/stmm_ci.py case --selection maintained --stage native-compile \
  --case 202608-radxa-1.3.1 --local-compiler-image "$verified_image_id" \
  --output "$new_attempt"
```

A reviewed registry digest in `compiler_image` remains available for Actions or
a local caller. That path pulls the exact Linux amd64 digest and checks the
daemon's resulting digest, architecture and layers. The adapter compiles an FD
through the established native helper. Each attempt uses a new output directory.

The full-image build resolves its checkpoint via the source model and uses
its own toolchain. The outer `buildbox-firmware-build` uses the buildbox image and
dependencies. A rendered source tree also provides `firmware-build` on an
appropriately provisioned native host. Neither entry point consumes
`compiler_image`. To reproduce the historical release-native 202608 O6 image, use
`edk2-202608/radxa-1.3.1/unofficial-checkpoint` and the reviewed
`CIX_RELEASE=unofficial STMM=unofficial` settings. A container-free backend for
the compile-only adapter would need separately pinned host packages, compiler
binaries and an equivalent sandbox and receipt.

## Portability and evidence boundaries

Cases use separate Actions VMs, output directories and artifacts, with
`fail-fast: false`, `max-parallel: 2`, two compiler workers and finite timeouts.
There are no shared mutable worktrees, caches, timers or automatic retries.
Generic temporary variables point under a session-labelled workspace directory.
The native adapter passes explicit object IDs to the existing compiler, avoiding
its mutable manifest/default selector. Generated `/work` paths belong to each
new attempt; frozen historical `/Users` and `/work` plans are never rewritten.

The native lane requires at least 8 GiB free before and after compiler preparation and
4 GiB available RAM. These are conservative entry guards, not measured full-build
capacity or proof a workload fits. Record actual runner disk, RAM, architecture
and duration before expanding. Standard hosted runners have limited local disk;
see [GitHub runner specifications](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).
Use a separately sized runner if measurements require it; do not delete unrelated
runner data or relax checks to fit. Full-image/buildbox/QEMU capacity is unproven.

Historical emulator images are Linux arm64 local images, not verified public OCI
inputs; one historical 608 image is absent. Auth, C producer, cold persistence and
NOR storage need a portable supported caller with pinned image, fixtures, signed
input derivation and vendor controls before moving. Preserve native411/502 heap
failures and the 208-core boundary control's restricted storage-parity meaning.
The NOR acceptance still requires identical 2047 uninterrupted mutations/flash
bytes, then the same 189 ordinal cuts, including the 40 inherited failures and
149 recoveries. Counts alone cannot establish parity. No hardware evidence is
created by these jobs; O6 boot/UART/physical persistence and Secure Boot state
remain separately unverified and require explicit flash/reboot authorization.

Actions use published floating major-version tags, consistently across workflows,
so compatible upstream updates are adopted automatically. The exact harness and
firmware input identity checks remain required. Preflight uses the existing Python installation and Git. The hosted runner label remains a
managed environment; it does not establish historical compiler replay.

Artifacts contain exact input manifests, structured results, checksums, compiler
identity, logs, FD/profile and available ELF/map files. Failed attempts upload too.
The summary runs after failed/skipped matrix jobs, rejects missing, duplicate,
foreign or stale results and does not turn diagnostic failures into success.
The aggregate requires the input receipt and all stage-specific evidence, checks
its hashes, and rejects altered unevaluated criteria or missing dependency states.
The adapter rejects a reduced acceptance list or weakened resource entry guards.
Artifacts are retained for 30 days, subject to repository limits; download and
verify all evidence to durable storage before expiry. Full-image, signatures,
fixture/auth derivation and failed-cut artifacts must be added before those
workloads are enabled. Keep complete candidate/control pairs and ordinal plans
together. An artifact-upload failure is a failed workflow dependency.

## Historical EDK2 202608 / Radxa 1.3.1

The O6 RELEASE checkpoint `8c3ea084af5c479270baec3c0bc135d23bb882c7`
passed hosted input validation and native compilation with harness
`edc241675fcc96ea669a870c14687aa26f6d1445`. The 2 MiB FD has SHA-256
`aefad444673071df5203d382d07dd039d3bb1d38984cd51c89fb43fb7626432a`.
It is byte-identical to the frozen FD and to the FD extracted from the signed
full flash image with SHA-256
`e5539fb459f6c2637dd5e38a2b0ce915433606a2ca8b5f54870a31a08074b209`.
The full-flash trusted and UEFI FIP chains and the OTA UEFI FIP chain were
reverified. The packaged BL1 matched the vendor signature receipt.
[Hosted compilation](https://github.com/orion-unofficial/edk2-cix/actions/runs/44005820404)

Publication CI passed source-model, lint, minimised-clone and remote-coherence
checks on the published harness. The Radxa 1.3.1 replay covers the stock O6
and O6N releases. The minimised-clone job rendered the default 1.3.2 target.
[Publication checks](https://github.com/orion-unofficial/edk2-cix/actions/runs/43990431142/attempts/2)

The maintained OP-TEE C producer matched the modern fixture's FF-A 1.2 handoff
bytes and entry registers. A replacement ARM64 Unicorn environment exercised
the signed-image FD and the storage control with the C handoff. Authenticated
variable statuses and fresh/cold flash bytes matched. The reconstructed reclaim
plan matched all 2,047 uninterrupted mutations and all 189 sampled cuts, with
149 recoveries and 40 inherited failures at ordinals 686–725. The original
per-cut archive remains unavailable for historical hash comparison. Ordinary
variable writes had different intermediate states and six heap permission
ranges differed at cold initialization. The checkpoint remains
`integrated-unqualified`.

## Historical EDK2 202608 / Radxa 1.2.4 and 1.3.2

Select `202608-radxa-1.2.4` or `202608-radxa-1.3.2` with the maintained
preflight. Both cases check the selected firmware's trusted FIP and MM
communication driver against the pinned compatibility profile. They also bind
the selected FIP's vendor FD to its StandaloneMM service manifest. Radxa 1.2.4
uses its own services. Radxa 1.3.2 uses the byte-identical Radxa 1.3.1 FIP and
services. The native compiler records both the firmware release and service
identity. The maintained checkpoints retain the `integrated-unqualified` state.

The offline transport review used separate O6 RELEASE descendants. Both used
OP-TEE tree `9090fce9246e46a98e929111ac16dca39ff582ca` and TF-A tree
`e46aeb88ba711a21411f94b5cc9f78bc861de24b`. Their signed full and OTA
images passed chain validation. Linked BL31/BL32 probes and the variable-policy
and cold-persistence checks passed on their signed-image FDs with modeled
services.

| Radxa | Checkpoint at transport review | Reviewed source descendant | Extracted StandaloneMM FD SHA-256 |
| --- | --- | --- | --- |
| 1.2.4 | `1c430b1553db49008870a01b9eaece5d2c5b3543` | `bc284e4f1100139e5e52453094f99da2a8eb9d09` | `539a6252aa6d982b74a14b1988a3c98afeacffd40f69a6d07153951802cc03fe` |
| 1.3.2 | `5186b185f40d8b7b21e8b4079fc988d1d137e41d` | `c275734539514ba37a965371c505fc4282bf62ba` | `aefad444673071df5203d382d07dd039d3bb1d38984cd51c89fb43fb7626432a` |

For a later checkpoint, compare its native FD directly with the FD extracted
from the reviewed signed image. For example, harness
`00e26c05b085618c2959dbad790e112bb0b7f1ec` passed all six O6 input
preflights. Its 1.2.4 native FD at `ec03f9b4b786f8174847ff40b613e7b97c9d3378`
has SHA-256 `7df512ed046308b4c615a43eb309ef806fb3a6a3ac44139abbdbd697a733ac18`,
which differs from the 1.2.4 FD above. Its 1.3.1 and 1.3.2 native FDs match
the 1.3.2 FD above. At every checkpoint, full-image acceptance requires binding
the FD to the selected BL32 and signed flash before attributing runtime results.
[O6 preflight](https://github.com/orion-unofficial/edk2-cix/actions/runs/47398483050),
[1.2.4 compile](https://github.com/orion-unofficial/edk2-cix/actions/runs/47400365972),
[1.3.1 compile](https://github.com/orion-unofficial/edk2-cix/actions/runs/47400351648),
[1.3.2 compile](https://github.com/orion-unofficial/edk2-cix/actions/runs/47400378415)

The reviewed BL32 transport probes checked normal communication and suppression
of response copying on a modeled partition abort. Each probe started a fresh
emulator and modeled the session manager. A separate source-level test exercised
context destruction, reopen and successful communication with mocked services.
A continuous teardown, reopen and successful communication through the linked
session manager remains unverified for both reviewed images.

The 1.2.4 descendant matched the vendor control's 2,047 ordered reclaim
mutations, final bytes and outcomes at all 189 cuts. Fresh and cold variable
statuses agreed, with differing intermediate flash bytes. The 1.3.2 FD matches
the hosted 1.3.1 FD. The 1.3.1 paired-cut receipt retains its own input identities.

Minimised-clone rebuilds reproduced the reviewed FD, BL1, BL32 and BL33 for
both custom images. BL31 differences were confined to the recorded build-time
and revision strings. The signed FIPs, full flash and OTA bytes differed.
This custom-image observation applies only to those two comparisons. The
separate stock O6 1.3.2 replay stopped when the recorded certificate rejected
BL33 at the digest check. The first differing BL33 byte was at offset 88.
Physical boot, cache coherency and SPI-NOR persistence require board evidence.

## Secure-world release gates for the reviewed O6 images

The historical 202608 builds above retain their own exact evidence. The
maintained profile uses shared StandaloneMM on EDK2 202611, the corrected
CIX TF-A BL31 and the maintained CIX OP-TEE port. The build pins all three
source trees independently of the normal-world EDK2 base. The six advisory
corrections include the user-TA lifetime prerequisites and cover both the
software and Arm CE AES-GCM backends. The port also retains the reviewed CIX
transport and abort cleanup.

The shared 202611 FD supersedes the proposed release-native 202208, 202411
and 202502 implementations for compatible normal-world clients. The older
clients use the same pinned Communication2 binary and variable operation
numbers. Newer clients keep the Communication2 fallback. The archived
native images retain their own inputs and qualification scope.

The supported-firmware workflow accepts exact O6 primary or reviewed boundary
targets for signed secure-world qualification. It validates the full trust
chain, the selected component objects and the exact FD in signed BL32. The
encrypted artifact is qualification evidence. It does not establish
physical boot or hardware qualification. The modeled variable and NOR tests
exercise the real FD with simulated platform services. Checks of the linked
session lifecycle on a complete execution environment remain a separate gate.

The 1.2.4 and 1.3.2 source-built BL32s above use the same OP-TEE 3.17
transport tree. Their generated configurations differ only in the input FD
path. Both enable unbuffered REE-FS TA loading, 32 threads, secure-storage TA
management, mbedTLS RSA and software AES-GCM. Both linked ELFs contain the
REE-FS loader, session management, shared-memory cleanup and RSA backend.
The following upstream corrections remain gates for these images.

| Gate | Upstream evidence |
| --- | --- |
| Verify shared TA code before it becomes available to another loader. | [Loader advisory](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-54jj-33v3-rfjm) |
| Protect sessions during open and close, and bound shared-memory cleanup. | [Session lifetime](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-5q7r-j8cx-5phg), [cleanup bounds](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-65w8-6mrg-52g7) |
| Check the REE-FS TA version before accepting a secure-storage bootstrap TA. | [Bootstrap version check](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-q4gh-qp34-v4wx) |
| Enforce the mbedTLS raw RSA input bounds and authenticate the same ciphertext bytes used by AES-GCM decryption. | [RSA bounds](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-gmqx-wv87-4wcp), [AES-GCM correction](https://github.com/OP-TEE/optee_os/security/advisories/GHSA-x5gf-gfcg-g325) |

Use upstream commit `d92053d2b7a00b22c06284de998a94754d881b63` as the
comparison point for a maintained OP-TEE port. It includes these corrections.
On 4 December 2026 the 4.11.0 tag lacked the RSA bounds in both operations,
and upstream had yet to tag 4.12.0. Porting requires requalifying the CIX
entropy/key services, FF-A handoff, STMM session lifecycle and NOR transport
on bound signed images. The production selector continues to default to
vendor trusted firmware. Its OP-TEE security status requires independent
vendor or binary evidence. [Upstream comparison point](https://github.com/OP-TEE/optee_os/tree/d92053d2b7a00b22c06284de998a94754d881b63)

Both reviewed TF-A sources and linked BL31s also lack three GICv3 corrections.
They order the EL2/EL1 SRE writes, wait for redistributor writes after disabling
LPIs, and restore the saved SCR_EL3. Sky1 calls the affected code at CPU
initialization and power-state transitions. Separate inspection of the pinned
stock BL31s found the same three instruction sequences on both releases.
Their SHA-256 hashes are
`aa083218bd9923e4c96df4a5f5d8a0e97dbcb259ca165319821f66f51f67e3f6`
(1.2.4) and `331b6e998e0c398a0df307d70135cb7744ca0366baafbb705fca2db863b9247c`
(1.3.2). Causation of a particular board's deep-resume failure remains
unverified. [Radxa issue 35 and upstream fixes](https://github.com/radxa/edk2-platforms/issues/35)

## Sky1 emulator checks

Run `make test-firmware-emulator` with Rust and Cargo available to run the
pinned sky1emu self-tests. The emulator comes from the reviewed commit
`b4f35820216a` and is built without Cargo network access. The production
gate uses Rust 1.85.1. Ordinary firmware builds have no emulator dependency.

To check an existing O6 vendor-backed SPI image, compare its SHA-256 with
the original build or distribution receipt, then run:

```sh
make qualify-firmware-emulator \
  EMULATOR_IMAGE=/path/to/cix_flash_all.bin \
  EMULATOR_IMAGE_SHA256=<verified-sha256>
```

Set `EMULATOR_AFTER_BUILD=standard` to run the same check after a local O6
build with vendor trusted firmware. The standard check executes BL2 from the
approved BL1 bytes in the image until the BL31 entry. The extended profile
(`EMULATOR_PROFILE=extended` or `EMULATOR_AFTER_BUILD=extended`) continues to
the modelled EL1 entry at the BL32 address. It requires the model to support
all instructions and registers the exact image reaches. The older O6 1.2.4
control hits an unmodelled register on that path. A zero process exit alone
does not qualify either boundary.

Both profiles model Sky1 devices and execute only EL3. They do not execute
the linked OP-TEE session manager or a StandaloneMM partition, test fused
boot policy, or establish hardware boot and flash recovery. The standard
production artifact check uses one primary O6 control selected after signing
and image validation. It carries the image, BL1 and BL2 digests into the
ordinary qualification artifact.

The maintained source BL31 checks non-secure SiP NOR buffers against its
effective memory mappings and bounds-checks SiP power-domain requests. Secure
OP-TEE NOR calls retain their existing contract. The source OP-TEE debug
service copies a bounded string from private partition memory before logging
it. These changes apply to source-built components. Follow the release-matched
vendor controls and their separate qualification records for vendor binaries.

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
