# Native Orion RTL8126 SNP

The AArch64 driver is supported as an explicit option in maintained
Unofficial custom builds. Automatic selection retains vendor UNDI.
This directory and the original qualification comments in the pinned
sources record the driver's development history. The [build options](../../../docs/src/build-variables.md#native-rtl8126-networking)
describe current support. NetworkPkg/MnpDxe opens
Simple Network Protocol directly on the MAC child. The driver supports
BAR2 MMIO on 10ec:8126 with TX_CONFIG masked by 0x7cf00000 equal to
0x64900000 or 0x64a00000.

## O6 hardware evidence

The 32 GiB O6 ran Radxa 1.2.4 with EDK2 202611, RELEASE, firmware fixes
and the ordinary network stack. Both controllers reported XID `0x64900000`.
On the wired port a directed ARP request completed and SNP delivered a
matching unicast reply. Shutdown, Stop, a second initialization and native
disconnect/rebind succeeded. Linux bound both devices with r8169.

* The first untraced exchange timed out after a one-second carrier
  settling interval. The instrumented run succeeded after the probe
  observed 12 seconds of continuous carrier. These observations establish
  neither a minimum wait nor the cause of the timeout. `GetStatus` and
  `Transmit` sample carrier. TX recycling alone says nothing about peer
  receipt. Keep bounded retries in the calling protocol. The linked test
  exercises carrier loss between the two calls, recovery, an unanswered
  request and a successful retry without reinitialization or a fixed wait.
* The matched RELEASE pair differed only in OrionSnp among 139 inner
  firmware files. The trace added a PCI location query at bind, two
  private state bytes and bounded UART reporting of the existing exit
  decisions. The ordinary driver matched the untraced control byte for
  byte. On both ports the trace reported a successful stop, bus mastering
  disabled and mappings and buffers released before exit. The final
  callbacks found both ports clean. This is driver evidence, without
  independent observation of bus traffic.
* In the separate matched untraced comparison, warm `DxeMainEnd` to
  `BmAfterConsole` took 0.834 and 0.832 s with SNP versus 3.747 and
  3.742 s with UNDI. First cold observations were 41.516 and 44.307 s
  respectively. The shared first-boot delay remains unexplained. These
  intervals include other boot work and exclude the probe's settling time.

Physical DHCP, PXE/TFTP, traffic on the uncabled port, the second XID,
O6N and earlier EDK2 handoffs remain open. The driver excludes RTL8125.
Keep vendor UNDI as the default pending broader compatibility and boot
coverage.

## Offline build and execution

