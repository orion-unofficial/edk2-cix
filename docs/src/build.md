# Build

This repository is normally built from the `build` branch. The build branch is
an orchestration layer: it selects EDK2, CIX, Radxa, and unofficial source
versions, renders a normal firmware source tree, then delegates the firmware
build to that rendered tree.

For a quick overview, run:

```bash
make help
make help-vars
make help-source-targets
```

## Build One Firmware Image

A targetless invocation rebuilds the stock Radxa release selected by
`firmware_profile_policy.profiles.upstream.replay_version` in
`config/policies.json`. It uses the release's original EDK2 202208 source
and compares the rebuilt payload byte-for-byte with the published package.

```bash
make
make FIRMWARE_BOARD=O6N
```

The `latest` profile instead builds from the latest maintained source stack.
It does not enable the project's opinionated fixes unless asked:

```bash
make PROFILE=latest
make PROFILE=latest ENABLE_FIRMWARE_FIXES=true
```

The `latest` stack follows `unofficial_source_policy.lines[default_line]` in
`config/policies.json`, retaining the matching vendor-signed BL1, BL31 and OP-TEE.
Run `make help` to display the selected EDK2 and Radxa releases.

For supported custom O6 builds, [trusted firmware options](build-variables.md#vendor-trusted-firmware)
let you select source-built BL31 and OP-TEE with vendor or shared StandaloneMM.
The [sensor fusion hub](build-variables.md#sensor-fusion-hub-selection) has a
separate experimental source option that requires vendor trusted firmware.
Vendor components remain the default. Passing [certificate-chain validation](firmware-chain-validation.md)
does not establish that an image boots on hardware.

For a lower-level source build, choose the board and target explicitly:

```bash
make build FIRMWARE_BOARD=O6 FIRMWARE_TARGET=RELEASE
make build FIRMWARE_BOARD=O6N FIRMWARE_TARGET=RELEASE
```

`FIRMWARE_BOARD=O6|O6N` selects the board. `FIRMWARE_TARGET=RELEASE|DEBUG`
selects the EDK2 build target. The defaults are `O6` and `RELEASE`.
The output product is derived from the board: `orion-o6` or `orion-o6n`.
Select only `FIRMWARE_BOARD`; there is no supported cross-board product
combination. Matching legacy `FIRMWARE_PRODUCT` arguments are accepted for
compatibility; mismatched values fail before building.

Builds check that BL1 retains the selected vendor's exact bytes and attempt
vendor signature verification. Verification rejection fails the build;
an unavailable verifier produces a warning. See
[Bootloader1 Validation](bootloader1-validation.md) for platform support,
reports, and the limits of this check.

To build an explicit source combination, set `RELEASE` to one of the source
targets listed by `make help-source-targets`:

```bash
make build \
  RELEASE=edk2-202608/radxa-1.3.3/unofficial \
  FIRMWARE_BOARD=O6N \
  FIRMWARE_TARGET=RELEASE
```

### Maintained release families

Stock upstream support covers the releases listed in
`firmware_qualification_policy.stock_radxa_releases` on their original EDK2
202208 base. Each uses its own `source/vendor/radxa/<version>/edk2-stable202208`
input and the shared `source/unofficial/edk2-stable202208` replay tools and
validation profiles. The workflow also tests packages listed in
`replay_only_radxa_releases` on both boards.

Radxa 1.2.0-1 remains replay-only. The [pinned Bookworm replay](https://github.com/orion-unofficial/edk2-cix/actions/runs/49131078380)
matched the full vendor images byte for byte on both O6 and O6N.
Its O6 package uses PM configuration 3.1. The matching board sources generate
3.0, so this one replay uses the digest-checked 3.1 binary from the vendor tree.
O6N still regenerates its PM configuration. This adds no custom firmware target.

Select the desired release and board explicitly.

```bash
make deterministic-replay REPLAY_VERSION=1.2.4 FIRMWARE_BOARD=O6
```

The primary custom targets combine the baseline and maintained EDK2 releases
with the retained Radxa baseline and maintained Unofficial release. These are
selected by `firmware_qualification_policy` and `unofficial_source_policy`.
On 202208 these apply our changes directly to the named Radxa release. The newer EDK2 targets additionally
uplift that release. The `/unofficial` source suffix does not itself enable
optional fixes: select `ENABLE_FIRMWARE_FIXES=true` for those.

The primary CI matrix keeps EDK2 202208 and Radxa 1.2.4 as baselines.
For each primary pair it builds every combination of fixes and experimental
menus on O6, and the fixes-on, menus-off configuration on O6N. Stock replay
runs separately on both boards. Other historical targets remain available
with their own [validation limits](release-qualification.md). See
[Maintenance and CI](maintenance-and-ci.md) for the full policy.

### Stage or package an image

To stage a payload under `dist/firmware/`, use:

```bash
make buildbox-firmware-stage FIRMWARE_BOARD=O6N
```

To create distributable archives for one selected board and source target, use:

```bash
make zip FIRMWARE_BOARD=O6
make targz FIRMWARE_BOARD=O6
```

`make build-all` is intended for maintainers producing a complete distributable
bundle of all supported firmware build variants for one board and source
target. Here, a firmware build variant is one output selected by the rendered
firmware tree's own build matrix, not a different EDK2/CIX/Radxa source
combination. It is broader than most single-user builds.

### Identify the image that was tested

Keep the exact invocation, repository commit, output filename, SHA-256 digest
and flashing method with a report from a test on hardware. Hash both the build
output and the file actually copied beside `startup.nsh`; keep the complete
updater and UART logs. When an existing SPI readback is available, compare it
with the intended image while accounting for known mutable regions. A stated
command, version label or successful boot alone does not prove which file was
built or written. Current O6 deployment uses a complete 8 MiB flash overwrite
from the UEFI shell. The generated OTA image (`cix_flash_ota.bin`) is not
currently usable and contains only `bootloader3.img` (UEFI); it would not
replace BL1 or BL2. Use the full image to qualify a changed trusted-firmware
chain, including the [pinned StandaloneMM component](standalone-mm.md).

`BuildOptions` records EDK2's command-line defines, not every packaging option.
Custom builds with experimental settings also show the rebuild command in
**System Information** and save `firmware-rebuild.txt` and
`firmware-rebuild.json` beside the output. See the
[rebuild recipe](build-variables.md#rebuild-recipe-in-system-information).
Neither a recipe nor a version label replaces the image hash and validation
reports when identifying all components of the running firmware.

Changing supported firmware configuration switches in the same build directory
invalidates the selected board/target's previous outputs and staging files.
Regression tests toggle the switches in both directions using the source
Makefile's configuration rule and check argument forwarding through the build
wrappers. Cached compiler results and downloaded sources can still be reused.
Only use an image from a successful invocation; a failed build can leave an
older image in the mirrored output directory. Custom builds print the final
full-flash image's exact path and SHA-256 digest to identify that invocation's
output.

### Edit a rendered source tree

Render the desired source target once, then edit and build that worktree
directly. Invoking the build-branch renderer again selects the recorded source
refs and does not incorporate those local edits. Use `CIX_RELEASE=v1.2` when
working on `src/cix-v1.2/tf-a` or `src/cix-v1.2/tee`; without that opt-in the
build retains the vendor trusted firmware. Use `CIX_RELEASE=unofficial` for
the maintained `src/cix-v1.2/tee-unofficial` component. Keep `STMM=vendor`
until a reconstructed payload is qualified.

For the source-built CIX path, Make checks a generated
`.cix-release-bootloader2-inputs` stamp in the board's staging directory before
considering `bootloader2.img` up to date. It uses the same TF-A, OP-TEE, helper,
compiler, build-mode, fix-selection and STMM fingerprints as the intermediate
cache. Source edits, additions, deletions and renames trigger BL2 reconstruction,
including edits whose file timestamps were preserved. Generated TF-A and OP-TEE
outputs are excluded, and unchanged fingerprints preserve the stamp's timestamp.
There is no need to delete `src/Build/<board>/<target>_GCC{,.build}` after a
trusted-firmware source edit. Compiler caches and unaffected content-addressed
intermediates remain reusable.

This check runs inside the rendered tree because direct developer builds do
not invoke the build-branch caller. A failed fingerprint or BL2 rebuild fails
the Make invocation; use only outputs from a successful build.

### Compiler warnings

Both artifact modes should resolve warnings and errors. Exact upstream replay
must also preserve vendor artifacts byte for byte. Where fixing a known vendor
warning would change those artifacts, a targeted exception may hide that warning
with `V=0 DEBUG=0`. Unknown warnings and all failures remain visible. `V=1`
shows raw build commands; `DEBUG=1` enables tooling tracebacks and unfiltered
diagnostics. Neither selects debug firmware or changes a command's exit status.

EDK2's GCC compilation already uses `-Werror`. Existing upstream and platform
exceptions remain in the tool definitions and module INF files; for example,
OpenSSL demotes selected `maybe-uninitialized`, `unused-but-set-variable` and
format diagnostics. This is not a claim that every warning category is enabled
or fatal, and successful compilation is not a substitute for image validation.

In custom mode the pinned ACPICA host compiler is built with its fatal
C-warning policy. Bison also uses `-Werror`, with only the POSIX Yacc compatibility category
disabled: ACPICA needs Bison's `%expect` extension and uses `-y` for the expected
generated filenames. Other grammar warnings fail provisioning. Regression
tests exercise both cases. Custom AutoGen also treats warnings as errors using
`build -w`. The custom overlays repair the DpuDxe library-class mismatch and
LZMA library declaration while retaining the decompressor constructor.
Upstream mode retains its targeted warning exceptions. The ASL compiler's final warning count does not
describe warnings emitted earlier while building the host tools.

## Sky1 emulator checks

Local checks are optional. Install Rust and Cargo and run the pinned
emulator's self-tests with `make test-firmware-emulator`. The first run
retrieves the source pinned in `config/firmware-emulator.json`. Cargo
builds it offline.

To check an existing O6 full SPI image with vendor trusted firmware, use
the SHA-256 from its verified build or distribution receipt. To check a new
image, enable the post-build check on a single O6 build.

```bash
make qualify-firmware-emulator \
  EMULATOR_IMAGE=/path/to/cix_flash_all.bin \
  EMULATOR_IMAGE_SHA256="$verified_sha256"

make build FIRMWARE_BOARD=O6 EMULATOR_AFTER_BUILD=standard
```

The standard profile runs BL2 from the approved BL1 payload to BL31 entry.
The extended profile continues to the modelled EL1 handoff at BL32. Select
`EMULATOR_PROFILE=extended` for an existing image or
`EMULATOR_AFTER_BUILD=extended` for a new build. The O6 1.2.4 control reaches
an unmodelled register on the extended path.

Both checks require the expected stop and a fault-free return audit.
They execute only EL3. They cannot verify linked OP-TEE and StandaloneMM
services, hardware boot, fused policy or flash recovery.

## Install A Built Payload

`make install` builds and stages one selected payload, checks that the install
root is mounted read/write and has enough free space, and refuses to overwrite
existing firmware files unless `FORCE=1` is set.

```bash
make install FIRMWARE_BOARD=O6 INSTALL_ROOT=/boot/efi
make install FIRMWARE_BOARD=O6 INSTALL_ROOT=/boot/efi FORCE=1
```

Set `INSTALL_ROOT=/boot` or another mount point if your system does not use
`/boot/efi`.

## Build Modes

`PROFILE=upstream|latest` controls a targetless `make`:

- `upstream` is the default and performs exact replay of the Radxa release
  selected by policy
- `latest` selects the latest maintained source target, uses the custom-capable
  build path, and leaves `ENABLE_FIRMWARE_FIXES=false`

`ARTEFACT_MODE=custom` is the lower-level mode that permits the source
replacements and feature switches carried by the selected source target. It
does not enable those optional firmware fixes by itself.

`ARTEFACT_MODE=upstream` keeps the vendor-style build path for qualification
and replay checks. It is useful when comparing against a published Radxa
release, but it rejects custom-only feature variables.

For the fuller variable reference, see
[`build-variables.md`](build-variables.md).

## Replay A Published Vendor Release

Use the build-branch wrapper when you want one command to render the
replay-capable source target and run the byte-identical vendor replay build:

```bash
make deterministic-replay FIRMWARE_BOARD=O6
make deterministic-replay FIRMWARE_BOARD=O6N
```

By default, the target reads the upstream replay version from
`config/policies.json`, renders `edk2-202208/radxa-<version>`, and resolves the
matching release package from `radxa-pkg/edk2-cix`, downloads it under
`.cache/edk2-cix/firmware/replay/downloads/`, and delegates to the rendered
firmware tree's `deterministic-replay` target. The rendered target extracts
the vendor timestamps and signing certificate inputs, rebuilds
`ARTEFACT_MODE=upstream`, compares the rebuilt payload against the release
payload when available, and runs the strict checked-in hash validation profile.

To replay a historical package you already downloaded, select its version explicitly:

```bash
make deterministic-replay \
  FIRMWARE_BOARD=O6 \
  REPLAY_VERSION=1.3.1 \
  REPLAY_INPUT=/path/to/edk2-cix_1.3.1_all.deb
```

`REPLAY_INPUT` may also point at an extracted release directory or directly at
`cix_flash_all.bin`. For a raw `cix_flash_all.bin`, also provide
`REPLAY_BUILD_OPTIONS=/path/to/BuildOptions` when available, or
`REPLAY_BUILD_DATE=<iso8601>` when it is not.

For pinned replay, `REPLAY_DOWNLOAD=0` without `REPLAY_INPUT` reuses available
cached inputs or the recorded release inputs. The strict hash checks still
apply. A direct byte comparison needs the published reference payload. Supply
it explicitly or allow the download for a fresh comparison. Rolling Bookworm
always requires an explicit input or a download.

This target deliberately uses the release-specific Radxa source on the EDK2
202208 baseline even when the default build target has moved on. It overlays
the maintained build infrastructure, not unofficial firmware source. Post-202208
source targets can still use `ARTEFACT_MODE=upstream` for closest-to-upstream
diagnostics, but they are not byte-identical replays of the original published
vendor images.

Each supported board and release has a package hash, build timestamp,
certificate hashes and a strict validation profile. Check
the `stock_radxa_releases` and `replay_only_radxa_releases` lists under
`firmware_qualification_policy` in `config/policies.json` for coverage. A source ref alone does not establish that a published image
can be reproduced. The vendor tag's prerelease label has no bearing on
replay eligibility.

## Repository Maintenance

Persistent materialised branches, source integration and uplift, help-cache
maintenance, documentation builds, CI, and maintainer validation are described
in `MAINTENANCE.md` at the repository root.
