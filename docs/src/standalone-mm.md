# Trusted firmware and StandaloneMM

StandaloneMM provides secure SPI-NOR, UEFI variable and fault-tolerant
write services. OP-TEE loads it as an embedded component of the trusted
firmware package. Changing it can change how boot entries, setup settings
and Secure Boot variables are stored and recovered. Keep vendor trusted
firmware for regular testing. The source-built alternatives below need
a [full SPI image](install.md) and independent recovery.

## Trusted firmware selectors

| Selection | OP-TEE and StandaloneMM |
| --- | --- |
| `CIX_RELEASE=` | Stock vendor `bootloader2.img` |
| `CIX_RELEASE=1.2 STMM=vendor` | Existing curated CIX source and pinned vendor StandaloneMM; `v1.2` is an alias |
| `CIX_RELEASE=unofficial STMM=vendor` | Maintained source-built TF-A and OP-TEE with the pinned vendor StandaloneMM FD on the current profile |
| `CIX_RELEASE=unofficial STMM=unofficial` | Maintained TF-A and OP-TEE with the shared EDK2 202611 hybrid FD and three pinned vendor services on the current profile |
| `CIX_RELEASE=unofficial STMM=unofficial STMM_SERVICES=source` | Selects the shared EDK2 202611 FD with source NOR/FVB, serial and firmware-version services for O6 RELEASE qualification |

