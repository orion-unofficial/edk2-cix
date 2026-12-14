# Reproduce Radxa firmware

Exact replay rebuilds the selected board's published Radxa payload and checks
it against recorded strict hashes and, when available, the supplied original
bytes. It uses the matching vendor EDK2 **202208** tree, recorded build dates
and certificate inputs, and the pinned Debian **Bookworm** replay container.
Replay retains vendor firmware components and does not apply the Unofficial
fixes. See [get the source](build.md#get-the-source) for prerequisites.

From the `build` branch root, select the board and release. This example
uses Radxa 1.3.3, the default at this revision.

```sh
make deterministic-replay FIRMWARE_BOARD=O6 REPLAY_VERSION=1.3.3
```

A bare `make` selects the default upstream replay for O6. Set
`FIRMWARE_BOARD=O6N` to reproduce the O6N payload. By default the target
downloads the matching main package from
[Radxa's firmware releases](https://github.com/radxa-pkg/edk2-cix/releases).
The default `make` profile also mirrors useful raw outputs under
`dist/build/upstream/`. Use the replay output and report to confirm the
selected board, release and comparison result.

## Use a package you already have

```sh
make deterministic-replay FIRMWARE_BOARD=O6 REPLAY_VERSION=1.2.4 \
  REPLAY_INPUT=/path/to/edk2-cix_1.2.4_all.deb
```

Use the main package, which contains the images. The small board
metapackages are insufficient. The input can also be an extracted release
directory or the corresponding `cix_flash_all.bin`. With a raw image,
provide `REPLAY_BUILD_OPTIONS` for the matching `BuildOptions`, if available,
or the recorded ISO-8601 date as `REPLAY_BUILD_DATE`. The latter is a build
input, so a guess can invalidate the comparison.

`REPLAY_DOWNLOAD=0` avoids downloading the vendor comparison package. With
no explicit input, the pinned path can use cached or retained reference
data and still checks the recorded hashes. Supply the original payload for
a direct byte comparison. Container and toolchain dependencies can still
need network access on a fresh host.

The replay coverage is listed by `make help-source-targets`. Radxa 1.2.0-1
is retained for replay only. Selecting `ARTEFACT_MODE=upstream` for an explicit `make build` uses the
vendor-style build and packaging recipe in the selected tree. Reproducing
the original bytes needs the recorded inputs used by the replay workflow. The separate
`rolling-bookworm-replay` target is a toolchain comparison for maintainers.
