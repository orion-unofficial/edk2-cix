# Source and compatibility

This independently authored SFH implementation comes from
[HeyMeco/edk2-cix-sky1](https://github.com/HeyMeco/edk2-cix-sky1), commit
`b4f35820216a0709abca9ccb799820794b466ffa`, under `firmware/sfh/`.
Mecid introduced the implementation in
`6e36b6f3e5abcfc3026670407c02137ef641dcd6`.
The source files carry the BSD-2-Clause-Patent identifier.
No vendor-source SFH, SE, DDR or CSU_PM material is included here.

The Orion package uses the raw Cortex-M image in firmware-table entry 8.
The vendor SE copies the indicated extent to hub SRAM and releases the core.
The replacement retains the reset vector, initial stack and `0xaabb` ready
handshake. The reviewed vendor and source payloads have no SFH-specific
signature envelope. The source payload is experimental and opt-in.

The pinned Sky1 model comparison exercised 162 phases of the exact stock and
source payloads, with no unexpected differences. It observed known differences
in handling unraised interrupts 61–63 and in avoiding the vendor firmware's
post-resume UART polling delays. Offline results do not qualify physical
wake-up or suspend/resume.
