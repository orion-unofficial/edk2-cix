"""Check the hosted fan-out, local matrix isolation and fail-closed joins."""

import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from build import download
from ci import act_plan, check_identity_integrity as identity, quality_checks, quality_shards as shards

ROOT = Path(__file__).resolve().parents[2]


class SchedulingTests(unittest.TestCase):
    def test_isolated_act_plan_including_nested_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflows = root / ".github/workflows"
            workflows.mkdir(parents=True)
            for path in (ROOT / ".github/workflows").glob("*.yaml"):
                text = path.read_text()
                self.assertNotIn("max-parallel:", text)
                self.assertEqual(text.count("    strategy:\n"), text.count("    strategy:\n      fail-fast: false\n"))
                (workflows / path.name).write_text(text)
            plan = act_plan.prepare(root, ".github/workflows/build-branch-ci.yaml")
            self.assertIn(f"uses: ./{act_plan.PLAN}/source-quality.yaml", (root / plan).read_text())
            for path in workflows.glob("*.yaml"):
                hosted = path.read_text()
                local = (root / act_plan.PLAN / path.name).read_text()
                self.assertEqual(hosted.count("    strategy:\n"), local.count("      max-parallel: 1\n"))
                self.assertNotIn("uses: ./.github/workflows/", local)
                self.assertEqual(hosted, (ROOT / ".github/workflows" / path.name).read_text())

    def test_full_and_exported_gates_match_local(self):
        def commands(*groups):
            with patch.object(quality_checks, "git_files", return_value=[]), patch.object(quality_checks, "run") as run:
                for group in groups:
                    quality_checks.test(group=group, skip_minimised_clone=True)
                return [c.args[0] for c in run.call_args_list]

        local = commands("")
        local.remove(["python3", "-m", "unittest", "discover", "-s", "scripts", "-p", "test_*.py"])
        self.assertCountEqual(local, commands("checks", "inputs"))
        workflow = (ROOT / ".github/workflows/source-quality.yaml").read_text()
        for checkout in shards.CHECKOUTS:
            for group in shards.GROUPS:
                self.assertIn(f"steps.gate.outputs.{checkout}_{group} ", workflow)
        self.assertIn("if: ${{ always() }}", workflow)
        self.assertIn('test "$OUTCOME" = success', workflow)
        self.assertIn("python3 scripts/ci/quality_shards.py verify\n", workflow)

    def test_expensive_modules_do_not_share_a_shard(self):
        modules = ("firmware_build_recipe", "firmware_reconfiguration",
                   "release_tree_expectations", "selected_release_entry")
        self.assertCountEqual([shards.shard_for("tests.test_" + name) for name in modules], shards.UNITS)

    def test_duplicate_discovery_and_empty_partition_rejected(self):
        case = unittest.FunctionTestCase(lambda: None)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            shards.partition(unittest.TestSuite([case, case]))
        with self.assertRaisesRegex(ValueError, "empty"):
            shards.partition(unittest.TestSuite([case]))

    def test_failed_or_incomplete_joins(self):
        rows = {}
        for env in shards.CHECKOUTS:
            for group in shards.GROUPS:
                key = f"{env}_{group}"
                rows[key] = key + "=" + ("a" * 64 + ":8:2" if group in shards.UNITS else "passed")
        shards.verify(rows)
        for bad in (None, "", rows["full_unit2"], "full_unit1=" + "b" * 64 + ":8:2",
                    "full_unit1=" + "a" * 64 + ":8:1", "full_unit1=" + "a" * 64 + ":9:2"):
            attempt = dict(rows, full_unit1=bad)
            if bad is None:
                del attempt["full_unit1"]
            with self.assertRaises(ValueError):
                shards.verify(attempt)

    def test_transient_get_retries_only_transport(self):
        def http(code):
            return urllib.error.HTTPError("url", code, "fixture", {}, None)

        with patch.object(download.time, "sleep") as sleep, \
                patch.object(download.urllib.request, "urlopen") as fetch:
            fetch.side_effect = [http(503), urllib.error.URLError(TimeoutError()), io.BytesIO(b"ok")]
            self.assertEqual(download.download("url"), b"ok")
            self.assertEqual(sleep.call_count, 2)
            for error, attempts in ((http(404), 1), (http(403), 1), (http(503), 5)):
                fetch.reset_mock()
                fetch.side_effect = error
                with self.assertRaises(urllib.error.HTTPError):
                    download.download("url")
                self.assertEqual(fetch.call_count, attempts)
                error.close()
            fetch.side_effect = [io.BytesIO(b"oversized")]
            with self.assertRaisesRegex(OSError, "limit"):
                download.download("url", limit=2)

    def test_identity_scan_shared_trees_message_and_split_literal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                                                *args], cwd=root, text=True).strip()

            git("init", "-q")
            path = root / "text"
            path.write_text("approved\n")
            git("add", ".")
            git("commit", "-qm", identity.LEGACY_ROOT)
            clean = git("rev-parse", "HEAD^{tree}")
            self.assertFalse(identity.contains_legacy_name(root, {clean}))
            with patch.object(identity, "source_refs", return_value=["HEAD"]):
                self.assertIn("commit-message", identity.scan_source_refs(root, False)[0])
            path.write_text("x" * (1024 * 1024 - 2) + identity.LEGACY_ROOT + "\n")
            (root / "binary").write_bytes(b"\x00" + identity.LEGACY_ROOT.encode())
            git("add", ".")
            git("commit", "-qm", "new tree")
            git("branch", "alias")
            self.assertTrue(identity.contains_legacy_name(root, {clean, git("rev-parse", "HEAD^{tree}")}))
            with patch.object(identity, "source_refs", return_value=["HEAD", "alias"]):
                problems = identity.scan_source_refs(root, False)
            self.assertEqual(len(problems), 2)
            self.assertTrue(all(":text:1:" in issue for issue in problems))
