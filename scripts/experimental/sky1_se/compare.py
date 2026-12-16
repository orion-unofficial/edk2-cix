#!/usr/bin/env python3
"""Offline differential boot and priming checks for the reviewed four-channel profiles."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

CIX = "3af7c5e9da2fbad2cc79edba164b9b41a892d57e465fed9894e3568506254d76"
FIXED = "9c011e38c4eb8cea8a2881aa757534ae1f5a14d7657b9ec00aee3a5a81edc61f"


def check_inline(status, output):
    """Admit only the precise extra reads made by the interlock on successful priming."""
    reads = [(0x3cc, 8, 10), (0x3d0, 2, 3), (0x3d4, 2, 3), (0x410, 4, 7), (0x580, 1, 2), (0x598, 5, 8)]
    lines = output.splitlines()
    expected = [
        f"     reads of {base + offset:#x}: CIX {old} (SmnRegRead32 {old}) | open {new} (SmnRegRead32 {new})"
        for base in range(0x4c010000, 0x4c090000, 0x20000) for offset, old, new in reads
    ]
    if (status != 1 or len(lines) < 28 or not lines[0].startswith("DIFF DDR: boot: running (") or
            lines[1:25] != expected or not lines[25].startswith("ok   DDR: debug service: running (") or
            not lines[26].startswith("ok   DDR: idle: running (") or lines[27] != "24 differences, 33 expected in 3 kinds"
            or any(line.startswith("DIFF") for line in lines[1:])):
        raise ValueError("unexpected Inline differential result\n" + output)


def run(lab, cix, flash):
    if sha256(cix.read_bytes()).hexdigest() != CIX:
        raise ValueError("unexpected CIX debug reference")
    elf = lab / "out/se_fw.elf"
    with TemporaryDirectory() as directory:
        raw = Path(directory) / "se.bin"
        subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", elf, raw], check=True)
        if sha256(raw.read_bytes()).hexdigest() != FIXED:
            raise ValueError("unexpected linked SE")
    # The simulator loads the ELF directly. It does not execute the boot ROM.
    command = [lab / "emu/target/release/sky1emu", "se-test", elf, flash, "--cix", cix]
    ordinary = subprocess.check_output([*command, "--ddr", "--suspend"], text=True, timeout=600)
    if not all(s in ordinary for s in ("ok   DDR: boot: running", "ok   DDR: idle: running",
                                       "wake and resume: running", "\n0 differences,")):
        raise ValueError("incomplete reference boot\n" + ordinary)
    inline = subprocess.run([*command, "--ddr", "--ddr-feature", "IEcc=1"],
                            text=True, stdout=subprocess.PIPE, timeout=600)
    check_inline(inline.returncode, inline.stdout)
    print(f"{flash.name} boot and suspend matched, Inline added 24 checked read sites", flush=True)
    subprocess.run([*command, "--orion-prime"], check=True, timeout=600)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("cix", type=Path)
    parser.add_argument("flash", type=Path, nargs="+", help="private full flash input for simulation only")
    args = parser.parse_args()
    for image in args.flash:
        run(args.lab.resolve(), args.cix.resolve(), image.resolve())
