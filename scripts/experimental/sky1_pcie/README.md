# Sky1 outbound I/O experiment

Run `PYTHONPATH=scripts python3 -m unittest discover -s scripts/tests -p test_sky1_pcie_experimental.py`.
The host test supplies retained Radxa 1.2.4 and 1.3.3 DXE records, EDK2
202208 and 202611 headers and instrumented controller, configuration
and CPU memory backends. No firmware target links this code. There is no
hardware backend or ACPI installation path.

## Geometry

`PcieInitDxe.efi` contains four 48-byte records per port from offset
`0xaf41`. Slots 0 and 1 describe configuration cycles, 2 and 3 describe
low and high memory. Each DXE writes and reads twelve words per slot.
The planner checks the seven documented words against `PlatformPcieLib.h`
and the retained encodings. The transaction requires the other five words
to remain zero and leaves both configuration slots unchanged. In particular, slot 2 describes 512 MiB on
x8. The alternative PRC0 ceiling of `0x6fffffff` has no counterpart in that
recipe. The five aligned 16 GiB high matches fill
`[0x800000000, 0x1c00000000)`. Beyond them, Sky1 `MemoryMap.h` places STM
at `0x1cb0000000` and high DDR at `0x8000000000`. Free address space alone
does not establish additional fabric decode.

