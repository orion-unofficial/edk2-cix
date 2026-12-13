#!/usr/bin/env python3
"""Verify that cache pruning cannot delete release tags."""

import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from integration import prune_cache_refs
from tests.test_support import commit_all, git, write_file


class PruneCacheRefTests(unittest.TestCase):
    def test_delete_only_removes_the_verified_cache_branch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            git(repo, "init", "-b", "build")
            git(repo, "config", "user.name", "Cache prune test")
            git(repo, "config", "user.email", "test@example.invalid")
            write_file(repo, "README.md", "cache-prune fixture\n")
            commit = commit_all(repo, "Fixture")
            cache = "source/cache/release/test"
            tags = ("orion-test-fixture", cache)
            for tag in tags:
                git(repo, "tag", tag, commit)
            write_file(repo, "README.md", "distinct cache tree\n")
            cache_commit = commit_all(repo, "Cache content")
            tree = git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
            git(repo, "branch", cache, cache_commit)

            with (
                patch.object(prune_cache_refs, "repo_root", return_value=repo),
                patch.object(prune_cache_refs, "expected_cache_refs", return_value={cache: tree}),
                patch("sys.argv", ["prune_cache_refs.py", "--delete", "1"]),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                prune_cache_refs.main()

            self.assertIn(f"deleted {cache}", output.getvalue())
            self.assertNotEqual(git(repo, "show-ref", "--verify", "--quiet",
                                    f"refs/heads/{cache}", check=False).returncode, 0)
            for tag in tags:
                self.assertEqual(git(repo, "rev-parse", f"refs/tags/{tag}").stdout.strip(), commit)
