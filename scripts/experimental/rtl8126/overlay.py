#!/usr/bin/env python3
"""Stage a private SNP overlay outside a clean rendered firmware checkout."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory

if __package__:
    from .microcode import extract
    from .exit_core import extract as exit_policy
else:
    from microcode import extract
    from exit_core import extract as exit_policy


HERE = Path(__file__).resolve().parent
# Effective DSC + NUL + FDF, including original line endings and overlay precedence.
# Several lifts share each pair. Do not infer the DXE policy from its digest.
PLATFORMS = {
    "O6": {
        "0d0bf06ae53558cb7582eaad28bf1709d89d8f9de85f1422e15b4497ba8d55a5",
        "177f8082a8a108048bbea5844a8907ef800257e835ae40092a98a9914195e26e",
        "194cc53c120f78eef8e10f398424618e349630433d3ff77579553bcc0b906e8d",
        "293db3448bf0ace97d10a6e34989a43ef935470264212bc7d5051c0f4c5dfe34",
        "2a2e62be866fe4e2fd4c0c302d23f4c55813039b6a7fff551086a8e67fd85314",
        "3069f1ebcb590a8437943b3dba3531733f58980de28afba950856a6f47241805",
        "393ccca3dbb893e448a7487f395e536303af6524720556816b44559a448d3010",
        "39e9f8401e4fa0bb7a109816364853dd30439fab2352c3745494941edda55f52",
        "3f636758afbed2fa0a4e7db2699ab7ba481376a6a4451644ce99948093965f62",
        "4f0130e482df39199fa8af8937492005c64c238d1978385cfe3a32515b73edaf",
        "5289160ff3902bdccb04ed38e23930d646a30386394ed1a4ea89d2ea8db9df71",
        "569f462ada6ad638eef7041b5ae2217603eef6cb865c4dcf074e14caa9083e1e",
        "83568b72eceb4d2540f994b17832949873a63b624b6c02145f5043076391e9b2",
        "9c08990f363f08c8ad0f6182602d34e3c96a7576561703988639885cf52911bf",
        "a1505ff896137c32bd14d47c804e913b9ea4e7f7e7c3b77d2716b2ae979acdcc",
        "ae19caf84ec52c67175fea0ec1de22956e36adc272eeab6b6036fa223675d84c",
        "c38c6af34cb897f73bc34dd9dc0328a86f476cc7aff62f2b269ca238a43bfeab",
        "e40d2ae12265f60838a41df5fd6e09c0a99ba42833f54ac182217f2c84a93d0b",
        "e6a298399fd0211922b0ae01b1efa56a2dffcd30b5004e68c8c9803d30a3a3c0",
        "eea6c3b9077c6da0c6ebe86925d467bd8c92512c81a4a0abce83892693989b6c",
    },
    "O6N": {
        "033dffaa53803bbcb424b4de71df214ee71a3af2646e4603a0f25adfa03965dd",
        "075882f818c84119e4e4572e67f3f5e69f25bf345e2087181fa4f875266f3240",
        "336f97aa76436e6232b7a350c9fc8675062bd6980bd0b9ee7d7d1800fcf54761",
        "4185d7a990649413d187833073a2b082cab0d2f535ed30982d28f5acc27aab71",
        "4f808be3a6546fbe598288aeb460678e282b1e7e1b8d80aa4365fdedc2420d5e",
        "543baae1d7d13258f8d31229cfb2b288fec02ba73d0fbc87567d1025d44c0171",
        "5a4245924406494961d95269622f886a7ba69d9c14e7c3bbdf98a4be17a3b7ae",
        "5d88d001794dc708c19f8a20dd48722fd9c954fa176aa6e5b0863103f4f2552c",
        "67f2c0d718b0605e79c1744023ceffe642c91a1e88dd11418813f6eee35b5b72",
        "77e0cfe5e2770359915f4be284cb3145340cea532982bac651394a43a5f80ceb",
        "908a6539c23ad3bb8649e4bc89bc2cf105314bd5695ad4dc8f2b1fced29d3fea",
        "9c1b46c2339f388da311d1a10e6a6a39b7396414195f4854df5fa8a42a506027",
        "a80ea494731c5722575e9d30fef917288d1a501d078062de7864b8078fea6397",
        "a9f3a8bf6e5000a2ef7b7fba08d9a0e15a9f3af134e1d2f588750711e0d410a0",
        "ad3bea566e45b1e8fc8377a83d80591f4b53d695f21cdb8eaae762a5c53196a1",
        "ae4cae883a128173ff59679b64aaf74c87e477ef22782e999778862f1b16c10c",
        "b36dab54f2d9634f1425356e8e0ab40c48930af8356261d0b6e3517b70e0f8d4",
        "bcfa0baf5bf074d3dbcbcc00861fee061f9ca80ef4a093e957fb2dc1f37d80c7",
        "c7685dda20c305f10fd6346b16eec6fe4435f526d7249d00adbfd076100b3ea7",
        "c7e9214661ea7ef406e311e32493504cdb7cdf8c37ecd5532bb7d720dcc35a33",
        "ca5f8ca4179a55f63c28f665ca261c9969c8daaba769d41f1f955982fce0aa6f",
        "ce438dc0c25b8c9ac84698cd2fa290f46cf52ca2c169391a8c7aecf22d955630",
        "d2d80d61eed22f4fbb7294de57a9d63e43db319b5a0093150ef720d02feccac8",
        "d6ab04db1a8a5b368f741bec2503851b9535b57fb76b7f56aa00c74197d3da03",
        "dd9b694ca220faef51648da3f1e2690f5893bcd8a65869a6017c9a949e670f8e",
        "ebfa73de3075eed4f30ac0867f8aea5288b74c971a536b77105c1ff2dead06f5",
        "ee5387931a20b4f7665461f8a91d4817168f08e4d93ea2de7d2949f30d7d12c7",
        "fec3ed2900901a7de2543830a6287a7fdb96e04e66cd4a42de6b9880829a0349",
    },
}


def select(board, dsc, fdf):
    digest = sha256(dsc + b"\0" + fdf).hexdigest()
    if digest not in PLATFORMS[board]:
        raise ValueError("unreviewed platform or inconsistent board")
    with TemporaryDirectory() as directory:
        dpath = Path(directory, "board.dsc")
        fpath = Path(directory, "board.fdf")
        dpath.write_bytes(dsc.replace(b"\r\n", b"\n"))
        fpath.write_bytes(fdf.replace(b"\r\n", b"\n"))
        for flags in (["--check"], []):
            run(["git", "apply", "--whitespace=error", *flags, HERE / "selection.patch"],
                check=True, cwd=directory)
        updated = dpath.read_bytes()
        image = fpath.read_bytes()
        if b"\r\n" in dsc:
            updated = updated.replace(b"\n", b"\r\n")
        if b"\r\n" in fdf:
            image = image.replace(b"\n", b"\r\n")
        return digest, updated, image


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
    core = root / "src/edk2/MdeModulePkg/Core/Dxe"
    policy, _ = exit_policy(lambda path: (core / path).read_bytes())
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
    print(f"{args.board} {target} DXE {policy} private overlay ready. Select RTL8126_UNDI=off with networking enabled.")


if __name__ == "__main__":
    main()
