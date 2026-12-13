#!/usr/bin/env python3
"""Atomically publish a build metadata commit and its pending source refs."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import time
from datetime import datetime
from functools import cache
from pathlib import Path

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reconstruction_common import (
    EDK2_REFS_MANIFEST,
    ReconstructionError,
    configured_remote_url,
    format_duration,
    git,
    load_ref_records,
    main_wrapper,
    records_from_manifest,
    repo_root,
    truthy,
)


HELP = """publish-source-update

Optional variables:
  SOURCE_REFS=<ref[,ref...]>
      Additional source branches or tags to validate for publication. Pending
      refs are inferred from the checked-out metadata and the remote, so this
      variable is normally unnecessary.
  REMOTE=<name>  Git remote to update. Default: origin.
  WRITE=0|1      Execute the atomic push. Without WRITE=1, use git push --dry-run.
  FORCE=0|1      With FORCE=1, skip the Orion destination commit identity check.
  V=0|1          Print delegated Git operations.

The checked-out build branch must be clean, contain object/tree metadata matching
every pending source ref, and be either ahead of or identical to the remote
build branch. The identical case safely resumes a publication whose metadata
commit reached the remote before its source refs. Existing immutable source refs
may not move, except explicitly recorded descendant corrections to Unofficial
release checkpoints and descendant updates to explicitly mutable Unofficial components.
Mutable Unofficial tips, compatibility refs, and compatibility
tags use an exact force-with-lease expectation. Git receives the build branch
and every inferred pending ref in one --atomic push. Obsolete correction branches
stop publication; source-ref deletion requires an explicit migration.