Use native Linux storage and a private directory. Start with the
repository at its root, an empty EDK2 workspace at an absolute path
`$WS`, OpenBSD files at `$RGE` and the existing signed 202611 O6 image
at `$SPI` (either Radxa family at `6af003a463bc` for the pinned PCI tests).
Use the exact [OpenBSD source](https://github.com/openbsd/src/tree/30a331d919e8138331d9365ba305c60c7953ade1/sys/dev)
files `pci/if_rge.c`, `pci/if_rgereg.h` and `microcode/rge/rgemcode.h`
in one directory. The tools verify all three inputs. Keep
[rge-license](rge-license) with the resulting driver. Its Realtek
notices cover the MAC and PHY firmware data. No UNDI bytes are used.

The tested arm64 environment used Debian trixie, GCC 14.2, standard
EDK2 host tools, Python 3.13 and Unicorn 2.1.4. For 202208 substitute
`1366d99e19140ebf26a5b6cbb4e242b5a12c7117` and `GCC5`. The older
BaseTools also require a Python 3 `python` command.

```sh
set -eo pipefail
lab="$PWD/scripts/experimental/rtl8126"
ref=b6c79ae984c4f754443ae8283fb2ed662399e369
tool=GCC
git archive "$ref:src/edk2" BaseTools edksetup.sh MdePkg ArmPkg MdeModulePkg/Core | tar -xf - -C "$WS"
mkdir "$WS/Conf" "$WS/OrionSnp"
cp "$lab"/{OrionSnp.c,OrionSnp.inf,OrionSnp.dsc,RgeHw.c,RgeHw.h,RgePhy.h,rge-license} "$WS/OrionSnp/"
python3 "$lab/microcode.py" "$RGE/rgemcode.h" >"$WS/OrionSnp/RgeFirmware.h"
python3 "$lab/test_rge.py" "$WS/MdePkg/Include" "$RGE"
(cd "$WS" && make -C BaseTools && source edksetup.sh &&
 build -a AARCH64 -b RELEASE -t "$tool" -p OrionSnp/OrionSnp.dsc)
pe="$WS/Build/OrionSnp/RELEASE_$tool/AARCH64/OrionSnp.efi"
python3 "$lab/exercise.py" "$pe" "$SPI"
python3 "$lab/managed.py" "$pe" "$SPI"
python3 "$lab/pci_dma.py" "$pe" "$SPI"
python3 "$lab/pxe.py" "$pe" "$SPI"
python3 "$lab/handoff.py" "$pe" "$SPI" "$WS"
```

The differential test executes the reference and adapted upload and
tuning code. The executable test pairs each newly linked driver with
the same pinned 202611 NonCoherentIoMmuDxe. Boot services, PCI
configuration, FIFO/PHY completion and packet peers are synthetic.

The managed test also loads the packaged 202611 MnpDxe. It binds to the
SNP child and creates an untagged network instance. It checks fragmented
TX, software completion before DMA completion, polled RX, recycling,
a failed DMA map, rebind and detach with an outstanding TX and a stalled
controller. Timers and DPC dispatch are simulated. No UNDI is loaded.

The PCI test runs the packaged PciBusDxe and PciHostBridgeDxe DMA
methods against synthetic device instances. The PXE test uses those
methods together with DpcDxe, MNP, ARP, IPv4, UDP, DHCP, MTFTP and
PXE Base Code. It rejects an unrelated DHCP ACK and checks both TFTP
blocks and acknowledgements without executing the downloaded bytes.
The loaded DPC free list and one IPv4 multicast record remain in
boot-services pool outside the SNP allocation.

## Integrated firmware build

Add `RTL8126_DRIVER=snp` to one custom firmware build. Both boards use the
same driver with either fixes setting. The maintained source includes
the two MAC/PHY pairs generated by `microcode.py` from the pinned OpenBSD
file above. Keep the exported `rge-license` with the image. No overlay
preparation or private Realtek download is required. The earlier overlay
helper applies only to its historical preimages.

`FIRMWARE_NETWORK=no-boot` keeps the stack without PXE and HTTP boot.
`FIRMWARE_NETWORK=off` excludes both drivers. Legacy `RTL8126_UNDI=off` alone
keeps its original meaning. Selecting native SNP removes RTL8125 support.
Fixes-enabled SnpDxe event cleanup is separate from proprietary UNDI DMA
ownership and does not resolve its mapping or failed-start behaviour.

## Ownership and limits

Only the common buffer returned by PCI I/O is exposed to DMA. The
selected DMA implementation supplies uncached or write-combining pages.
The driver uses the returned bus addresses, memory barriers, V2 rings
and one copied outstanding TX frame. Unicast, broadcast and MNP's
all-multicast fallback are supported. No offloads or legacy ports are
required. PCI power, ASPM, interrupt routing and CSI tuning from rge
are outside this implementation.

Before releasing or reusing rings, require both drain indications,
reset completion and a readback of bus mastering disabled. Retain
the mapping on timeout and quarantine ambiguous release failures.
Local boot without initialization allocates no DMA. Successful Shutdown
or disconnect returns the mapping and all pages before the final map.
The stock Sky1 path with DIAGS_KERNEL_ENABLE disabled selects
MdeModulePkg DXE. It signals the [before-exit group](https://uefi.org/specs/UEFI/2.11/07_Services_Boot_Services.html)
before checking the map key on every attempt from 202302 through
202411 and once on the first attempt from 202502 through 202611. The driver closes the port to new
work and attempts synchronous release. A changed key requires a fresh
map and retry, as in the [Linux EFI stub](https://github.com/torvalds/linux/blob/v6.18/drivers/firmware/efi/libstub/efi-stub-helper.c#L416-L448).
The handoff test compiles the selected DXE event registration,
signal, dispatch, TPL restore, exit and map-key functions. Locks,
devices and service tables are simulated with an empty descriptor list.

202208 and 202211 have only the final notification. The driver cannot free memory there.
An interface still active then, or an earlier failed release, can
retain 576 KiB of runtime pages. The final callback attempts any
remaining stop without relying on timer events or callback order.
If drain, reset or bus-master disable cannot be established, the driver
halts before OS takeover. Recovery may require independent power
control. Runtime reservation cannot isolate a remapped bus address.
The hardware observations above cover normal exit. Stale map-key retries,
delayed cleanup and the failure paths have only been exercised offline.

Use a constant workspace path for comparisons. GenFw embeds the absolute
DEBUG/OrionSnp.dll path in the PE. In the tested container the root
workspace was `/lab` for 202611 and `/lab/old` for 202208.

### Private O6 exit observation

For a matched diagnostic only, append the following to the rendered
OrionSnp.inf in an isolated copy. Keep the ordinary image for comparison.

```ini
[BuildOptions]
  GCC:*_*_AARCH64_CC_FLAGS = -DORION_SNP_EXIT_TRACE=1
```

Run `exit_trace.py OrionSnp.efi cix_flash_all.bin path/to/edk2` on the
202611 pair's traced build. Capture raw UART2 through loader exit. The
observer assumes a responsive, configured PL011 at 0x040d0000 with no
competing writer. Each record shares a budget of 16384 FR reads. No wait
for drain. Discard partial or interleaved records. Silence is inconclusive.

`@B0107720.@E0120020.` shows early cleanup then final handoff on bus 01.
After @ comes B (BeforeExit), E (final return path), or ! (final stop
failure before halt), two hex digits for the bus (FF unavailable), two
for initial flags, one stop nibble, two for final flags, and a dot.
Flags in hex are 01 armed, 02 mapping held, 04 buffer held, 08 quarantine,
10 fault, 20 exiting. Stop is 0 if skipped, otherwise 4 plus 1 for
successful device stop and 2 for confirmed bus-master clearance.
The fields describe driver ownership and returned statuses. They cannot
prove bus silence, Linux takeover or receipt of a packet by a peer.
