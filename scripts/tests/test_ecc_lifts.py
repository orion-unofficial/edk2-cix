"""Check each maintained lift, compile identical board memory sources only once."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from ci.firmware_ci_matrix import maintained_lifts
from diagnostics.inspect_ddr_config import memory_config
from experimental.sky1_se.vendor_trial import request
from integration.source_porting import git_blob_bytes_batch
from source_lifecycle import tree_entries

ROOT = Path(__file__).resolve().parents[2]
BOARDS = json.loads((ROOT / "config/policies.json").read_text())["firmware_qualification_policy"]["boards"]
PLAT = "edk2-platforms/Platform/"
ORION = PLAT + "Radxa/Orion/"


def effective(ref, paths):
    layers = ("src/", "custom/overlay/")
    entries = tree_entries(ROOT, ref, [layer + path for layer in layers for path in paths])
    result = {}
    for layer in layers:
        for path, entry in entries.items():
            if path.startswith(layer):
                if entry.mode not in ("100644", "100755"):
                    raise ValueError(f"unexpected source mode for {path}")
                result[path[len(layer):]] = entry.object_id
    return result


def build_config(objects):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        blobs = git_blob_bytes_batch(ROOT, objects.values())
        for name, oid in objects.items():
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(blobs[oid])
        build = subprocess.run(["make", "-s"], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if build.returncode:
            raise RuntimeError(build.stdout.decode(errors="replace"))
        return (root / "memory_config.bin").read_bytes()


class EccLifts(unittest.TestCase):
    def test_inventory(self):
        checked = set()
        paths = [ORION + board + "/mem_config/" for board in BOARDS]
        for family, release, ref in maintained_lifts(ROOT):
            data = effective(ref, paths)
            for prefix in paths:
                group = {p[len(prefix):]: oid for p, oid in data.items() if p.startswith(prefix)}
                key = tuple(sorted(group.items()))
                if key in checked:
                    continue
                checked.add(key)
                with self.subTest(family=family, release=release, prefix=prefix):
                    self.assertIn("Makefile", group)
                    config = build_config(group)
                    for value in (0, 1):
                        result = memory_config(request(config, value))
                        self.assertEqual(result["bset"]["overrides"]["MemIEcc"], value)
        self.assertTrue(checked)
