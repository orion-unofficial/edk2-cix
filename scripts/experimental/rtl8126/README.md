# Experimental Orion RTL8126 SNP

This standalone AArch64 UEFI driver is outside the platform DSC, FDF and
release matrix. Keep it separate from UNDI. NetworkPkg/MnpDxe opens
Simple Network Protocol directly on the MAC child. The driver supports
BAR2 MMIO on 10ec:8126 with TX_CONFIG masked by 0x7cf00000 equal to
0x64900000 or 0x64a00000. The board inventory establishes the device
IDs, not which XID each physical endpoint returns.

## Offline build and execution

Use native Linux storage and a private directory. Start with the
repository at its root, an empty EDK2 workspace at an absolute path
`$WS`, OpenBSD files at `$RGE` and the existing signed 202611 O6 image
at `$SPI`. Use the exact [OpenBSD source](https://github.com/openbsd/src/tree/30a331d919e8138331d9365ba305c60c7953ade1/sys/dev)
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
git archive "$ref:src/edk2" BaseTools edksetup.sh MdePkg ArmPkg | tar -xf - -C "$WS"
mkdir "$WS/Conf" "$WS/OrionSnp"
cp "$lab"/{OrionSnp.c,OrionSnp.inf,OrionSnp.dsc,RgeHw.c,RgeHw.h,RgePhy.h,rge-license} "$WS/OrionSnp/"
python3 "$lab/microcode.py" "$RGE/rgemcode.h" >"$WS/OrionSnp/RgeFirmware.h"
python3 "$lab/test_rge.py" "$WS/MdePkg/Include" "$RGE"
(cd "$WS" && make -C BaseTools && source edksetup.sh &&
 build -a AARCH64 -b RELEASE -t "$tool" -p OrionSnp/OrionSnp.dsc)
pe="$WS/Build/OrionSnp/RELEASE_$tool/AARCH64/OrionSnp.efi"
python3 "$lab/exercise.py" "$pe" "$SPI"
python3 "$lab/managed.py" "$pe" "$SPI"
```

The differential test executes the reference and adapted upload and
tuning code. The executable test pairs each newly linked driver with
the same pinned 202611 NonCoherentIoMmuDxe. Boot services, PCI
operations, FIFO/PHY completion and packet peers are synthetic.

The managed test also loads the packaged 202611 MnpDxe. It binds to the
SNP child and creates an untagged network instance. It checks fragmented
TX, software completion before DMA completion, polled RX, recycling,
a failed DMA map, rebind and detach with an outstanding TX and a stalled
controller. Timers and DPC dispatch are simulated. No UNDI is loaded.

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
Shutdown before the final memory map returns the pages. If still active
at ExitBootServices the driver attempts a bounded stop and keeps the
576 KiB runtime allocation per interface reserved, even on success.
The notification cannot veto handoff. OS takeover after a failed stop
and runtime memory handling require independent review before admission.

Real PHY training, physical DMA visibility and quiescence, full DXE dispatch,
DHCP and PXE remain unqualified. Do not infer them from register echoes.

Use a constant workspace path for comparisons. GenFw embeds the absolute
DEBUG/OrionSnp.dll path in the PE. In the tested container the root
workspace was `/lab` for 202611 and `/lab/old` for 202208.
