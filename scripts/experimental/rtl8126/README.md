# Experimental Orion RTL8126 SNP

The AArch64 driver is outside the release matrix. The optional private
overlay selects either SNP or UNDI. NetworkPkg/MnpDxe opens
Simple Network Protocol directly on the MAC child. The driver supports
BAR2 MMIO on 10ec:8126 with TX_CONFIG masked by 0x7cf00000 equal to
0x64900000 or 0x64a00000. The board inventory establishes the device
IDs, not which XID each physical endpoint returns.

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

## Private firmware build

Use a fresh, disposable Linux checkout of the exact rendered custom
target in `$FW`. Keep `$OUT` outside that tree. Use a maintained O6 or O6N
campaign target. The helper checks the effective DSC/FDF pair and
the DXE exit implementation before applying the shared selection patch.
The copy replaces the board DSC symlink in this disposable overlay
without writing through it into the imported platform.

```sh
board=O6
python3 "$lab/overlay.py" "$FW" "$board" "$RGE/rgemcode.h" "$OUT"
cp -a --remove-destination "$OUT/." "$FW/custom/overlay/"
make -C "$FW" firmware-stage ARTEFACT_MODE=custom FIRMWARE_TARGET=RELEASE \
  FIRMWARE_BOARD="$board" ENABLE_FIRMWARE_FIXES=true \
  FIRMWARE_NETWORK=auto RTL8126_UNDI=off
```

Only the private overlay adds SNP when the stack is enabled and UNDI
is off. Network `no-boot` keeps the stack without PXE. Network `off`
excludes both drivers and the stack. Use a fresh ordinary render for
all release or replay work. The ordinary build metadata does not
identify the extra overlay. Record its source commit, SPI and embedded
PE hashes separately and retain the licence with the image.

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
Real PHY training, DMA quiescence, Linux SMMU takeover, loader retry,
full DXE dispatch and physical network boot remain unqualified.

Use a constant workspace path for comparisons. GenFw embeds the absolute
DEBUG/OrionSnp.dll path in the PE. In the tested container the root
workspace was `/lab` for 202611 and `/lab/old` for 202208.
