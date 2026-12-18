#!/usr/bin/env python3
"""Execute the real Radxa MemIEcc override and mode wrapper with synthetic DDR I/O."""
import argparse
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ci import probe_vendor_inline_ecc as probe
from diagnostics.inspect_ddr_config import extract_bl1, flash_report, require
from experimental.sky1_se.vendor_trial import carrier, prepare


def exercise(data, setting):
    probe.validate_unicorn()
    info = flash_report(data)
    kind, entry, lookup = {
        probe.LEGACY.se_sha256: (probe.LEGACY, 0x1f29e, 0x1e7e2),
        probe.LATER.se_sha256: (probe.LATER, 0x1fc86, 0x1f1ca),
    }[info["bl1"]["se_window_sha256"]]
    bset = info["memory_config"]["bset"]
    off = info["flash"]["entries"][3]["offset"] + bset["offset"]
    # Start the byte opposite the requested value, so both assignments must execute.
    model = probe.DriverRun(extract_bl1(data, "trial"), kind, 15, inline=not setting)
    model.uc.mem_write(probe.BSET, data[off:off + bset["length"]])

    def locate():
        require(model.r(probe.UC_ARM_REG_R0) == 0x1007, "unexpected configuration block")
        for reg, value in ((probe.UC_ARM_REG_R1, bset["length"]), (probe.UC_ARM_REG_R2, probe.BSET)):
            model.uc.mem_write(model.r(reg), value.to_bytes(4, "little"))
        model.bset_reads += 1
        return 0

    # Final MemSetupGetField(0x2b, 1, &(*r4)->Features.IEcc).
    # Supply the global pointer and the directory lookup, keep both vendor memcpy calls.
    model.stubs[lookup] = locate
    pointer = probe.BSET + 0x100
    model.uc.mem_write(pointer, (probe.FEATURE - 0x23).to_bytes(4, "little"))
    model.w(probe.UC_ARM_REG_R4, pointer)
    model.run(entry, until=probe.address(entry + 12))
    require(model.r(probe.UC_ARM_REG_R0) == model.bset_reads == 1
            and model.uc.mem_read(probe.FEATURE + 0x17, 1) == bytes([setting]), "override was not imported")
    model.run(kind.wrapper)
    events = [(ch, mode) for name, ch, mode in model.events if name == "inline-mode"]
    require(events == ([(ch, mode) for mode in (1, 3) for ch in range(4)] if setting else [])
            and model.started == model.completed == model.pass_reads == (15 if setting else 0)
            and model.bist_masks == ([0] if setting else []), "unexpected priming path")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packages", type=Path, nargs="+")
    for path in parser.parse_args().packages:
        image, _ = carrier(path.parent, path.name)
        for value in (0, 1):
            trial, note = prepare(image, value)
            exercise(trial, value)
            print(path.name, value, note["sha256"])