The [Sky1 driver](https://github.com/torvalds/linux/blob/v7.2/drivers/pci/controller/cadence/pci-sky1.c),
[HPA register definitions](https://github.com/torvalds/linux/blob/v7.2/drivers/pci/controller/cadence/pcie-cadence-hpa-regs.h)
and [HPA outbound implementation](https://github.com/torvalds/linux/blob/v7.2/drivers/pci/controller/cadence/pcie-cadence-hpa.c)
provide field and address references. The C experiment is independently
implemented. A 5-bit index and 128-byte stride fit the register block.
The [Radxa BSP](https://github.com/radxa/kernel/blob/77736302973085a9d0ffb397ec4ee4ef795160f4/drivers/pci/controller/cadence/pcie-cadence-ep.c#L666-L667)
uses `CDNS_PCIE_MAX_OB` (15) as an endpoint default. The
[host driver](https://github.com/radxa/kernel/blob/77736302973085a9d0ffb397ec4ee4ef795160f4/drivers/pci/controller/cadence/pcie-cadence-host.c#L555-L600)
assigns slots by resource order. Neither establishes the implemented host
count or overlap priority. The planner accepts an explicit mask of free slots,
replaces one memory match and tiles the remaining memory exactly with
aligned powers of two. It rejects insufficient capacity.

| Hypothetical layout | Total slots including both configuration slots | Remaining memory |
| --- | ---: | --- |
| x8 low prefix of 1 MiB | 13 | 511 MiB low, 16 GiB high |
| Any high prefix of 1 MiB | 18 | Full low, 16 GiB less 1 MiB high |
| Any high prefix of 1 GiB | 8 | Full low, 15 GiB high |

The 1 MiB step preserves bridge memory window granularity. A normal
message consumer can reserve the first MiB and use a 128 KiB match,
with I/O in the second MiB. The [BSP suspend path](https://github.com/radxa/kernel/blob/77736302973085a9d0ffb397ec4ee4ef795160f4/drivers/pci/controller/cadence/pci-sky1.c#L2485-L2574)
sends PME Turn Off through that region and [restores host configuration](https://github.com/radxa/kernel/blob/77736302973085a9d0ffb397ec4ee4ef795160f4/drivers/pci/controller/cadence/pcie-cadence-host.c#L704-L731)
after reset. Generic enumeration has no established need for that consumer. Preserving full low memory allows an aligned 512 MiB
x8 BAR, at the cost of the largest aligned high BAR. High I/O still needs
proof of type routing and a device memory mapping for the carved CPU
range. The early Sky1 device map covers only addresses below 2 GiB. In
`PciHostBridgeDxe`, `AddIoSpace` registers a host I/O range. The separate
memory path applies `EFI_MEMORY_UC` only to the remaining memory windows.

## Transaction and recovery

The retained port table at `0xae65` has a 44-byte stride. Both DXEs write
`0x00344918` to port offset `0x4c14` and read it back (1.2.4 RVA `0x500c`,
1.3.3 RVA `0x5030`). The value leaves bits 22 and 23 clear. These are the
[HPA type 1 I/O window enable and width](https://github.com/torvalds/linux/blob/v7.2/drivers/pci/controller/cadence/pcie-cadence-hpa-regs.h#L57-L74).
Actual writability after vendor initialization is unresolved.

`Sky1ConfigureRoot` requires a complete slot bitmap and independent evidence
for the precise route and its rollback. Under exclusive, quiesced ownership
it shrinks one existing match before adding slots, preserves unrelated fields
and updates the bridge capability last. The backend drains each write before
readback. Only a full image match allows `Sky1PrepareRoot` to update a private
UEFI template. Installed resources remain outside the experiment.

`Sky1RootTransfer` and `Sky1DescribeRoot` recheck the generation, link,
controller image, command bits and assigned endpoint BAR. They follow
the allocator's exact path through nested type 1 bus and I/O windows.
Secondary reset, ISA holes, VGA aliases, subtractive decode and disabled
ranges block the call. The host test covers a direct endpoint and a switch
with two intervening bridges on each root.
Only the latter requests authorization to describe the root to an OS.
`Sky1IoProducer` and `Sky1PortTransfer` are lower-level snapshot tests.
The harness drops and fails each forward write independently. Fallback after
mutation requires verified restoration. An undrained write, ownership loss
or failed recovery leaves the transaction unusable.

## Integration boundary

The retained `PcieInitDxe.depex` requires the PCD protocol. The link-up
store precedes outbound programming in both binaries (1.2.4 RVAs
`0x4c2c` and `0x5124`, 1.3.3 RVAs `0x4c50` and `0x5148`). An E300
progress code covers the loop, including skipped ports.

For future integration, the EDK2 DXE dispatcher supports an `AFTER`
dependency on the PcieInitDxe file GUID in the same firmware volume.
A companion can signal a completion protocol required by the host
bridge dependency expression, preserving its existing CPU dependencies.
This orders dispatch only. Check each linked port's actual route in
`PciHostBridgeGetRootBridges` before GCD registration and enumeration.
Reset, resume or handoff invalidates the generation. A real backend still
needs evidence of slot availability, zero-state semantics, fabric decoding,
safe traffic exclusion and reset ownership. Keep Cadence-owned boots
independent.

Use 64 KiB translated to PCI zero for the 16-bit case. CIX groups both
BAR widths as Io16. The 1 MiB translated and identity cases require
verified 32-bit bridge forwarding and suitable endpoints. The modeled
UEFI aperture translates by PCI minus CPU. GCD allocates at distinct
host addresses using the 44-bit Sky1 CPU I/O HOB. Bridge base/limit and
BARs use PCI addresses. ACPI producers need the opposite offset, with
`QWordIO` for high CPU addresses. Linux logical ports are a separate
remapping. The offline producer serializes one descriptor from the
validated route and an independently supplied bridge address width. The
test parses its bytes and models five consecutive Linux port allocations
for each layout. An all-zero bridge pair remains
ambiguous, even when Linux assigns resources. These checks neither
install AML nor establish register writability.

The experiment accepts the original root bridge PCI address and delegates
to CPU **Mem** once. Standard root bridge **Io** already subtracts the
UEFI translation before delegating to Arm CPU **Io**, which caps ports
at `0xffff` and adds a global translation. Neither successful simulated
access nor observing assigned BARs proves real I/O transactions. A
documented endpoint operation with independently verifiable results,
bridge and endpoint decode, reset behavior and OS handoff remain open.

## RTL8126 preboot check

On Linux with Python and Unicorn 2.1.4, run
`python3 scripts/experimental/sky1_pcie/probe_undi.py RtkUndiDxe.efi`.
Use the unmodified file from
`src/edk2-platforms/Platform/Radxa/Drivers/RTL8126/AArch64` on either
current Radxa source line. The probe runs the pinned Supported and Start
callbacks with synthetic PCI3/4 configuration and UEFI services. By default it stops
at the first device request. The driver tolerates refusal of port decode
and requests a BAR2 read with memory and bus mastering enabled. If bus
mastering disappears after enable, Start can return success after cleanup.

Use `--firmware cix_flash_all.bin` to run UNDI, SnpDxe and
NonCoherentIoMmuDxe from the signed image. Use `--snp SnpDxe.efi`
with the individual UNDI file for synthetic identity DMA. Both modes
require the pinned executables from the O6 Radxa 1.2.4 EDK2 202611
compatibility build. The probe executes the SNP entry, binding and
protocol callbacks and compares Ethernet frames before and after reset.
No packets leave the emulator.

The full image test routes PCI DMA calls into the packaged DMA protocol.
The harness supplies boot services, the default non-Android DMA limit,
memory attributes and CPU cache callbacks. It checks the requested cache
operations, page lifetimes and mapping cookies. It does not execute
PciBusDxe, physical cache maintenance or an SMMU.

Add `--lifecycle` to `--firmware` for eleven additional cases per root,
port BAR and chip revision combination. To compare the same packaged
SNP and DMA drivers with a privately supplied Realtek 2.081 driver, add
`--compare-2081 arm64/RtkUndiDxe.efi`. The probe checks the separate PE
hash and runs both drivers independently. It never updates the image.

The probe checks the following observed defects. A pass means the
outcomes were reproduced.

* Binding and initialisation leave two 32-byte common mapping records
  after disconnect. Shutdown and reinitialisation leave three. Rebinding
  in the same guest leaves four across two distinct page allocations.
  Both drivers free pages before disabling bus mastering. With a TX
  completion withheld, the probe intercepts the attempted FreeBuffer
  while the descriptor still belongs to the endpoint. Realtek 2.081
  closes the PCI child open earlier, but the DMA issue remains.
* Rejecting the second common mapping leaves RX/TX bases at zero and
  `0x1000`. Rejecting the TX mapping leaves a zero payload address.
  Transmit reports success and polls the device in both cases. The
  synthetic endpoint consumes neither request.
* SNP installation failure leaves a BeforeExitBootServices notification
  referencing freed memory. Disconnect without Shutdown leaves a stale
  WaitForPacket event. The probe records both without invoking them.
  Separate handoff tests call the registered SNP and UNDI notifications
  in DXE order. An outstanding TX retains its mapping and ownership.

Reset polling and recovery after the false-success Start are exercised
in the same guest as the initiating operation. Event delivery, protocol
services and completion timing are synthetic. No DXE core termination,
physical DMA quiescence, link, DHCP or file transfer is qualified.

The comparison input is the ARM64 PE from [Realtek's PCIe package
2.081](https://www.realtek.com/Download/List?cate_id=584) dated 27 October
2026, ZIP SHA-256
`4c4ce542c4aefe4b653e5c7490739e1e942703fe49bd8e0ca2ab80662cc14464`.
Its Microsoft Option ROM signature and 17 September timestamp verified
against the Microsoft roots and CRLs. The archive included no licence.
Keep it private. There is no firmware selection or redistribution path.

The controller driver must stop new work, establish quiescence or
isolation, then unmap its own buffers before freeing them. Neither the
selected DMA driver's SetAttribute nor the root bridge Flush provides
that guarantee. SNP loses its initial mapping table on Start, and a
protocol observer cannot recover proof of quiescence from the surviving
cookies. The [isolated native SNP](../rtl8126/README.md) uses
the OpenBSD rge reference for revision-specific operations and retains
DMA memory after a stop timeout. The reviewed iPXE Realtek PCI table
at `5368570502b5` lacks `10ec:8126`.
