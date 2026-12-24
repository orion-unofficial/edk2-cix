# Orion O6 and O6N UEFI firmware

This project builds UEFI firmware for the Radxa Orion O6 and O6N. You can
reproduce a published Radxa image or build an Unofficial image with a newer
EDK2 base and optional firmware changes. Select the board printed on your
hardware. The two boards need separate images. The firmware combines
Radxa and CIX platform code with TianoCore EDK2 and other upstream components.

- [Choose firmware](docs/src/features.md) explains the available releases,
  what the custom build changes, and where testing is still needed.
- [Get the source and build](docs/src/build.md) takes you from a clean clone
  to a local build. The [vendor replay guide](docs/src/vendor-replay.md)
  covers byte-for-byte reproduction.
- [Verify an image](docs/src/release-qualification.md) explains what to check
  before [preparing update media](docs/src/install.md). Read
  [backup and recovery](docs/src/update.md) before changing the firmware.
- [Open the published handbook](https://orion-unofficial.github.io/edk2-cix/)
  for build options, UEFI Setup, Linux compatibility and troubleshooting.

## What does a bare `make` build?

From the root of the `build` checkout, a bare `make` reproduces the
selected Radxa release for O6. Use [the custom build instructions](docs/src/build.md)
to build Unofficial firmware.

## Testing status

The [ordinary tester baseline](https://github.com/orion-unofficial/edk2-cix/commit/2a64b558dadd964f72f8c98cd1cbbb5a3e8ba9dc)
covers both boards, Radxa 1.2.4 and 1.3.3, and EDK2 202208 and 202611.
Its eight packages passed hosted checks. They retain vendor early firmware,
trusted firmware, StandaloneMM and Realtek UNDI. Inline ECC defaults to
disabled. Check the [qualification guidance](docs/src/release-qualification.md)
for the distinction between a verified build and a physical board test.
Use independent recovery for tester images.

Custom builds also support [native RTL8126 networking](docs/src/build-variables.md#native-rtl8126-networking)
with `RTL8126_DRIVER=snp`. Vendor UNDI remains the default with networking
enabled and retains RTL8125 support.

## Repository maintenance

Contributors can start with [`MAINTENANCE.md`](MAINTENANCE.md).
Firmware developers and qualification engineers can use the
[engineering reference](docs/src/engineering.md).

## Acknowledgements

Thanks to Radxa and CIX for the board and Sky1 platform sources, to the
TianoCore and ACPICA contributors for EDK2 and the [ACPI tools](docs/src/custom-acpi-overlays.md),
and to the Orion community for hardware testing and recovery feedback.

HeyMeco’s edk2-cix-sky1 project provides the [Sky1 emulator](config/firmware-emulator.json)
and the basis for the [experimental SE work](scripts/experimental/sky1_se/README.md).
See the [upstream notice](LICENSES/HeyMeco-edk2-cix-sky1.txt).
The [native RTL8126 driver](scripts/experimental/rtl8126/README.md)
draws on Kevin Lo’s OpenBSD rge driver. Its [component notices](scripts/experimental/rtl8126/rge-license)
also cover the Realtek firmware data.

## Licensing

Project-authored material on the build branch is distributed under the
[GNU General Public License, version 3](LICENSE). Retained source components
carry their own upstream or vendor licences and copyright notices. Those
terms continue to govern each component.
