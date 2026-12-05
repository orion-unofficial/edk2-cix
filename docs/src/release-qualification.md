# Firmware build validation

The primary custom targets are the vendor baseline EDK2 `202208` and the latest
EDK2 release selected in `config/policies.json`. EDK2 `202605` is an ordinary
historical release. Run `make help-source-targets` to inspect available targets and
the maintained qualification matrix. CI derives that matrix from the live
source manifests and policy, rather than a stored inventory of past builds.

A successful build applies to its exact source, board, toolchain and options.
It does not establish that another source revision or configuration compiles,
or that an image boots and operates correctly on hardware. In particular,
source-built CIX trusted firmware and StandaloneMM require a hardware boot and
variable-persistence check after build validation.

Each generated image must pass its image-size, flash-layout, BL1 payload and
signature-chain checks. Keep the image hash and generated validation reports
with the output being tested. Source-policy and rendered-tree checks establish
that the selected inputs match the requested target; they do not replace a
firmware build or hardware testing.

Stock byte-identical replay uses the EDK2 `202208` vendor source, pinned replay
toolchain, timestamps and signing inputs. Compare the generated artifacts with
the published Radxa package. A successful compile alone does not establish a
byte-identical replay. The supported replay workflow obtains its reference
artifacts from the vendor package rather than historical qualification reports.

See [building firmware](build.md), [BL1 validation](bootloader1-validation.md),
[firmware-chain validation](firmware-chain-validation.md) and
[StandaloneMM](standalone-mm.md) for the current commands and constraints.

## Matrix campaign

The manually dispatched supported-firmware workflow accepts one `edk2_release`
per run, including point releases. Each shard requires both boards on every
maintained Radxa release with firmware fixes and experimental settings enabled.
The retained and current Radxa releases additionally exercise every fixes/menu
combination at baseline, current and newest EDK2. The ordinary primary workflow
retains its full option matrix. The two CIX-signed O6 controls run on their
respective primary EDK2 shards. To reproduce the historical Radxa 1.3.1/202608
checkpoint, use
`RELEASE=edk2-202608/radxa-1.3.1/unofficial-checkpoint` for O6 and O6N. The ordinary `unofficial` name preserves its former line tip
and legacy workspace protocol for isolated historical builds.
A missing source target fails enumeration.

Each supported-matrix build records its rendered Git commit, full-flash hash
and BuildOptions hash under the build lock. The artifact validator checks
the commit object's tree against the selected render and requires both the
BL1 and full-image chain reports. These requirements apply to new runs.
Earlier runs retain the evidence originally archived for them.

Use an explicitly approved candidate staging ref for unpublished inputs.
Verify its full commit before dispatch. Compare the job set to the enumerated
shard and retain the exact artifact hashes and evidence before expiry. A manual
dispatch with `edk2_release` and `build_keys` can schedule a JSON array of exact
row keys from that shard. It qualifies only the selected rows. The shard’s
ordinary source checks and applicable controls still run. Retry
the failed job or shard on that same ref. A changed candidate needs its own
comparison of source, harness, inputs and affected outputs.

## Physical qualification sequence

1. Coordinate exclusive O6 access with kernel qualification. Identify board,
   DRAM part and capacity, firmware and boot media. Retain the known-good boot
   entry, complete SPI readbacks and a verified independent recovery route.
   Start UART before power-on. A baseline that requires flashing has its own
   authorization and recovery gate.
2. Share a normal boot for UART, UEFI version, Setup form open/exit, ACPI,
   boot inventory, known-good kernel, storage and passive PCIe topology.
   Record the exact image and kernel. Exercise a harmless numeric Setup
   save only under permission for persistent variable changes. Check the
   value across the next planned restart. The PCIe topology workload has
   separate direct/switch and endpoint controls. [PCIe sequence](pcie-smmu-qualification.md)
3. On a separately admitted signed STMM image, establish normal boot,
   FF-A initialization and variable-service availability before testing
   writes. Combine authorized authentication rejection and persistence
   observations with the planned warm restart and cold boot. Retain the
   before/after variable values, mode and UART evidence. Stop on unexpected
   state, loss of boot or secure-world faults. Key changes and power-cut
   experiments require their own scope. [Secure Boot procedure](secure-boot-hardware-validation.md)
4. Use the spare 32 GiB O6 and exact stock 1.3.2 control for DDR work.
   Compare two independent full reads before changing Setup. Follow the
   Inline-only sequence, including the cold-training and memory-map gate
   before booting an OS. Keep Link ECC, optional MBIST and MTE off. Stop
   on indeterminate persistence or ownership. Follow the distinct SE identity,
   pending-event, CDOB lifetime, controller-access and cold-recovery gates
   before any IRQ handoff. An ambiguous handoff precludes retry and DDR status
   acknowledgement. [DDR admission and recovery](ddr-ecc-qualification.md)
5. Qualify the 32 GiB Hynix O6N on the exact fixes-enabled candidate with
   training from cold power, then warm restart and memory stability checks.
   Record the detected part, board, capacity and trained frequency. Foresee
   and O6 observations cannot establish Hynix O6N behavior. Keep PCIe
   topology changes, deep resume, experimental DDR ownership and flash
   interruption out of this comparison.
