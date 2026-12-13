# Source and compatibility

This independently authored SFH implementation comes from
[HeyMeco/edk2-cix-sky1](https://github.com/HeyMeco/edk2-cix-sky1), commit
`b4f35820216a0709abca9ccb799820794b466ffa`, under `firmware/sfh/`.
Mecid introduced the implementation in
`6e36b6f3e5abcfc3026670407c02137ef641dcd6`.
The source files carry the BSD-2-Clause-Patent identifier.
No vendor-source SFH, SE, DDR or CSU_PM material is included here.

The eight maintained vendor releases on O6 and O6N all contain the same raw
Cortex-M image in firmware-table entry type 8 at flash offset `0x101000`.
The selector admits the reviewed Radxa 1.2.x and 1.3.x SE loaders by the
SHA-256 of their entire ROM-carved images. They copy the declared extent to
the SE aperture at `0x60000000`, mapped to SFH SRAM at CPU address
`0x20000000`, then release the core from reset. The replacement retains the
reset vector, initial stack and `0xaabb` ready handshake. The reviewed vendor
and source payloads have no SFH-specific signature envelope. The source
payload is experimental and opt-in.

The pinned Sky1 model comparison exercised 162 phases of the exact stock and
source payloads, with no unexpected differences. It observed known differences
in handling unraised interrupts 61–63 and in avoiding the vendor firmware's
post-resume UART polling delays. `scripts/ci/qualify_sfh_load.py` additionally runs
the unchanged vendor SE heap initialiser and SFH loader against the exact
packaged image in the pinned QSPI model. It requires an exact copy, reset
release and the ready handshake on the resulting bytes, then verifies that
the same code rejects a missing entry without releasing reset. The model
starts at the loader boundary with prepared ROM state. Boot ROM authentication,
physical bus timing, wake-up and suspend/resume require separate evidence.
