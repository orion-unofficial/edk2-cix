# BL33 image layout and logging

## Build-time selection

Custom builds accept every mask composed of the selected EDK2 release's defined
`DEBUG_*` bits. They do not infer final size from singleton measurements.
After compilation, an audit of the actual compiler dependency files warns about
selected categories without labelled source diagnostics. It retains every bit.
Dynamic/all-level logging and opaque vendor modules limit what that audit proves.

The builder starts with the smaller of the RELEASE FD capacity and the
selected loader limit, including for DEBUG builds. A recognised outer compressed-FV overflow triggers a rebuild
with a minimally larger, block-aligned FD. The generated FDF is private build
state; vendor and overlay source files are never rewritten. Changing the size
PCD can change compression, so retries remeasure rather than assume convergence.
Compiler failures are not size retries. The signed FIP is the final size check.

The signed Radxa BL1 package `92fe13e4aee7` and CIX 2026Q1 package
`04be52c3a0df` contain the same AP loader (`d0b23a2e67a5`). For both,
the loaded BL33 FD is limited to `0x200000` bytes. This includes CIX
selection on a later board release. A larger padded FDF is rebuilt at the
limit with the requested modules. Overflow stops the build. Neither
`DEBUG_ALLOW_LARGE_IMAGE` nor a larger flash slot changes the loader limit.
The same guard covers the signed payload, final image and OTA target.

An O6 tester booted the 1.2.4 fixes image at `0x200000`. The verbose
`0x20e000` image repeatedly failed in BL2 at image 5 with status -80.
Readback matched both the loader and the entire signed BL33. Only bytes
`0x3f8000–0x3f8001` changed, from `ff ff` to `02 9c`. The recorded readback
(SHA-256 `e52da225ba5d1a1c7e2b030b20e55076e273961030a5f8801f8087573eeb6e3d`)
later reached BL31 in the model with a 36-million-instruction budget.
The model did not reproduce the board failure. The meaning of those bytes
and the exact hardware failure mechanism remain unknown. The ceiling
remains conservative.

The [limited logging recipe](debug.md#build-a-limited-logging-image) fitted at
`0x200000` with the boot-manager mask. An error-only control needed
`0x20c000` and was rejected before packaging. Category count alone does
not predict size. [Build evidence](https://github.com/orion-unofficial/edk2-cix/actions/runs/49131091490/job/151134309376)

For the audited Radxa 1.3.1 loader and layout:

| Actual signed BL33 FIP size | Result |
| --- | --- |
| Up to `0x1f9000` | Original allocation at `0x406000`, ending `0x5ff000` |
| Above `0x1f9000`, up to `0x3fa000` | Requires `DEBUG_ALLOW_LARGE_IMAGE=1`; allocation ends at `0x800000` |
| Above `0x3fa000` | Build fails, including with opt-in |

The flash table retains the actual FIP payload length, as the vendor format
requires. The flash slot is padded with `0xff`; padding is not appended inside
the FIP or included as another authenticated executable. Full images remain
exactly 8 MiB. An opt-in small build still uses the original layout.

There is a separate RAM bound: the FD loads at `0x84400000`, below the GOP
framebuffer at `0x84800000`. Both the adaptive builder and chain validator limit
the loaded FD to at most 4 MiB, subject to the loader ceiling. FIP certificates count against flash space but are not
part of this loaded FD.

The extension is pinned to the exact audited BL1 and original layout. Other
loaders retain their existing allocation until reviewed. In particular, Radxa
1.2.4 already reserves through the chip's end, so using more of its original slot
does not require permission to change its layout. No earlier region moves.

An enlarged 1.3.1 layout emits `cix_flash_all.bin`, its layout report and ordinary
build evidence, but no OTA package. Use the existing full-image `startup.nsh`
update path after independent recovery planning and testing on hardware.
Build validation does not establish hardware boot acceptance.

## Logging behavior

| Change | Current effect |
| --- | --- |
| Logging-only RELEASE header | `DEBUG_VERBOSE=true` re-enables `DEBUG()` while retaining `MDEPKG_NDEBUG` and `NDEBUG` |
| Nonlogging debug helpers | Assertions, `DEBUG_CODE`, memory fills and code guarded by those RELEASE definitions remain disabled |
| Print property mask | Verbose RELEASE enables printing with `PcdDebugPropertyMask=0x02`; board defaults cannot silently disable it again |
| Fixed print-level mask | Verbose RELEASE compiles out categories excluded by `DEBUG_PRINT_ERROR_LEVEL` |
| Defaults | `DEBUG_VERBOSE=false`: `0x80000040`; true without an explicit mask: every defined category (`0x83fb55ff` on 202608) |
| Direct progress diagnostics | Existing BDS/setup breadcrumbs provide targeted progress without enabling all DEBUG code |
| Boot-manager categorisation | BM was added alongside existing INFO/LOAD/INIT membership; original categories and DEBUG_CODE gating remain |
| Compiled-output guard | Requested INIT/BM BDS markers must actually survive into `BdsDxe.efi` |
| Initial FD capacity | Custom 1.3.1 starts at `0x1f4000`, within the original slot; adaptive sizing increases it only when needed |

This policy keeps verbose logging separate from full `FIRMWARE_TARGET=DEBUG`
semantics. Printing still adds format strings, argument evaluation, calls and
runtime I/O cost; it cannot be cost-free. No string dictionary or replacement
compression format has been introduced. Existing firmware compression remains.

`DEBUG_ALLOW_LARGE_IMAGE` is included in the configuration stamp and the
experimental System Information rebuild recipe. Changes invalidate stale custom
outputs. `ARTEFACT_MODE=upstream` does not use these sizing/logging helpers and
does not permit enlarged layouts.