`STMM=vendor` is the default. Source-built trusted firmware is available
on reviewed custom O6 selections. The published vendor inputs remain the
default when `CIX_RELEASE` is empty. For original CIX source, use the
[retained TF-A snapshot](https://github.com/orion-unofficial/edk2-cix/tree/114fb20577bcc4038025de4e12bca60e04dd5212)
and the [retained OP-TEE snapshot](https://github.com/orion-unofficial/edk2-cix/tree/cc66640f3815da4defc50f72b66ae3bac97cd48a).
CIX's original upstream repositories are currently unavailable.

## Payload selection and verification

The hash of the selected vendor `bootloader2.img` identifies its
StandaloneMM and service checkpoint. Radxa 1.3.1–1.3.3 share the same
trusted FIP bytes. Radxa 1.2.4 has a separate checkpoint. The rendered
`src/cix-v1.2/release-payloads/standalone-mm/manifest.json` records the FIP,
OP-TEE and decoded image identities. The builder verifies the embedded
payload before signing and records its identity in
`Firmwares/vendor-stmm.json`. The
[signed-image workflow](stmm-actions.md) matches that receipt to the
OP-TEE bytes in the signed FIP.

## EDK2 release and boot-interface boundaries

The EDK2 version used for the normal-world UEFI payload in `bootloader3.img`
does not select the StandaloneMM version embedded in `bootloader2.img`.
The latter contains TF-A BL31 and OP-TEE BL32; OP-TEE loads its embedded
StandaloneMM payload. A 202608 UEFI build can therefore use the matched
legacy OP-TEE/StandaloneMM pair without adopting a newer MM boot interface.

Upstream EDK2 202411 is the last retained stable release whose ARM
StandaloneMM core entry code consumes `EFI_SECURE_PARTITION_BOOT_INFO`.
Starting with 202502, the entry implementation in
`ArmPkg/Library/ArmStandaloneMmCoreEntryPoint` consumes FF-A boot information
with HOBs or a firmware handoff transfer list. CIX OP-TEE v1.2 instead passes
`stmm_boot_info`, CPU information and appended CIX flash-region information.
The incompatibility concerns this OP-TEE-to-StandaloneMM handoff; it is not a
202608 TF-A requirement or a reason to reject newer normal-world UEFI builds.
The last legacy entry implementation is not, by itself, qualification of a
generic 202411 image for CIX NOR storage and platform services.

On supported O6 targets, `make build CIX_RELEASE=v1.2` checks payload
identity. The build stages the approved vendor image and rejects an OP-TEE output that does not
embed it before signing. A valid firmware-volume header or an EDK2 version
at or below 202411 is insufficient approval for a replacement. Keep this
check when adding source or hybrid StandaloneMM builds; qualify their own
entry/CPU interfaces and payload identity independently of the UEFI release.
Do not introduce a blanket EDK2 release ceiling for `bootloader3.img`.

The pinned-payload integration executes inside the rendered source tree because
direct developer builds do not invoke the outer build-branch caller. The helper
and payload inputs therefore belong to the retained firmware source;
qualification and report orchestration remain on `build`.

The current shared component compiles secure-world EDK2 202611 independently
of the normal-world release. Its FF-A boot-information capability check examines
that secure-world component. Normal-world 202208 retains the CIX MM
communication driver and the same variable-message structures used by the
modern secure-world variable service. The compatibility profile pins the
normal-world communication executable and trusted FIP separately for each
Radxa family. Normal-world FVB, variable-service and firmware layouts remain
release-owned.

## Modern StandaloneMM source integration

The modern boot interface is implemented on the maintained component branch,
behind `CFG_STMM_FFA_VERSION=12`. The default, `10`, retains the vendor-image
interface. The component rejects the two known vendor payloads when selected
with the modern interface. Upstream
OP-TEE supplies an FF-A 1.2 StandaloneMM loader interface and EFI HOB builders.
The backport retains the CIX NOR and debug services and leaves the global
OP-TEE FF-A version unchanged. Its HOB allocator corrects the upstream
free-memory-top calculation and checks bounds and arithmetic overflow.
Both configurations compile in the Linux buildbox, including the modern loader
with the hybrid payload described below. Focused C tests exercise the actual
helpers with mocked hardware. Failed TF-A NOR transactions terminate the secure
partition rather than returning to the vendor driver, which ignores failed
direct-response status. Subsequent recovery requires reopening the failed
partition; this does not make an interrupted flash update atomic.

The loader must provide an FF-A boot-information header and HOB descriptor,
the PHIT and firmware-volume HOBs, the non-secure communication-buffer HOB,
and the MM memory-reservation HOB. Modern ARM entry code expects the latter's
first four descriptors to describe the image, secure shared buffer, normal
communication buffer and heap, in that order. The CIX loader already knows
these addresses and sizes. Describe the decompressed image allocation, not
the compressed input length, and validate all bounds before entering it.

The runtime adaptation must also implement version/endpoint queries,
`FFA_MEM_PERM_GET`, `FFA_MEM_PERM_SET` and initialization completion through
`FFA_MSG_WAIT`. Modern entry assembly requests permissions for its embedded
stack before entering C code. Build the modern MM core and CPU driver together:
their entry-point protocol differs from the legacy CPU-entry HOB contract.
The existing direct-request MM communication path remains usable.

Preserve the CIX NVRAM GUID HOB consumed by the NOR, variable and FTW drivers.
Its GUID is `4c8167fc-5a9d-468e-a942-861fb50ab539`. Its payload is 36 bytes:
three little-endian 64-bit bases (variable, FTW working, FTW spare), followed
by three little-endian 32-bit sizes in the same order. This layout is recovered
from both supported vendor core binaries and matches the CIX OP-TEE flash
information. Serialize these fields explicitly; a naturally aligned C
structure may include trailing padding. The containing HOB is aligned to
eight bytes. Retaining the vendor NOR driver still requires this HOB.

These contracts establish a source-based integration route, not a qualified
replacement image. The public upstream RPMB example is not the CIX NOR target.
Retained CIX service executables need their MM protocols, buffer conventions,
PCD configuration and relocations checked against the replacement core. Keep
the pinned production payload until a replacement passes the qualification
below; do not weaken the payload guard merely to admit a newly built FD.

## Building the shared O6 integration

For example, select the Radxa 1.3.3 source target explicitly.

```sh
make buildbox-firmware-build \
    RELEASE=edk2-202611/radxa-1.3.3/unofficial \
    ARTEFACT_MODE=custom FIRMWARE_BOARD=O6 FIRMWARE_TARGET=RELEASE \
    FIRMWARE_DISTRO=trixie ENABLE_FIRMWARE_FIXES=true \
    ENABLE_CORE_ORDER=cix ENABLE_EXPERIMENTAL_UEFI_SETTINGS=false \
    DEBUG_VERBOSE=false CIX_RELEASE=unofficial STMM=unofficial
```

The normal-world 202208 / Radxa 1.3.3 target can use the same
secure-world component. For direct `src/Makefile` builds, select the O6
DSC explicitly. The build-branch wrapper does this for you.
The two source-owned rule fragments are
`src/stmm-integration-v1/selection.mk` and `payload.mk`. Use a rendered
target to get the matching component refs from `config/refs-cix.json`.

Build admission for hybrid StandaloneMM is limited to custom O6 RELEASE.
The table describes admitted source configurations. Compilation and signed
image evidence apply only to the tested inputs.

| Radxa | EDK2 combinations and build route |
| --- | --- |
| 1.2.4 | Shared 202611 on normal-world 202208, 202605 and 202611. The 202608 route remains historical. Other bases lack the signing and staging integration. |
| 1.3.1 | Shared 202611 on supported bases. The ordinary 202608 selector preserves the earlier shared route. The explicit 202608 `unofficial-checkpoint` selector preserves the release-native route. |
| 1.3.2 | Shared 202611 on supported bases. The earlier 202608 route remains available at its recorded checkpoint. |
| 1.3.3 | Shared 202611 on supported bases. Historical 202608 keeps its original admission policy. |
| 1.2.1–1.2.3 and 1.3.0 | Vendor trusted firmware. The hybrid route lacks reviewed source-owned signing and staging integration. |

Use the [StandaloneMM qualification workflows](stmm-actions.md) to distinguish
current signed-image checks from historical native compilation. Historical
adapters check exact preimages and require matching tooling, an isolated
worktree and separate caches.

The shared build compiles TF-A, maintained OP-TEE and hybrid StandaloneMM,
selects `CFG_STMM_FFA_VERSION=12`, verifies the embedded payload before signing,
and assembles the complete 8 MiB `cix_flash_all.bin`.
`STMM=vendor` remains the default and selects FF-A mode 10.

The hybrid artifact path includes `stmm_unofficial`. On boards,
validate FF-A initialization, cold-boot variable persistence and Secure
Boot state for the exact signed image. The signed-image checks alone
cannot establish those behaviors.

### Shared EDK2 202611 offline service builds

```sh
docker build -f scripts/ci/stmm.Dockerfile -t edk2-cix-stmm-qualification .
make build-stmm-component STMM_COMPONENT_SERVICES=source \
    STMM_COMPONENT_OUTPUT="$PWD/.worktrees/stmm-source-services"
```

The source selection links the source NOR/FVB, serial and version services and
records their executable hashes in `build.json`. Use
`STMM_COMPONENT_SERVICES=vendor` for the hybrid control, with
`STMM_COMPONENT_VENDOR_RELEASE=1.2.4` (default) or `1.3.1` for its pinned
vendor services. The output path must be new. Both selections produce an
offline `BL32_AP_MM.fd` for the FF-A 1.2 bridge and report the actual compiler,
container and component identities. On the maintained shared route,
`STMM_SERVICES=source` makes the same service selection in the signed image.
The normal build keeps vendor services as its default. Source-service images
require their own signed-image, lifecycle and physical qualification.

### Current qualification boundary

Qualification must establish the exact OP-TEE-to-StandaloneMM
producer/consumer compatibility for the selected releases and bind the signed
firmware payload to the tested compressed and decoded images. Preserve the
required authentication, cold-persistence, NOR/FTW mutation and interruption
comparisons, boundary controls, and parity with specific inherited failures.
Size, hash or case-count checks alone do not replace required byte-level and
behavioral comparisons. A restricted boundary control proves only the behavior
it actually exercises; it does not qualify the complete component or boot chain.
Keep full-image, emulated and physical-hardware evidence distinct.

Executing the actual hybrid AArch64 payload with the C-generated OP-TEE handoff
and modeled NOR services exercises initialization, memory permissions, ordinary
variable operations, authenticated PK enrollment/deletion, replay/tamper
rejection, and cold-start persistence. These checks are useful offline evidence;
they do not establish hardware boot, flash timing or power-loss behavior.

### NOR interruption results

With the retained vendor NOR service, the hybrid and vendor controls
recovered 149 of 189 sampled interruptions. Both lost the variable in the
same 40 cases (cuts 686–725). A restart after erasing the variable FV header
can cause the retained NOR service to reformat the store before FTW recovers
the spare copy. Replacing the variable and FTW executables alone left that
behaviour unchanged.

The tested shared 202611 **source-service** FD recovered all 40 affected
snapshots and the preceding passing control in the model. This evidence
applies to that payload and those inputs. It leaves physical power-loss
recovery and the behaviour of other vendor boot stages open. Retain the
paired controls and compare identical interruption states when changing
the recovery path.

## Historical EDK2 202608 hybrid qualification target

The historical 202608 component remains pinned in `config/refs-cix.json`.
Use the [historical qualification workflow](stmm-actions.md) and
[cache regression notes](standalone-mm-cache-contract.md#historical-202608-cache-regression-reproduction)
for release-native work. The 202608 full images for O6 on Radxa 1.2.4
and 1.3.1 passed offline signed-image, authenticated-variable and
cold-start model checks under their own component pins.

On 22 October 2026, an external O6 tester reported booting Radxa 1.3.1 on
EDK2 202608 with `CIX_RELEASE=unofficial STMM=unofficial`, following build
commit `51f68318c9` and StandaloneMM correction `0b9f807bf3`. The flashed
image digest was unconfirmed. The kernel used `acpi=off efi=noruntime`.
This is historical tester-reported boot evidence only. ACPI, EFI runtime
variables and the shared 202611 implementation remain outside its scope.
