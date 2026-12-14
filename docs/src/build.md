# Get the source and build

Run the commands on this page from the root of the `build` branch checkout.
The build tools assemble a separate firmware source tree for the selected
release and run the compiler in a Docker build container. You do not need a
host AArch64 cross-compiler for this workflow.

## Get the source

You need Git, Make, Python 3.10 or newer, OpenSSL, standard Unix command-line tools
(including curl), and a running Docker engine. Start with enough free space for Git, the
rendered source tree, the toolchain image and build output. The first build
also needs network access to fetch container and toolchain dependencies.
On a Linux host, run Docker through an account that can already use it.
On Docker Desktop, the checkout and its cache must be visible to Docker.

```sh
git clone --branch build --no-single-branch https://github.com/orion-unofficial/edk2-cix.git
cd edk2-cix
git fetch --no-tags origin 'refs/heads/source/*:refs/remotes/origin/source/*' 'refs/tags/source/*:refs/tags/source/*'
make help
make help-source-targets
```

The manifests on `build` identify the source branches, tags and exact
versions the builder expects. A normal full clone gets the source branches
as remote-tracking refs and the renderer can use them in place. The explicit
fetch also requests the source tags and completes a clone whose existing
fetch rules omit the source refs. A ZIP download does not contain that Git
data. Submodule initialization is not needed for this workflow. The first
source-target listing can take a few minutes while the build tools inspect
the refs.

If a ref is unavailable, check the remote URL and run the source fetch again.
If the builder reports an identity mismatch, use a `build` revision and source
refs published together. An old checkout combined with newer moving refs
may fail these checks. For a tester-supplied build revision, retain the
source refs and commit IDs used for that test.

## Build one custom RELEASE image

This example pins the source target and board. Change `O6` to `O6N` for that
model. This example enables the firmware fixes, retains vendor trusted
firmware and leaves the experimental controls off. For a comparison with
those fixes disabled, omit `ENABLE_FIRMWARE_FIXES`.

```sh
make build RELEASE=edk2-202611/radxa-1.3.3/unofficial FIRMWARE_BOARD=O6 \
  FIRMWARE_TARGET=RELEASE ENABLE_FIRMWARE_FIXES=true
```

The current custom build container defaults to Debian Trixie. `PROFILE=latest`
on targetless `make` follows the maintained source default with vendor
early boot and optional firmware fixes off. A bare `make` follows the
[vendor replay](vendor-replay.md) profile instead. Use `make help-vars` and
the [build-variable reference](build-variables.md) when changing the build.

## Find and keep the outputs

A normal build mirrors raw outputs beneath:

```text
dist/build/<source-target>/<mode-and-option-suffixes>/<board>/<target>_GCC*/
```

For the example above, look under
`dist/build/edk2-202611/radxa-1.3.3/unofficial/custom+fixes/O6/`. Keep
`cix_flash_all.bin`, `BuildOptions`, any rebuild recipe, and the validation
reports from that directory together. Rebuilding into the same output path
can replace it, and a failed build can leave the previous output in place.
Preserve a copy and a SHA-256 before experimenting, and only use a new
artifact after its own build reports success.

The rendered tree contains the original outputs under
`src/Build/<board>/<target>_GCC*/`. If you need to work directly in the
rendered tree, follow
[firmware source development](https://github.com/orion-unofficial/edk2-cix/blob/build/MAINTENANCE.md#how-do-i-develop-a-firmware-source-change).

A raw build output is useful for verification or independent SPI recovery.
To build and stage a complete update directory in one step, with the Shell
script and matching utilities, follow [prepare media and update](install.md).
