"""Exercise the independent TF-A selector over the maintained inventory."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from firmware_chain import ChainError, parse_fip
from independent_tf_a import bind, chain, COMPONENT, DEVELOPMENT_KEY, sha256, source_hash
from reconstruction_common import ref_manifest_records, unofficial_component_steps

ROOT = Path(__file__).resolve().parents[2]


def git(*args, data=None):
    return subprocess.check_output(["git", *args], cwd=ROOT, input=data)


class IndependentTfATests(unittest.TestCase):
    def test_every_maintained_source_selects_one_component_and_a_matching_chain(self):
        refs = [row for row in ref_manifest_records(ROOT, "refs-unofficial.json")
                if row["type"] == "unofficial-release-checkpoint"]
        self.assertTrue(refs)
        inputs = ("Firmwares/bootloader1.img", "Firmwares/bootloader2.img",
                  "certs/trusted_key_no.crt", "spi_flash_config_all.json")
        paths = [chain.PACKAGE + "/" + name for name in inputs]
        paths.extend((chain.CIX_SIGNING_KEYS + "/cix_privatekey.pem", "src/Makefile",
                      "src/scripts/independent_tf_a.py"))
        request = "".join(f"{row['object_id']}:{p}\n" for row in refs for p in paths)
        rows = git("cat-file", "--batch-check=%(objectname)", data=request.encode()).decode().splitlines()
        self.assertEqual(len(rows), len(refs) * len(paths))
        self.assertTrue(all(len(item) == 40 for item in rows))
        helper = git("hash-object", "scripts/independent_tf_a.py").decode().strip()
        profiles = set()
        for i, row in enumerate(refs):
            *package, signer, recipe, tool = rows[i * len(paths):(i + 1) * len(paths)]
            self.assertEqual(helper, tool, row["ref"])
            self.assertEqual(sha256(git("cat-file", "blob", signer)), DEVELOPMENT_KEY)
            steps = unofficial_component_steps(ROOT, row["ref"])
            matches = [step["component"]["path"] for step in steps
                       if step.get("component", {}).get("ref") == COMPONENT]
            self.assertEqual(len(matches), 1, row["ref"])
            source = git("cat-file", "blob", recipe).decode()
            self.assertEqual([line for line in source.splitlines() if "ORION_TFA_SOURCE :=" in line],
                             ["override ORION_TFA_SOURCE := " + matches[0].removeprefix("src/")], row["ref"])
            self.assertIn("'ENABLE_TF_A_FIXES=", source, row["ref"])
            profiles.add(tuple(package))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for group in profiles:
                for path, blob in zip(inputs, group):
                    (root / path).parent.mkdir(exist_ok=True)
                    (root / path).write_bytes(git("cat-file", "blob", blob))
                profile = chain.reference(root, chain.load_catalog())
                stock = (root / inputs[1]).read_bytes()
                members = parse_fip(stock)
                binary, leaf = members["soc-fw"], members["soc-fw-cert"]
                self.assertEqual(parse_fip(bind(stock, profile, binary, leaf)), members)
                for bad, image, cert in ((stock[:-1], binary, leaf), (stock, binary[:-1], leaf),
                                         (stock, binary, members["tos-fw-cert"])):
                    with self.assertRaises(ChainError):
                        bind(bad, profile, image, cert)

    def test_cache_tracks_uncommitted_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            target = src / "platform.mk"
            target.write_text("SKY1_SUSPEND_TRACE := 0\n")
            first = source_hash(src)
            (src / "build").mkdir()
            (src / "build/bl31.bin").touch()
            self.assertEqual(first, source_hash(src))
            target.write_text("SKY1_SUSPEND_TRACE := 1\n")
            self.assertNotEqual(first, source_hash(src))