For the Orion GitHub HTTPS destination (with or without the orion-unofficial
URL username), verified TianoCore release inputs retain upstream attribution.
Every other newly published commit must have both author and committer
email attributed to orion-unofficial. Accepted emails are
orion-unofficial@protonmail.com and the account's GitHub noreply forms. FORCE=1
skips only this identity check; all other publication safeguards still apply.
"""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, epilog=HELP
    )
    p.add_argument("--source-refs", default=os.environ.get("SOURCE_REFS", ""))
    p.add_argument("--remote", default=os.environ.get("REMOTE", "origin"))
    p.add_argument("--write", default=os.environ.get("WRITE", "0"))
    p.add_argument("--force", default=os.environ.get("FORCE", "0"))
    p.add_argument("--v", default=os.environ.get("V", "0"))
    return p


def canonical_ref(value: str) -> str:
    ref = value.strip()
    if ref.startswith("source/"):
        ref = f"refs/heads/{ref}"
    if not ref.startswith(("refs/heads/source/", "refs/tags/source/")):
        raise ReconstructionError(f"not a source branch or tag: {value}")
    if ref.startswith(("refs/heads/source/cache/", "refs/heads/source/component/")) or "/corrections/" in ref:
        raise ReconstructionError(f"generated or obsolete source ref cannot be published: {value}")
    return ref


def metadata_ref(ref: str) -> str:
    if ref.startswith("refs/heads/"):
        return ref.removeprefix("refs/heads/")
    prefix = "refs/tags/source/unofficial/edk2/stable-"
    if ref.startswith(prefix):
        return f"source/unofficial/edk2-stable{ref.removeprefix(prefix)}"
    raise ReconstructionError(f"source tag has no metadata mapping: {ref}")


def mutable_ref(ref: str) -> bool:
    short = ref.removeprefix("refs/heads/")
    return (
        ref.startswith("refs/tags/source/unofficial/edk2/stable-")
        or (short.startswith("source/unofficial/") and short.endswith("/current"))
        or short.startswith("source/unofficial/edk2-stable")
    )


def checkpoint_correction(repo: Path, ref: str, old: str, new: str, records: list[dict]) -> bool:
    """Allow only the ancestry-preserving maintenance recorded by integration."""
    short = ref.removeprefix("refs/heads/")
    matches = [record for record in records if record.get("ref") == short]
    if not ref.startswith("refs/heads/source/unofficial/") or len(matches) != 1:
        return False
    record = matches[0]
    base = record.get("maintenance_base_object_id")
    if record.get("type") != "unofficial-release-checkpoint" or not base or record.get("object_id") != new:
        return False
    return all(git(repo, "merge-base", "--is-ancestor", a, b, check=False).returncode == 0
               for a, b in ((base, old), (old, new)))


def component_correction(repo: Path, ref: str, old: str, new: str, records: list[dict]) -> bool:
    """Maintain explicitly mutable components only through descendant updates."""
    matches = [record for record in records if record.get("ref") == ref.removeprefix("refs/heads/")]
    if not ref.startswith("refs/heads/source/unofficial/") or len(matches) != 1:
        return False
    record = matches[0]
    return (record.get("type") == "unofficial-component" and record.get("immutable") is False and
            record.get("object_id") == new and
            git(repo, "merge-base", "--is-ancestor", old, new, check=False).returncode == 0)


def remote_objects(repo: Path, remote: str, refs: list[str]) -> dict[str, str]:
    result = git(repo, "ls-remote", remote, *refs, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise ReconstructionError(f"cannot query {remote}: {detail or 'git ls-remote failed'}")
    return {
        ref: oid
        for line in result.stdout.splitlines()
        if line.strip()
        for oid, ref in [line.split(None, 1)]
        if not ref.endswith("^{}")
    }


def local_commit(repo: Path, ref: str) -> str | None:
    result = git(repo, "--no-replace-objects", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
    return result.stdout.strip() if result.returncode == 0 else None


ORION_PUSH_URLS = {
    "https://orion-unofficial@github.com/orion-unofficial/edk2-cix.git",
    "https://github.com/orion-unofficial/edk2-cix.git",
}
ORION_EMAILS = {
    "orion-unofficial@protonmail.com",
    "orion-unofficial@users.noreply.github.com",
    # Public GitHub account ID from /users/orion-unofficial. Do not accept
    # arbitrary numeric IDs merely because the username suffix matches.
    "275841278+orion-unofficial@users.noreply.github.com",
}


def orion_email(email: str) -> bool:
    """Check committed emails, never display names or mutable Git user config."""
    return email in ORION_EMAILS


# This independent authority is deliberately narrower than the set of source
# manifests. A local source pin or a qualification ref cannot attest its origin.
TIANOCORE_URL = "https://github.com/tianocore/{}.git"
EDK2_INPUT = re.compile(
    r"refs/heads/source/base/(edk2|edk2-platforms|edk2-non-osi)/(edk2-stable[0-9]{6}(?:\.[0-9]+)?)"
)


def raw_git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return git(repo, "--no-replace-objects", *args, check=check,
               env={**os.environ, "GIT_GRAFT_FILE": os.devnull})


def upstream_commit(repo: Path, component: str, ref: str) -> str:
    """Resolve a named public ref, peeling an annotated tag at the upstream."""
    url = TIANOCORE_URL.format(component)
    declared = configured_remote_url(repo, component=component, remote_type="upstream")
    if declared != url or git(repo, "ls-remote", "--get-url", url).stdout.strip() != url:
        raise ReconstructionError(f"{component}: expected canonical TianoCore upstream {url}")
    result = git(repo, "ls-remote", url, ref, ref + "^{}")
    refs = {name: oid for oid, name in (line.split("\t") for line in result.stdout.splitlines())}
    if ref not in refs:
        raise ReconstructionError(f"{component}: missing upstream {ref} on {url}")
    commit = refs.get(ref + "^{}", refs[ref])
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ReconstructionError(f"{component}: malformed upstream object ID for {ref}")
    if raw_git(repo, "cat-file", "-e", commit, check=False).returncode:
        # Pin the advertisement across this fetch. Do not install tracking refs
        # or select a different commit if the branch changes during publication.
        git(repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--refmap=", url, commit)
    if raw_git(repo, "cat-file", "-t", commit).stdout.strip() != "commit":
        raise ReconstructionError(f"{component}: upstream {ref} does not identify a commit")
    return commit


def verified_edk2_inputs(repo: Path, refspecs: list[str]) -> set[str]:
    """Return only independently verified upstream roots in this transaction."""
    pending = {}
    for spec in refspecs:
        oid, dest = spec.split(":", 1)
        match = EDK2_INPUT.fullmatch(dest)
        if oid and match:
            pending[match.groups()] = oid
    if not pending:
        return set()

    records = records_from_manifest(repo, f"config/{EDK2_REFS_MANIFEST}")

    @cache
    def upstream(component: str, ref: str) -> str:
        return upstream_commit(repo, component, ref)

    def check_record(component: str, release: str, oid: str) -> dict:
        ref = f"source/base/{component}/{release}"
        matches = [record for record in records if record["ref"] == ref]
        if len(matches) != 1:
            raise ReconstructionError(f"{ref}: expected one TianoCore release pin")
        record = matches[0]
        tree = raw_git(repo, "rev-parse", f"{oid}^{{tree}}").stdout.strip()
        if (record.get("component") != component or record.get("type") != "base" or
                record.get("immutable") is not True or record.get("object_id") != oid or
                record.get("tree_id") != tree):
            raise ReconstructionError(f"{ref}: immutable upstream pin or tree mismatch")
        return record

    verified = set()
    for (component, release), oid in pending.items():
        tag = f"refs/tags/{release}"
        tagged = upstream("edk2", tag)
        base = check_record("edk2", release, tagged)
        if base.get("upstream_ref") not in (tag, tagged):
            raise ReconstructionError(f"{release}: expected stable tag or its exact commit")
        expected = tagged
        if component != "edk2":
            record = check_record(component, release, oid)
            cutoff = raw_git(repo, "show", "-s", "--format=%cI", tagged).stdout.strip()
            try:
                recorded_time = datetime.fromisoformat(str(record.get("selected_at_or_before")).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ReconstructionError(f"{component}/{release}: invalid selection timestamp") from exc
            if (record.get("upstream_ref") != "refs/heads/master" or
                    recorded_time != datetime.fromisoformat(cutoff.replace("Z", "+00:00"))):
                raise ReconstructionError(f"{component}/{release}: inconsistent upstream master selection")
            head = upstream(component, "refs/heads/master")
            expected = raw_git(repo, "rev-list", "-1", f"--before={cutoff}", head).stdout.strip()
        if oid != expected:
            raise ReconstructionError(f"{component}/{release}: upstream selection {expected} differs from pin {oid}")
        verified.add(oid)
    return verified


def check_publication_identity(repo: Path, remote: str, refspecs: list[str], force: str) -> None:
    if force == "1":
        print("skipping publication commit identity check (FORCE=1)")
        return
    urls = git(repo, "remote", "get-url", "--push", "--all", remote).stdout.splitlines()
    tips = sorted({source for spec in refspecs for source in [spec.split(":", 1)[0]] if source})
    if not tips:
        return  # Ref deletions introduce no commits.
    for url in sorted(set(urls) & ORION_PUSH_URLS):
        if git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true":
            raise ReconstructionError(
                "cannot check publication commit identity in a shallow repository; "
                "fetch complete history or explicitly skip this check with FORCE=1"
            )
        # Qualification uploads can contain authentic upstream authors. Publishing
        # the same commits still requires the normal identity check.
        advertised = {ref: oid for ref, oid in remote_objects(repo, url, []).items()
                      if not ref.startswith("refs/heads/qualification/")}
        # Fetch missing advertised objects without creating local/tracking refs.
        # This also makes the exclusion accurate in a minimised local clone.
        missing = [ref for ref, oid in advertised.items()
                   if git(repo, "cat-file", "-e", oid, check=False).returncode != 0]
        if missing:
            git(repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", url, *missing)
        existing = {commit for oid in set(advertised.values())
                    for commit in [local_commit(repo, oid)] if commit}
        verified = verified_edk2_inputs(repo, refspecs)
        revisions = [*tips, *(f"^{commit}" for commit in sorted(existing | verified))]
        result = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), "log", "--no-use-mailmap", "-z",
             "--format=%H%x00%an%x00%ae%x00%cn%x00%ce", "--stdin"],
            input="\n".join(revisions) + "\n", text=True, capture_output=True, check=False,
            env={**os.environ, "GIT_GRAFT_FILE": os.devnull},
        )
        if result.returncode:
            raise ReconstructionError("cannot check publication commit identity: " + result.stderr.strip())
        fields = result.stdout.split("\0")
        if fields.pop() != "" or len(fields) % 5:
            raise ReconstructionError("cannot check publication commit identity: malformed Git metadata")
        problems = []
        for offset in range(0, len(fields), 5):
            commit, author, author_email, committer, committer_email = fields[offset:offset + 5]
            failures = []
            if not orion_email(author_email):
                failures.append(f"author {author} <{author_email}>")
            if not orion_email(committer_email):
                failures.append(f"committer {committer} <{committer_email}>")
            if failures:
                problems.append(f"{commit}: " + "; ".join(failures))
        if problems:
            raise ReconstructionError(
                f"publication identity/user error: commits being pushed to {url} must have "
                "both author and committer attributed to orion-unofficial:\n"
                + "\n".join(f"  - {problem}" for problem in problems)
                + "\nCorrect the commit identities, or explicitly skip this check with FORCE=1."
            )
        print(f"publication commit identity check passed for {len(fields) // 5} new commit(s) "
              f"after verifying {len(verified)} TianoCore input commit(s)")


def compatibility_tag(ref: str) -> str | None:
    prefix = "refs/heads/source/unofficial/edk2-stable"
    if not ref.startswith(prefix):
        return None
    release = ref.removeprefix(prefix)
    return f"refs/tags/source/unofficial/edk2/stable-{release}" if release else None


def infer_pending_refs(
    repo: Path,
    records: list[dict],
    queried: dict[str, str],
) -> list[str]:
    refs: set[str] = set()
    for record in records:
        source_ref = str(record.get("ref", ""))
        if not source_ref.startswith("source/") or source_ref.startswith(
            ("source/cache/", "source/component/")
        ):
            continue
        ref = f"refs/heads/{source_ref}"
        recorded_object = str(record.get("object_id", ""))
        local = local_commit(repo, ref)
        if local is not None and local != recorded_object:
            raise ReconstructionError(
                f"{ref}: local ref {local} does not match build metadata {recorded_object}; "
                "refresh and commit source metadata before publication"
            )
        if queried.get(ref) != recorded_object:
            if local is None:
                raise ReconstructionError(
                    f"{ref}: remote does not match the build metadata and the local ref is unavailable; "
                    "fetch or reconstruct the source ref before publication"
                )
            refs.add(ref)
        tag = compatibility_tag(ref)
        if tag and queried.get(tag) != recorded_object:
            local_tag = local_commit(repo, tag)
            if local_tag is not None and local_tag != recorded_object:
                raise ReconstructionError(
                    f"{tag}: local tag {local_tag} does not match its compatibility branch "
                    f"{recorded_object}"
                )
            if local_tag is None:
                raise ReconstructionError(
                    f"{tag}: remote does not match the compatibility branch and the local tag is unavailable; "
                    "run `make refresh-source-metadata UPDATE_RELEASE_TAGS=1 WRITE=1` first"
                )
            refs.add(tag)
    return sorted(refs)


def verify_metadata(repo: Path, ref: str, records: list[dict]) -> str:
    recorded_ref = metadata_ref(ref)
    matches = [record for record in records if record.get("ref") == recorded_ref]
    if len(matches) != 1:
        raise ReconstructionError(
            f"{recorded_ref}: expected exactly one expanded config/refs-*.json record, found {len(matches)}"
        )
    commit = git(repo, "rev-parse", f"{ref}^{{commit}}").stdout.strip()
    tree = git(repo, "rev-parse", f"{ref}^{{tree}}").stdout.strip()
    record = matches[0]
    if str(record.get("object_id", "")) != commit or str(record.get("tree_id", "")) != tree:
        raise ReconstructionError(
            f"{recorded_ref}: build metadata does not match the selected ref "
            f"(object {record.get('object_id', '<missing>')} / tree {record.get('tree_id', '<missing>')}; "
            f"local {commit} / {tree})"
        )
    if ref.startswith("refs/tags/"):
        branch = f"refs/heads/{recorded_ref}"
        branch_commit = git(repo, "rev-parse", f"{branch}^{{commit}}").stdout.strip()
        if branch_commit != commit:
            raise ReconstructionError(f"{ref}: tag does not identify its recorded compatibility branch")
    return str(record["manifest"])


def main() -> None:
    started = time.monotonic()
    args = parser().parse_args()
    repo = repo_root(Path(__file__))
    explicit_refs = {
        canonical_ref(item) for item in args.source_refs.split(",") if item.strip()
    }
    if git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip() != "build":
        raise ReconstructionError("publish-source-update must run from the checked-out build branch")
    if git(repo, "status", "--porcelain").stdout.strip():
        raise ReconstructionError("working tree is dirty; commit the build metadata before publication")

    records = load_ref_records(repo)
    published_refs = {
        f"refs/heads/{record['ref']}"
        for record in records
        if str(record.get("ref", "")).startswith("source/")
        and not str(record["ref"]).startswith(("source/cache/", "source/component/"))
    }
    published_refs.update(
        tag
        for ref in tuple(published_refs)
        for tag in [compatibility_tag(ref)]
        if tag
    )
    local_build = git(repo, "rev-parse", "refs/heads/build").stdout.strip()
    queried = remote_objects(
        repo,
        args.remote,
        ["refs/heads/build", *sorted(published_refs | explicit_refs),
         "refs/heads/*/corrections/*"],
    )
    obsolete = [ref for ref in queried if "/corrections/" in ref]
    if obsolete:
        raise ReconstructionError("obsolete remote correction branches require explicit migration: "
                                  + ", ".join(sorted(obsolete)))
    inferred_refs = set(infer_pending_refs(repo, records, queried))
    refs = sorted(explicit_refs | inferred_refs)
    if inferred_refs:
        print(f"inferred {len(inferred_refs)} pending source ref(s) from build metadata")
    remote_build = queried.get("refs/heads/build")
    if not remote_build:
        raise ReconstructionError(f"{args.remote} has no build branch")
    build_pending = remote_build != local_build
    if build_pending:
        fetched = git(repo, "fetch", "--quiet", "--no-tags", args.remote, "refs/heads/build", check=False)
        if fetched.returncode != 0 or subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", "FETCH_HEAD", local_build],
            check=False,
        ).returncode != 0:
            detail = (fetched.stderr or fetched.stdout or "").strip()
            raise ReconstructionError(
                f"cannot fetch remote build: {detail}" if fetched.returncode
                else "local build is not a fast-forward of the remote build branch"
            )
    else:
        print("remote build already contains the selected metadata commit; checking for source refs to resume")

    refspecs: list[str] = []
    leases: list[str] = []
    if build_pending:
        refspecs.append(f"{local_build}:refs/heads/build")
        leases.append(f"--force-with-lease=refs/heads/build:{remote_build}")
    matched_refs = 0
    for ref in refs:
        git(repo, "rev-parse", "--verify", ref)
        verify_metadata(repo, ref, records)
        local_object = git(repo, "rev-parse", ref).stdout.strip()
        remote_object = queried.get(ref)
        if local_object == remote_object:
            matched_refs += 1
            continue
        if (remote_object and not mutable_ref(ref) and
                not checkpoint_correction(repo, ref, remote_object, local_object, records) and
                not component_correction(repo, ref, remote_object, local_object, records)):
            raise ReconstructionError(f"refusing to replace immutable source ref on {args.remote}: {ref}")
        # An empty expectation also protects a new ref against creation races.
        leases.append(f"--force-with-lease={ref}:{remote_object or ''}")
        refspecs.append(f"{local_object}:{ref}")

    if not refspecs:
        print(f"{args.remote} already matches build and all {matched_refs} selected source ref(s)")
        return

    check_publication_identity(repo, args.remote, refspecs, args.force)
    command = ["git", "push", "--atomic", *leases]
    if not truthy(args.write):
        command.append("--dry-run")
    command.extend([args.remote, *refspecs])
    print("publication command: " + shlex.join(command))
    result = subprocess.run(command, cwd=repo, text=True, check=False)
    if result.returncode != 0:
        raise ReconstructionError(f"atomic source publication failed with exit status {result.returncode}")
    action = "published" if truthy(args.write) else "validated dry-run publication for"
    pending_sources = len(refs) - matched_refs
    targets = f"{pending_sources} source ref(s)"
    if build_pending:
        targets = f"build plus {targets}"
    print(f"{action} {targets} in {format_duration(time.monotonic() - started)}")


if __name__ == "__main__":
    main_wrapper(main)
