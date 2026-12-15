# Prepare media and update

Building, staging and copying files can all be done on a separate computer.
The SPI flash is written only when you run the update on the board. Before
that step, read [backup and recovery](update.md) and keep a known-good way
to boot or restore the same board if the update fails.

## Build and stage a custom update

From the `build` branch root, use the same release, board, build target and
options throughout. The staging target builds and exports a matching set of
files. This Shell workflow uses the vendor sensor fusion hub. The
[experimental source SFH](build-variables.md#trusted-firmware-and-sfh)
produces a raw full SPI image through `make build`.

```sh
release=edk2-202611/radxa-1.3.3/unofficial
make buildbox-firmware-stage RELEASE="$release" FIRMWARE_BOARD=O6 \
  FIRMWARE_TARGET=RELEASE ENABLE_FIRMWARE_FIXES=true
```

Wait for the command to finish successfully, then use the directory
printed as **Current verified payload**. The **Manifest** line gives
the path to `payload-manifest.json`. Each stage command builds and validates
its own payload. Use this path even if you already ran `make build`, which exports raw
images under `dist/build/`.

For the example above, the printed directory is beneath:

```text
dist/staged/edk2-202611/radxa-1.3.3/unofficial/O6/RELEASE/<id>/edk2/radxa/orion-o6/1.3.3/custom/fixes/
```

This uses the default `BUILD_DIST_ROOT=./dist`. The identifier and any
option suffixes come from the build. Use the exact
path printed by the successful invocation. For O6N the board and product
components are `O6N` and `orion-o6n`. Keep the complete directory, including
the Shell script, the EFI utilities and the manifest.

**Stop if the manifest says `offline_only` or `full_image_only`.**
An enlarged image goes under `dist/offline/` as `bl33-offline.spi`.
Only the signed image, `BuildOptions`, layout and manifest are exported.
There is no Shell script, EFI executable or OTA payload. The manifest
records the SHA-256 digests of the original vendor updater inputs for
offline comparison. Never rename the image or supply an updater from
another build. See [offline layout testing](debug-layout.md).

### Verify the update kit

Check the staged files and, after copying, run the same check against the
directory on the USB drive. This compares the actual files with the hashes
recorded for this build. Use the build checks in
[verify a built image](release-qualification.md) to establish the image
identity and qualification scope.

```sh
python3 - /path/to/orion-update <<'PYTHON'
import hashlib
import json
import sys
from pathlib import Path

payload = Path(sys.argv[1])
manifest = json.loads((payload / "payload-manifest.json").read_text())
if manifest.get("offline_only") or manifest.get("full_image_only"):
    raise SystemExit("Offline qualification only. Do not flash.")
hashes = manifest["sha256"]
required = {"startup.nsh", "FlashUpdate.efi", "cix_flash_all.bin"}
if not required.issubset(hashes):
    raise SystemExit("The manifest is missing one or more update files.")
for name, expected in hashes.items():
    actual = hashlib.sha256((payload / name).read_bytes()).hexdigest()
    if actual != expected:
        raise SystemExit(f"SHA-256 mismatch: {name}")
print("Payload files match the manifest.")
PYTHON
```

### Copy with `make install`

If you use `make install`, pass the same build options and an existing
writable `INSTALL_ROOT`. This builds, validates and copies the current
invocation's payload. Beneath the destination root it preserves the path
starting at `edk2/radxa/`, including the board, version and variant. The
default root is `/boot/efi`. For a first test, choose a temporary directory
instead of a real boot partition.

```sh
install_root="$(mktemp -d)"
make install RELEASE=edk2-202611/radxa-1.3.3/unofficial FIRMWARE_BOARD=O6 \
  FIRMWARE_TARGET=RELEASE ENABLE_FIRMWARE_FIXES=true INSTALL_ROOT="$install_root"
```

`INSTALL_SOURCE`, if set, is an assertion of the exact relative path of the
payload this invocation produced. A mismatch stops the copy. `FORCE=1`
permits replacing existing files for that payload. If the installer reports
a stale or conflicting file, use an empty directory. The copy does not flash hardware.

## Extract a published Radxa package

For stock firmware, use the [Radxa downloads for your board](https://docs.radxa.com/en/orion/download).
Some releases supply a ZIP. For a Debian package, use the main
`edk2-cix_<version>_all.deb`, which contains the payload, rather than the
small board metapackage. On a host with `dpkg-deb`, extract it into a new
directory without installing the package:

```sh
dpkg-deb -x ./edk2-cix_1.3.3_all.deb ./radxa-firmware
```

For the 1.3.3 package, a host with `ar` and xz-capable `tar` can also extract
the data member directly:

```sh
mkdir -p ./radxa-firmware
ar p ./edk2-cix_1.3.3_all.deb data.tar.xz | tar -xJf - -C ./radxa-firmware
```

Find the directory for your board beneath `radxa-firmware/usr/share/edk2/radxa/`.
Keep the vendor script and tools with that image.

## Prepare USB media

Use a USB drive with a FAT32 filesystem so UEFI can read it. Copy the
contents of the verified staging directory into a new directory on that
drive, for example `orion-update`. Keeping `startup.nsh` below the root
lets you choose when to run it. Verify that the script, EFI utilities and
`cix_flash_all.bin` are in the same directory. Eject the drive cleanly.

Custom `startup.nsh` uses the **full SPI image** `cix_flash_all.bin`.
`cix_flash_ota.bin`, when present, contains the UEFI update payload and
cannot update earlier boot components or SFH. A changed address or length
is incompatible with the custom OTA path. Source SFH remains a raw
build option. Never add an OTA file from a different build
to make a package appear complete.

## Update from the UEFI Shell

Use stable power and keep the recovery equipment available. A power loss
or the wrong board image can leave the board unable to start.

1. Insert the USB drive. Press **Esc** at the firmware prompt, then select
   **Boot Manager → UEFI Shell**. If the Shell offers to auto-run a startup
   script, cancel it so you can confirm the correct drive first.
2. Use `map -r` to refresh filesystem mappings. Switch to the correct drive
   and run `ls` to verify the files. For example, if the drive is `fs2:`
   and you used the directory above:

   ```text
   fs2:
   cd \orion-update
   ls
   startup.nsh
   ```

3. Review the prompt before continuing. The custom script stops on a missing
   input or a reported updater error. If it reports a failure, retain the
   message and use the recovery guidance before attempting another write.
4. A successful return means the updater reported success. It does not
   independently verify a flash readback. After the script completes and the
   board has shut down, disconnect and restore power as instructed. Confirm
   the firmware version in Setup and check your normal boot path.

If firmware refuses to load the Shell or updater, verify the package and
its authentication requirements before changing any Secure Boot setting.
See [backup and recovery](update.md#secure-boot-and-saved-settings).

For the vendor procedure and recovery instructions, use the manual for your
board. [Radxa Orion O6](https://docs.radxa.com/en/orion/o6/low-level-dev/bios)
· [Radxa Orion O6N](https://docs.radxa.com/en/orion/o6n/low-level-dev/bios)
