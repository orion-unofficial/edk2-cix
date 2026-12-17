#!/usr/bin/env python3
"""Stage a private SNP overlay outside a clean rendered firmware checkout."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory

from microcode import extract


HERE = Path(__file__).resolve().parent
# Effective DSC + NUL + FDF, including original line endings and overlay precedence.
PLATFORMS = {
    "1.2.4-202208-O6": "2a2e62be866fe4e2fd4c0c302d23f4c55813039b6a7fff551086a8e67fd85314",
    "1.2.4-202208-O6N": "67f2c0d718b0605e79c1744023ceffe642c91a1e88dd11418813f6eee35b5b72",
    "1.2.4-202611-O6": "4f0130e482df39199fa8af8937492005c64c238d1978385cfe3a32515b73edaf",
    "1.2.4-202611-O6N": "b36dab54f2d9634f1425356e8e0ab40c48930af8356261d0b6e3517b70e0f8d4",
    "1.3.3-202208-O6": "39e9f8401e4fa0bb7a109816364853dd30439fab2352c3745494941edda55f52",
    "1.3.3-202208-O6N": "dd9b694ca220faef51648da3f1e2690f5893bcd8a65869a6017c9a949e670f8e",
    "1.3.3-202611-O6": "177f8082a8a108048bbea5844a8907ef800257e835ae40092a98a9914195e26e",
    "1.3.3-202611-O6N": "4185d7a990649413d187833073a2b082cab0d2f535ed30982d28f5acc27aab71",
}


def select(board, dsc, fdf):
    digest = sha256(dsc + b"\0" + fdf).hexdigest()
    matches = [key for key, value in PLATFORMS.items()
               if key.endswith("-" + board) and value == digest]
    if len(matches) != 1:
        raise ValueError("unreviewed platform or inconsistent board")
    with TemporaryDirectory() as directory:
        dpath = Path(directory, "board.dsc")
        fpath = Path(directory, "board.fdf")
        dpath.write_bytes(dsc.replace(b"\r\n", b"\n"))
        fpath.write_bytes(fdf)
        for flags in (["--check"], []):
            run(["git", "apply", "--whitespace=error", *flags, HERE / "selection.patch"],
                check=True, cwd=directory)
        updated = dpath.read_bytes()
        if b"\r\n" in dsc:
            updated = updated.replace(b"\n", b"\r\n")
        return matches[0], updated, fpath.read_bytes()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("render", type=Path)
    parser.add_argument("board", choices=("O6", "O6N"))
    parser.add_argument("rgemcode", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    root = args.render.resolve()
    out = args.output.resolve()
    if out.is_relative_to(root):
        parser.error("output must be a new directory outside the firmware tree")
    platform = Path("edk2-platforms/Platform/Radxa")
    board = platform / "Orion" / args.board
    sources = []
    for extension in ("dsc", "fdf"):
        relative = board / f"{args.board}.{extension}"
        overlay = root / "custom/overlay" / relative
        path = overlay if overlay.is_symlink() or overlay.exists() else root / "src" / relative
        if not path.resolve(strict=True).is_relative_to(root):
            parser.error("external platform reference")
        sources.append(path.read_bytes())
    target, dsc, fdf = select(args.board, *sources)
    microcode = extract(args.rgemcode.read_bytes())
    out.mkdir(mode=0o700)
    driver = out / platform / "Drivers/OrionSnp"
    driver.mkdir(parents=True)
    for name in ("OrionSnp.inf", "OrionSnp.c", "RgeHw.c", "RgeHw.h", "RgePhy.h", "rge-license"):
        copyfile(HERE / name, driver / name)
    (driver / "RgeFirmware.h").write_text(microcode, encoding="ascii")
    (out / board).mkdir(parents=True)
    for extension, body in (("dsc", dsc), ("fdf", fdf)):
        (out / board / f"{args.board}.{extension}").write_bytes(body)
    print(f"{target} private overlay ready. Select RTL8126_UNDI=off with networking enabled.")


if __name__ == "__main__":
    main()
