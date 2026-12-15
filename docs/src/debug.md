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

If a diagnostic build exceeds a limit, use RELEASE or reduce the logging
categories. Radxa 1.3.3 with vendor trusted firmware has more room than
the capped 1.2.4 loader, but its flash layout still limits the signed FIP.

In the [O6 size check](https://github.com/orion-unofficial/edk2-cix/actions/runs/49434701054/job/152168880640)
with Radxa 1.3.3, EDK2 202611 and firmware fixes enabled, RELEASE fitted
with a `0x220000` FD. Full DEBUG needed at least `0x234000` bytes before
signing overhead. The entire slot is `0x229000` bytes. Even with
`DEBUG_ALLOW_LARGE_IMAGE=1`, the build stopped before installation.
The [1.3.1 slot extension](debug-layout.md) applies only to its audited
layout.

Verbose RELEASE keeps the other RELEASE code gates and is generally a
narrower change than full DEBUG. An unrestricted verbose build and a
full DEBUG build each need their own packaging and boot evidence. See
[BL33 image layout and logging](debug-layout.md) for the build checks.
