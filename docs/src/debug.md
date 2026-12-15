# Troubleshoot boot and collect logs

Start with the AP console on **UART2**, before power-on. Use the UART pins
and voltage specified for your board and a compatible USB-to-TTL adapter.
The AP console uses 115200 baud. Confirm the pinout before connecting it:
ordinary RS-232 ports and incompatible signal levels can damage the board.
Connect ground and the matching receive/transmit pins. The adapter does not
need to power the board.
[Radxa Orion O6](https://docs.radxa.com/en/orion/o6) ·
[Radxa Orion O6N](https://docs.radxa.com/en/orion/o6n)

Keep the complete capture and record the board, previous and current
firmware, build options, image digest and the last visible message. If the
system reaches the firmware boot manager, note whether Setup, the Shell and
a known-good OS entry work. If Linux alone stalls, collect its kernel command
line and see [Linux and ACPI](acpi-upgrade-coverage.md). If the board does
not reach the Shell, use [backup and recovery](update.md).

## Build a limited logging image

Begin with the RELEASE build and one logging category. On O6, this
configuration for Radxa 1.2.4 has fitted the 2 MiB loader limit in a
packaged build. It targets boot-manager messages (`DEBUG_BM`,
`0x00000400`) on UART2. Recheck fit for every changed build.

```sh
make build RELEASE=edk2-202611/radxa-1.2.4/unofficial FIRMWARE_BOARD=O6 \
  FIRMWARE_TARGET=RELEASE ENABLE_FIRMWARE_FIXES=true \
  DEBUG_VERBOSE=true DEBUG_PRINT_ERROR_LEVEL=0x00000400
```

An early loader rejection can look like a reset loop with no UEFI menu.
More logging may increase the image enough to cause a new failure.
For a stall after the boot-manager banner, save the last entry message
without a matching completion and the complete previous successful
capture if available. The earlier intermittent BDS hang has no
established cause.

`make help-debug RELEASE=edk2-202611/radxa-1.2.4/unofficial` lists
category masks for the selected tree. Use `V=1` for verbose build tool
output and `DEBUG=1` for additional host diagnostics.
`DEBUG_ON_UART3=true` on a custom build routes firmware debug messages
to UART3 and repurposes header GPIO105 and GPIO106. The AP console
remains on UART2.

## Why a debug build can fail

- **Loader limit.** The affected Radxa 1.2.x and optional CIX loader
  packages have a conservative 2 MiB (`0x200000`) ceiling on the loaded
  UEFI firmware device (BL33 FD). Applying the CIX package to a later
  source release can bring the same ceiling. `DEBUG_ALLOW_LARGE_IMAGE=1`
  cannot raise it.
- **Signed package.** The BL33 FIP includes its certificates and
  headers. The build checks the complete signed package against the
  selected slot, even when the loaded FD itself fits.
- **Flash geometry.** The full image still fits the 8 MiB chip and keeps
  the earlier regions in place. Large-image opt-in extends the BL33 slot
  only for the audited loader identity and layout. An extended slot
  requires the full SPI image.
- **Runtime memory.** The loaded FD must also fit the reserved memory
  below the framebuffer. The custom path checks a 4 MiB RAM bound
  independently of the signed package and any tighter loader limit.

If the signed package exceeds its original slot, the reviewed Radxa
1.3.0–1.3.3 vendor layouts allow an offline full-image test. Use a
new, empty temporary directory on the build host. If the build needs extra
space, `make install` copies inert evidence under `offline-only/`, even
with `FORCE=1`. The raw mirror and stage use `bl33-offline.spi` instead
of the updater filename. Installation archives reject enlargement.
Keep both diagnostic builds off the board.

```sh
make install RELEASE=edk2-202611/radxa-1.3.3/unofficial FIRMWARE_BOARD=O6 \
  ENABLE_FIRMWARE_FIXES=true FIRMWARE_TARGET=DEBUG \
  DEBUG_ALLOW_LARGE_IMAGE=1 INSTALL_ROOT="$(mktemp -d)"
```

With fixes enabled and the vendor trusted firmware, 1.3.3 / 202611
DEBUG on O6 required a `0x234000` FD and a signed FIP of `0x2352d3` bytes in the measured build. It used the extended full-only layout. O6N fitted its
original slot with a `0x220000` FD and a FIP of `0x2212d3` bytes,
so it retained OTA despite identical enlargement consent. Signing can
change the final byte count. Neither result establishes hardware acceptance.

The 1.2.4 O6 DEBUG build needed at least `0x23b000` bytes, above its
loader ceiling. Use the limited RELEASE recipe for that loader.
See [BL33 image layout and logging](debug-layout.md) for the separate
limits and unresolved secure NOR ownership.
