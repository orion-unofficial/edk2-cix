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

## Work on the project

Contributors can start with [repository maintenance](MAINTENANCE.md).
Firmware developers and qualification engineers can use the
[engineering reference](docs/src/engineering.md).

## Licensing

Project-authored material on the build branch is distributed under the
[GNU General Public License, version 3](LICENSE). Retained source components
carry their own upstream or vendor licences and copyright notices. Those
terms continue to govern each component.
