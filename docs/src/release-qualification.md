# Verify a built image

Before preparing update media, confirm that the firmware is for your board
and that the build finished without an image or signature validation error.
Retain the selected source target, the `build` commit, `BuildOptions` and
any `firmware-rebuild.*` files, layout and validation reports. Include the
full image's SHA-256 when sharing test results. The digest identifies the
exact image and lets you detect an unexpected change during copying.

From the directory containing the image, use either of these commands:

```sh
sha256sum cix_flash_all.bin
```

```sh
shasum -a 256 cix_flash_all.bin
```

The complete Orion SPI image is 8 MiB. Check the digest again on the update
media. Size and a matching digest alone cannot establish the board, build
options or hardware compatibility. Check those against the same build's
records. An ordinary rebuild with the same options may differ where the
toolchain, certificates or timestamps differ.

## What the checks establish

| Check | Evidence |
| --- | --- |
| Source and build validation | The requested source and board were built under the recorded configuration. Layout and BL1 checks cover the selected inputs and outputs. The [custom signature checks](firmware-chain-validation.md) verify the image offline against the selected trust-chain reference and layout. |
| [Exact vendor replay](vendor-replay.md) | The replay matches the published board and release within the reported byte-comparison and strict hash checks. |
| CI | The named job exercised the sources, options and checks in its recorded run. Build and packaging coverage varies by target and feature. |
| Sky1 emulator | The image passed an early boot path that the emulator models. |
| Physical board tests | A hardware result applies to the tested board, image, peripherals and scenario. First boot, a successful update, variable persistence, Secure Boot enforcement, and devices working under load are separate observations. |

## Optional Sky1 emulator check

For an O6 full SPI image with vendor trusted firmware, the standard profile
runs the vendor BL2 path to BL31 entry with the pinned Sky1 emulator. The
extended profile applies a verified correction to the emulator's SPSel
register encoding, then follows the vendor EL3 path to the handoff to EL1
at the BL32 address. The report records the pinned and executing emulator
trees. Both checks require the expected stop and a clean return audit.

The recorded O6 Radxa 1.2.4 and 1.3.3 controls built with EDK2 202611
reached the extended handoff with the corrected emulator. This result
applies to those exact images. Neither profile executes the linked OP-TEE,
StandaloneMM or Linux runtime, confirms the board's eFuses or rollback
state, or verifies real flash writes.

Install Rust and Cargo to build the pinned emulator. From the `build`
branch root you can run the standard check as part of a new build:

```sh
make build RELEASE=edk2-202611/radxa-1.3.3/unofficial FIRMWARE_BOARD=O6 \
  FIRMWARE_TARGET=RELEASE ENABLE_FIRMWARE_FIXES=true EMULATOR_AFTER_BUILD=standard
```

For an existing image, use its absolute path and SHA-256 from the verified
build record:

```sh
make qualify-firmware-emulator EMULATOR_IMAGE=/path/to/cix_flash_all.bin \
  EMULATOR_IMAGE_SHA256="$verified_sha256" EMULATOR_PROFILE=standard
```

Use `EMULATOR_AFTER_BUILD=extended` for a new build or
`EMULATOR_PROFILE=extended` for an existing image to select the second check.

See [maintenance and CI](maintenance-and-ci.md) for the build matrix and
[engineering reference](engineering.md) for hardware qualification procedures.
