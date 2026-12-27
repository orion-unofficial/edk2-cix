"""Exercise the independent TF-A selector over the maintained inventory."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from firmware_chain import ChainError, parse_fip
from stmm_integration import independent_tf_a
from independent_tf_a import bind, chain, DEVELOPMENT_KEY, export_outputs, sha256, source_hash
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
        component = independent_tf_a(ROOT)['ref']
        self.assertEqual(component, 'source/unofficial/cix/1.2/tf-a/v2.7')
        profiles = set()
        for i, row in enumerate(refs):
            *package, signer, recipe, tool = rows[i * len(paths):(i + 1) * len(paths)]
            self.assertEqual(helper, tool, row["ref"])
            self.assertEqual(sha256(git("cat-file", "blob", signer)), DEVELOPMENT_KEY)
            steps = unofficial_component_steps(ROOT, row["ref"])
            matches = [step["component"]["path"] for step in steps
                       if step.get("component", {}).get("ref") == component]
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

    def test_buildbox_exports_are_host_readable_at_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "bootloader2.img"
            receipt = root / "tf-a.json"
            expected = {image: b"signed image", receipt: b"validated receipt"}
            key = root / "key"
            key.write_bytes(b"private")
            key.chmod(0o600)
            for dest in expected:
                dest.write_bytes(b"previous")
                dest.chmod(0o600)

            replace = Path.replace

            def observe(temp, dest):
                self.assertEqual(temp.parent, dest.parent)
                self.assertEqual(dest.read_bytes(), b"previous")
                self.assertEqual(temp.read_bytes(), expected[dest])
                self.assertEqual(temp.stat().st_mode & 0o777, 0o644)
                return replace(temp, dest)

            mask = os.umask(0o077)
            try:
                with patch.object(Path, "replace", observe):
                    export_outputs(image, expected[image], expected[receipt])
            finally:
                os.umask(mask)
            for dest, data in expected.items():
                self.assertEqual(dest.read_bytes(), data)
                self.assertEqual(dest.stat().st_mode & 0o777, 0o644)
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)

    def test_failed_export_keeps_the_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp, "bootloader2.img")
            image.write_bytes(b"previous")
            with patch("os.fchmod", side_effect=PermissionError), self.assertRaises(PermissionError):
                export_outputs(image, b"new", b"receipt")
            self.assertEqual(image.read_bytes(), b"previous")
            self.assertEqual(list(image.parent.iterdir()), [image])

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
