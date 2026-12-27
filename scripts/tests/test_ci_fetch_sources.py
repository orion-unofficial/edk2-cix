"""Exercise checkout policy against a real shallow transport and a stalled Git."""

import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "ci/fetch_sources.sh"


@unittest.skipUnless(shutil.which("timeout"), "GNU timeout required on Actions")
class FetchSources(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.origin = self.root / "origin"
        self.repo = self.root / "runner"
        self.env = dict(os.environ, ACT="", GITHUB_REF_NAME="build")
        self.git("init", "-q", "-b", "build", self.origin, cwd=self.root)
        for label in ("old", "new"):
            self.git("-c", "user.name=CI", "-c", "user.email=ci-regression",
                     "commit", "--allow-empty", "-qm", label, cwd=self.origin)
        self.git("branch", "source/test", cwd=self.origin)
        self.git("tag", "source/test-tag", cwd=self.origin)
        self.git("branch", "qualification/test", "HEAD~", cwd=self.origin)
        self.git("clone", "-q", "--depth=1", self.origin.as_uri(), self.repo, cwd=self.root)
        self.head = self.git("rev-parse", "HEAD")

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.repo, text=True).strip()

    def fetch(self, mode, ok=True, **env):
        result = subprocess.run(["bash", SCRIPT, mode], cwd=self.repo, env={**self.env, **env},
                                text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)
        return result

    def test_shallow_tips_and_staged_history(self):
        self.fetch("tips")
        for ref in ("refs/heads/source/test", "refs/tags/source/test-tag"):
            self.assertEqual(self.git("rev-parse", ref), self.head)
        self.assertEqual(self.git("rev-list", "--count", "source/test"), "1")
        self.assertFalse(self.git("branch", "-r", "--list", "origin/qualification/*"))
        self.fetch("tips", GITHUB_REF_NAME=f"qualification/orion-160-{self.head}/harness")
        self.assertEqual(self.git("rev-parse", "--is-shallow-repository"), "false")
        self.assertEqual(self.git("rev-parse", "origin/qualification/test"), self.git("rev-parse", "HEAD~"))
        # The full checkout path uses its existing snapshot, even offline.
        self.git("branch", "-d", "source/test")
        self.git("remote", "set-url", "origin", (self.root / "unreachable").as_uri())
        self.fetch("full")
        self.assertEqual(self.git("rev-parse", "source/test"), self.head)
        self.git("remote", "set-url", "origin", self.origin.as_uri())
        self.fetch("tips", ok=False)
        self.fetch("tips", ACT="true")
        self.assertEqual(self.git("rev-list", "--count", "source/test"), "2")

    def test_no_retry_after_success_or_unbounded_wait(self):
        for name, body in (("sleep", "exit 0"), ("timeout", """
test "$1:$2:$3:$4" = --kill-after=15s:180s:git:fetch || exit 2
echo call >>calls
if [ "$(wc -l <calls)" -le "$STALLS" ]; then exit 124; fi
shift 2
exec "$@"
""")):
            path = self.root / name
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o755)
        for stalls in [0, 1, 3]:
            (self.repo / "calls").write_text("")
            self.fetch("tips", ok=stalls < 3, STALLS=str(stalls), PATH=f"{self.root}:{os.environ['PATH']}")
            self.assertEqual(len((self.repo / "calls").read_text().splitlines()), min(stalls + 1, 3))
