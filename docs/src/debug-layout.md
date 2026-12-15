# BL33 image layout and logging

## Build-time selection

Custom builds accept every mask composed of the selected EDK2 release's defined
`DEBUG_*` bits. They do not infer final size from singleton measurements.
After compilation, an audit of the actual compiler dependency files warns about
selected categories without labelled source diagnostics. It retains every bit.
Dynamic/all-level logging and opaque vendor modules limit what that audit proves.

The builder starts with the smaller of the RELEASE FD capacity and the
selected loader limit, including for DEBUG builds. An outer compressed
firmware volume overflow triggers a rebuild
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

## When a custom image needs more flash

O6 and O6N share the following terminal BL33 slots at `0x406000`.
The build checks the selected BL1 identity and pinned flash configuration.
A release number alone cannot authorise growth.

| Radxa input | Original signed FIP allocation |
| --- | --- |
| 1.3.0 | `0x210000` |
| 1.3.1 | `0x1f9000` |
| 1.3.2 and 1.3.3 | `0x229000` |

The loader in `bootloader1.img` (`fcddd093649e`) obtains both address and
length from type 7 in the outer flash table (file offsets `0xa850c`,
`0xa84bc`). Its descriptor at `0xd3358` permits a larger load than is safe
on Orion. The FD must fit between `0x84400000` and the GOP framebuffer at
`0x84800000`. Independently, the complete signed FIP including certificates
and headers must fit in flash.

If it fits the original allocation, the builder preserves that layout and
normal OTA policy even with consent. Otherwise `DEBUG_ALLOW_LARGE_IMAGE=1`
permits an **offline** full image up to the 8 MiB package boundary. This
leaves at most `0x3fa000` bytes for the FIP. No earlier allocation moves.
The outer table records the actual signed length. Unused space stays erased.
The outer table is outside the signed payloads, so validation checks both
the table and the [certificate chains](firmware-chain-validation.md).

## Storage and deployment boundary

**Do not flash an enlarged image.** The UEFI variable store and FTW occupy
`[0x388000, 0x400000)` and the configuration blocks end at `0x406000`.
There is no later package entry, but the vendor TZCF at `0xf0000` describes
secure NOR storage in `[0x600000, 0x800000)`. In the vendor trusted FIP
`7ff0c68c436c`, BL31 passes this descriptor to BL32. Its ordinary 8 MiB
JEDEC path uses those offsets. Even some original BL33 layouts overlap
the declaration. An erased tail cannot establish runtime ownership.

The signed type-7 entry starts at `0x406000`. These exclusive ends
distinguish the reserved slot from the actual signed payload.

| Input | Slot end | Stock O6 end | Stock O6N end |
| --- | --- | --- | --- |
| 1.3.0 | `0x616000` | `0x5f72be` | `0x6072be` |
| 1.3.1 | `0x5ff000` | `0x5f72be` | `0x5f72be` |
| 1.3.2 and 1.3.3 | `0x62f000` | `0x6272be` | `0x6272be` |

The measured fixes-enabled 1.3.3 / 202611 RELEASE images on both boards
end at `0x6272d3`, also the O6N DEBUG end. Enlarged O6 DEBUG ends at
`0x63b2d3`. Fitting the original slot does not prove the range is free.

The ordinary `startup.nsh` selects a full update. Both CIX full-update
paths request writes across all 8 MiB in 128 KiB chunks, including the
tail beyond BL33. An accepted type-7 OTA writes the entry length at its
onboard base. The corrected protocol also requires equal lengths. Neither
interface proves which physical sectors are erased or preserved. OTA
is omitted on growth. Keep enlarged images off boot media until the
fitted chip, backend selection and persistence contract establish that the
range is free. Physical qualification still requires independent recovery,
UART capture, readback, cold and warm boot and persistence checks.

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

This policy keeps verbose logging separate from full `FIRMWARE_TARGET=DEBUG`
semantics. Printing still adds format strings, argument evaluation, calls and
runtime I/O cost; it cannot be cost-free. No string dictionary or replacement
compression format has been introduced. Existing firmware compression remains.

`DEBUG_ALLOW_LARGE_IMAGE` is included in the configuration stamp and the
experimental System Information rebuild recipe. Changes invalidate stale custom
outputs. `ARTEFACT_MODE=upstream` does not use these sizing/logging helpers and
does not permit enlarged layouts.
