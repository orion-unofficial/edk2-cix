# Sky1 outbound I/O experiment

Run `PYTHONPATH=scripts python3 -m unittest discover -s scripts/tests -p test_sky1_pcie_experimental.py`.
The host test supplies retained Radxa 1.2.4 and 1.3.3 DXE records, EDK2
202208 and 202611 headers and a fake CPU memory backend. No firmware target
links this code. There is no controller register accessor.

## Geometry

`PcieInitDxe.efi` contains four 48-byte records per port from offset
`0xaf41`. Slots 0 and 1 describe configuration cycles, 2 and 3 describe
low and high memory. The model checks their first seven words against
`PlatformPcieLib.h` and the retained firmware encodings. It keeps both
configuration slots unchanged. In particular, slot 2 describes 512 MiB on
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
The implemented slot count and priority on overlapping matches are unknown.
The planner therefore accepts an explicit mask of additional free slots,
replaces one memory match and tiles the remaining memory exactly with
aligned powers of two. It rejects insufficient capacity.

| Hypothetical layout | Total slots including both configuration slots | Remaining memory |
| --- | ---: | --- |
| x8 low prefix of 1 MiB | 13 | 511 MiB low, 16 GiB high |
| Any high prefix of 1 MiB | 18 | Full low, 16 GiB less 1 MiB high |
| Any high prefix of 1 GiB | 8 | Full low, 15 GiB high |

The 1 MiB step preserves bridge memory window granularity. A normal
message consumer can reserve the first MiB and use a 128 KiB match,
with I/O in the second MiB. Generic enumeration has no established need
for that consumer. Preserving full low memory allows an aligned 512 MiB
x8 BAR, at the cost of the largest aligned high BAR. High I/O still needs
proof of type routing and a device memory mapping for the carved CPU
range. The early Sky1 device map covers only addresses below 2 GiB.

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
Each transition requires exclusive firmware ownership, confirmed slot
availability and a safe rollback. The host snapshot models the expected
result. Reset, resume or a controller ownership change invalidates it.
After a partial transition, fallback requires verified restoration of
the original route. Keep Cadence-owned boots independent.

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
for each layout. The direct-endpoint check takes type 1 base and limit
readback, command bits and one I/O BAR. An all-zero bridge pair remains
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

Use `--firmware cix_flash_all.bin` alone to extract UNDI and SnpDxe
from the full image, or add `--snp SnpDxe.efi` to the driver command.
Both executables must match the pinned hashes from the O6 Radxa 1.2.4
EDK2 202611 compatibility build. The probe executes the SNP entry,
binding and protocol callbacks with the vendor UNDI and synthetic RTL8126
registers and identity DMA. It compares descriptor contents and Ethernet
frames before and after reset. No packets leave the emulator.

The pinned pair maps its common DMA buffer at binding and again on
initialisation. TX buffers return to the caller but both common mappings
remain after shutdown, stop and SNP unbind. The probe checks this known
limitation. Do not infer safe buffer reuse or repeated network boot.
Physical qualification still needs DMA teardown, link, DHCP, file transfer
and a successful network boot on each interface.
