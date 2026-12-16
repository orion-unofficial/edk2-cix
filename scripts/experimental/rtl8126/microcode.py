#!/usr/bin/env python3
"""Extract only the two RTL8126 MAC/PHY pairs from OpenBSD rgemcode.h.

Fetch sys/dev/microcode/rge/rgemcode.h at OpenBSD src commit
30a331d919e8138331d9365ba305c60c7953ade1. Redirect stdout to RgeFirmware.h
in the private build directory. Keep rge-license with the compiled image.
"""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import re


SOURCE = "935b98a44441fb8c0fc5c4c4df6268f3e14685b1b9ebc5228a867dedbd5c0311"
TABLES = (
    ("rtl8126_1_mac_bps", "Mac1", 217),
    ("rtl8126_2_mac_bps", "Mac2", 339),
    ("mac_r26_1_mcu", "Phy1", 7173),
    ("mac_r26_2_mcu", "Phy2", 2449),
)


def extract(raw: bytes) -> str:
    if sha256(raw).hexdigest() != SOURCE:
        raise ValueError("unexpected OpenBSD rgemcode.h")
    text = raw.decode("ascii")
    result = [text[:text.index("static struct")]]
    for src, dst, count in TABLES:
        _, data = text.split(f"}}, {src}[] = {{\n")
        pairs = data.split("\n}", 1)[0]
        if len(re.findall(r"\{ 0x[0-9a-f]{4}, 0x[0-9a-f]{4} \}", pairs)) != count:
            raise ValueError(f"incomplete {src}")
        result.append(f"STATIC CONST RGE_PAIR {dst}[] = {{\n{pairs}\n}};\n")
    return "\n".join(result)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("rgemcode", type=Path)
    try:
        print(extract(parser.parse_args().rgemcode.read_bytes()), end="")
    except (ValueError, OSError) as error:
        parser.error(str(error))
