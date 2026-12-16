#!/usr/bin/env python3
"""Compare both RTL8126 upload and tuning paths with the pinned OpenBSD C.

Run with MdePkg/Include and a directory containing if_rge.c, if_rgereg.h
and rgemcode.h from openbsd/src 30a331d919e8138331d9365ba305c60c7953ade1.
Uses an offline host compiler and an OCP callback, without PCI access.
"""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory


def select(path, digest, *ranges):
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"unexpected OpenBSD {path.name}")
    lines = data.decode("ascii").splitlines(keepends=True)
    return "\n".join("".join(lines[start - 1:end]) for start, end in ((1, 18), *ranges))


def check(include, inputs):
    from microcode import extract

    source = Path(__file__).resolve().parent
    # Unchanged OpenBSD declarations, OCP accessors, patch negotiation,
    # MCU loading and both tuning functions, ordered by dependency.
    header = select(inputs / "if_rgereg.h", "84f794bc68bae5cb41622515a1e4709f3d9dba1a206b34f2376f706d81a0041f",
                    (57, 58), (210, 217), (442, 445), (539, 540), (545, 565), (677, 687))
    digest = "50e921a2876bb5e559730bea89e3bda4a76cf73bbba192f42473cc312cf563c3"
    reference = select(inputs / "if_rge.c", digest, (4633, 4653), (4742, 4776), (4340, 4363),
                       (4531, 4539), (2850, 2879), (2729, 2848), (4160, 4239), (3334, 3754))
    setup = select(inputs / "if_rge.c", digest, (4282, 4288), (2989, 2990))
    raw = (inputs / "rgemcode.h").read_bytes()
    with TemporaryDirectory() as directory:
        out = Path(directory)
        (out / "RgeFirmware.h").write_text(extract(raw))
        (out / "rgemcode.h").write_bytes(raw)
        (out / "Register.h").write_text(header)
        (out / "OpenBsd.h").write_text(reference)
        (out / "Setup.h").write_text(setup)
        binary = out / "trace"
        run(["cc", "-std=c11", "-UNDEBUG", "-fshort-wchar", "-I", out, "-I", include, "-I", include / "AArch64",
             source / "TestRge.c", "-o", binary], check=True)
        run([binary], check=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("include", type=Path)
    parser.add_argument("inputs", type=Path)
    args = parser.parse_args()
    check(args.include, args.inputs)
