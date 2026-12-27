# Trusted firmware and StandaloneMM

StandaloneMM provides secure SPI-NOR, UEFI variable and fault-tolerant
write services. OP-TEE loads it as an embedded component of the trusted
firmware package. Changing it can change how boot entries, setup settings
and Secure Boot variables are stored and recovered. Keep vendor trusted
firmware for regular testing. The source-built alternatives below need
a [full SPI image](install.md) and independent recovery.

## Trusted firmware selectors

[Component profiles](source-checkpoint-maintenance.md#maintained-trusted-components)
pair StandaloneMM with the appropriate OP-TEE and TF-A sources. The EDK2
suffix on StandaloneMM describes its own source base. Component naming
does not select a different firmware mode.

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

## OP-TEE and StandaloneMM handoff

Normal-world UEFI (BL33 in `bootloader3.img`) and secure-world EDK2
have independent versions. OP-TEE (BL32 in `bootloader2.img`) supplies
the MM boot interface. Pin the normal-world communication driver and
trusted FIP for each Radxa family. Keep the identity check inside the
rendered source so direct builds also verify the embedded FD before signing.

- `CFG_STMM_FFA_VERSION=10` selects the vendor interface. CIX passes
  `stmm_boot_info`, CPU records and flash information. EDK2 202411 was the
  last retained stable MM entry using `EFI_SECURE_PARTITION_BOOT_INFO`.
  A legacy source build still needs the CIX flash-region adapter and
  matching CPU and FF-A libraries.
- `CFG_STMM_FFA_VERSION=12` selects the bridge to shared EDK2 202611
  and rejects the pinned legacy FDs. It leaves OP-TEE's global FF-A
  version unchanged. Since 202502 the Arm MM entry expects FF-A boot
  information with HOBs or a transfer list. Build the MM core and CPU
  driver together. The CPU entry protocol changed too.

For the modern bridge, provide the FF-A boot header and HOB descriptor,
PHIT, firmware volume, non-secure communication buffer and MM memory
reservation HOBs. The first four reservation descriptors must cover the
**decompressed** image allocation, secure shared buffer, normal
communication buffer and heap, in that order. Check arithmetic overflow,
bounds and free-memory top. Support version and endpoint queries,
`FFA_MEM_PERM_GET` and `FFA_MEM_PERM_SET` from entry. Assembly requests stack
permissions before the core enters C. Initialisation completes via
`FFA_MSG_WAIT`. Retain direct-request MM communication.

The NOR, variable and FTW drivers consume CIX NVRAM GUID HOB
`4c8167fc-5a9d-468e-a942-861fb50ab539`. Serialise its 36-byte payload
explicitly in little-endian order. Write the three 64-bit bases for the
variable store, FTW working area and spare, then the three 32-bit sizes
in the same order. Align only the containing HOB to eight bytes.

## Secure EL0 cache coherency

Bind `CacheMaintenanceLib` to `MdePkg/Library/BaseCacheMaintenanceLibNull`
only with `StandaloneMmPeCoffExtraActionLib` and `StandaloneMmMmuLib`.
After relocation, `UpdatePeCoffPermissions` requests read-only executable
code via FF-A. Data and any code denied execution must remain non-executable.

OP-TEE's `spm_handle_set_mem_attr` calls `vm_set_prot`. For nonpaged
writable regions losing write access it cleans the data cache
(`DC CVAC`, `DSB SY`) and invalidates the instruction cache
(`IC IALLUIS`, `DSB ISH`, `ISB`) at EL1. The decompressed FD needs this
transition too. Older loaders may remove write access before granting
execution. A paged loader needs a separate coherency review.

The ordinary Arm cache library can trap here. `ESR_EL1=0x6232c001`
identifies `MRS X0, CTR_EL0` with UCT clear. Preserve the UART log,
PC/LR, SCTLR_EL1, MPIDR, runtime FD base, exact FD, signed image hash,
matching ELF, linker map, compiler and source pins. Verify the linked
libraries and permission transitions. Do not enable UCT/UCI globally.
When changing MM, invalidate both the FD and dependent OP-TEE build
caches and requalify the assembled signed image.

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

Follow the [qualification workflows](stmm-actions.md) for the exact
signed image. The retained NOR service ignores failed direct responses.
On TF-A NOR failure the bridge terminates the partition. Recovery
requires reopening it and may still lose an interrupted update.

If the variable FV header has been erased at restart, the vendor NOR
service can reformat the store before FTW restores the spare. Keep
interruption cuts 686–725 and the preceding passing control as paired
regressions. The shared source-service FD from the
[O6 signed-image run](https://github.com/orion-unofficial/edk2-cix/actions/runs/49670722027)
was byte-identical across 1.2.4 and 1.3.3. In emulation it recovered
all 41 saved states to the same NV bytes and variable value. An ignored
program or erase during recovery stopped the transaction and a subsequent
cold start recovered the store.

Busy clear alone cannot show that a program or erase took effect. The
source service checks the changed range by reading it back. Run
`python3 -m unittest discover -s scripts -p test_stmm_nor_recovery.py`
for errors and dropped commands through the NOR stub. Use the
[FD lifecycle check](stmm-actions.md#offline-lifecycle-check) for the
variable update path. Linked execution, hardware readback latency and
physical power-loss recovery still need qualification.

On 22 October 2026, an external O6 tester reported booting Radxa 1.3.1 on
EDK2 202608 with `CIX_RELEASE=unofficial STMM=unofficial`, following build
commit `51f68318c9` and StandaloneMM correction `0b9f807bf3`. The flashed
image digest was unconfirmed. The kernel used `acpi=off efi=noruntime`.
This is historical tester-reported boot evidence only. ACPI, EFI runtime
variables and the shared 202611 implementation remain outside its scope.
