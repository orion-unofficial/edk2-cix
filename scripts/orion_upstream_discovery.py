"""Observe public Orion firmware releases without changing production inputs."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
import json
import os
from pathlib import Path
import re
from typing import Any
import urllib.parse
import urllib.request

from reconstruction_common import ReconstructionError, configured_remote_url


OID = re.compile(r"[0-9a-f]{40}")
QUARTERLY = re.compile(
    r"(?:Milestone: )?(?:CIX )?P1(?: BIOS)? (?:(?P<ga>GA) )?"
    r"(?P<year>20\d\d)Q(?P<quarter>[1-4])(?: RC(?P<rc>\d+(?:\.\d+)*))?"
    r"(?P<community> \[COMMUNITY\])? RELEASE"
)
COMMUNITY = re.compile(r"CIX P1 BIOS Community V(?P<version>\d+(?:\.\d+)*) base on O6 Ecosystem Board")
CIX_PUBLICATION = re.compile(r"(?:Milestone: )?(?:CIX )?P1(?: BIOS)?\b.*\b(?:release|community)\b", re.I)


def release_rank(subject: str) -> tuple[int, ...] | None:
    community = COMMUNITY.fullmatch(subject)
    if community:
        return (0, *map(int, community["version"].split(".")))
    release = QUARTERLY.fullmatch(subject)
    if release is None or (release["rc"] and (release["ga"] or release["community"])):
        return None
    stage = 0 if release["rc"] else 1 if release["community"] else 3 if release["ga"] else 2
    return (1, int(release["year"]), int(release["quarter"]), stage,
            *map(int, (release["rc"] or "0").split(".")))


@lru_cache(maxsize=None)
def github_json(repo: Path, remote: str, endpoint: str) -> Any:
    url = configured_remote_url(repo, remote_key=remote)
    source = urllib.parse.urlsplit(url)
    path = source.path.strip("/").removesuffix(".git")
    if source.scheme != "https" or source.netloc != "github.com" or not re.fullmatch(r"[-.\w]+/[-.\w]+", path):
        raise ReconstructionError(f"{remote} does not identify a GitHub repository")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "orion-upstream-versions"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"https://api.github.com/repos/{path}/{endpoint}", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except (OSError, ValueError) as exc:
        raise ReconstructionError(f"{remote} {endpoint}: {exc}") from exc


def github_commit(entry: Any, remote: str) -> tuple[str, str]:
    try:
        oid = entry["sha"]
        subject = entry["commit"]["message"].split("\n", 1)[0]
        if OID.fullmatch(oid) and subject:
            return oid, subject
    except (KeyError, TypeError, AttributeError):
        pass
    raise ReconstructionError(f"{remote}: invalid GitHub commit entry")


def github_history(repo: Path, remote: str, ref: str) -> list[tuple[str, str]]:
    query = urllib.parse.urlencode({"sha": ref.removeprefix("refs/heads/"), "per_page": 100})
    entries = github_json(repo, remote, f"commits?{query}")
    if not isinstance(entries, list) or not entries:
        raise ReconstructionError(f"{remote} {ref}: branch history is missing or empty")
    history = [github_commit(entry, remote) for entry in entries]
    if len(history) != len({oid for oid, _subject in history}):
        raise ReconstructionError(f"{remote} {ref}: duplicate commit identities in history")
    return history


def github_tree(repo: Path, remote: str, oid: str) -> dict[str, tuple[str, str]]:
    if not OID.fullmatch(oid):
        raise ReconstructionError(f"{remote}: invalid tree selector {oid!r}")
    response = github_json(repo, remote, f"git/trees/{oid}?recursive=1")
    if not isinstance(response, dict) or response.get("truncated") is not False:
        raise ReconstructionError(f"{remote} {oid}: missing or truncated tree response")
    try:
        tree = {entry["path"]: (entry["mode"], entry["sha"]) for entry in response["tree"]}
        if len(tree) == len(response["tree"]):
            return tree
    except (KeyError, TypeError):
        pass
    raise ReconstructionError(f"{remote} {oid}: invalid or duplicate tree entries")


def gitlinks(repo: Path, remote: str, oid: str, paths: dict[str, str]) -> dict[str, str]:
    tree = github_tree(repo, remote, oid)
    links = {}
    for component, path in paths.items():
        mode, target = tree.get(path, ("", ""))
        if mode != "160000" or not OID.fullmatch(target):
            raise ReconstructionError(f"{remote} {oid}: missing or invalid {component} gitlink at {path}")
        links[component] = target
    return links


def select_publication(
    history: list[tuple[str, str]], known: dict[str, str],
) -> tuple[str, str, str, str]:
    anchor_oid, anchor_label = known["object_id"], known["subject"]
    head_oid, head_label = history[0]
    context = f"branch head {head_label} ({head_oid})"
    anchor_rank = release_rank(anchor_label)
    if anchor_rank is None:
        raise ReconstructionError(f"unsupported monitored release marker {anchor_label!r}")
    same_label = [oid for oid, subject in history if release_rank(subject) == anchor_rank]
    if any(oid != anchor_oid for oid in same_label):
        return "changed", head_oid, head_label, f"{anchor_label} moved from {anchor_oid} to {', '.join(same_label)}; {context}"
    if (anchor_oid, anchor_label) not in history:
        return "history-unverified", head_oid, head_label, (
            f"observed marker {anchor_label} ({anchor_oid}) is absent in the last {len(history)} commits; "
            f"history may be detached, rewritten or beyond the scan window; {context}"
        )

    before_anchor = history[:history.index((anchor_oid, anchor_label))]
    candidates = [(release_rank(subject), oid, subject) for oid, subject in before_anchor]
    unknown = [(oid, subject) for rank, oid, subject in candidates if rank is None and CIX_PUBLICATION.match(subject)]
    if unknown:
        oid, subject = unknown[0]
        return "unknown-release", oid, subject, f"unrecognised CIX publication marker {subject!r}; {context}"
    releases = [(rank, oid, subject) for rank, oid, subject in candidates if rank is not None]
    if releases:
        _best_rank, oid, subject = max(releases)
        repeated = any(count > 1 for count in Counter(rank for rank, _, _ in releases).values())
        if min(rank for rank, _, _ in releases) <= anchor_rank or repeated:
            return "changed", oid, subject, f"multiple or out-of-order CIX release markers relative to {anchor_label}; {context}"
        return "new-release", oid, subject, context
    detail = context if before_anchor else "release marker is the advertised branch head"
    return "published-rc", anchor_oid, anchor_label, detail


def cix_publication(repo: Path, config: dict, production: str) -> tuple[str, str, str]:
    remote, ref = config["remote"], config["ref"]
    history = github_history(repo, remote, ref)
    status, oid, subject, detail = select_publication(history, config["observed_release"])
    label = f"{subject} ({oid})"
    if status not in {"published-rc", "new-release"}:
        return status, label, detail

    components = config.get("components", {})
    links = gitlinks(repo, remote, oid, {key: key for key in components}) if components else {}
    observations = [f"{production} remains the recorded production baseline", detail]
    observed = status == "published-rc"
    if previous := config.get("previous_release"):
        previous_entry = (previous["object_id"], previous["subject"])
        if previous_entry not in history:
            return "history-unverified", label, f"previous publication {previous_entry[1]} ({previous_entry[0]}) is absent"
        observations.append(f"prior publication {previous_entry[1]} ({previous_entry[0]})")
    for key, value in components.items():
        target = links[key]
        if oid == config["observed_release"]["object_id"] and target != value["object_id"]:
            return "changed", label, f"{key} marker gitlink is {target}; expected {value['object_id']}"
        entries = github_history(repo, value["remote"], ref)
        target_entry = next((entry for entry in entries if entry[0] == target), None)
        if target_entry is None:
            return "history-unverified", label, f"{key} gitlink {target} is absent from its advertised branch history"
        head_oid, head_label = entries[0]
        if observed and (value["previous"], "CIX P1 2026Q2 RC4 RELEASE") not in entries:
            return "history-unverified", label, f"{key} Q2 RC4 {value['previous']} is absent from its advertised branch history"
        if observed and target == value["previous"]:
            comparison = "unchanged from Q2 RC4"
        elif observed:
            comparison = f"Q2 RC4 was {value['previous']}"
        else:
            comparison = "matches prior observed gitlink" if target == value["object_id"] else "changed since prior observed gitlink"
        observations.append(f"{key} {target} ({target_entry[1]}; {comparison})")
        if head_oid != target:
            observations.append(f"{key} branch head {head_oid} ({head_label}) differs from the bundle gitlink")
            if status == "published-rc":
                status = "component-drift"
    return status, label, "; ".join(observations)


def odp_adoption(repo: Path, config: dict) -> tuple[str, str, str]:
    remote = config["remote"]
    history = github_history(repo, remote, config["ref"])
    head, subject = history[0]
    pull = github_json(repo, remote, f"pulls/{config['pull_request']}")
    if not isinstance(pull, dict) or pull.get("merged") is not True:
        return "adoption-unverified", head, f"PR #{config['pull_request']} is not verified as merged"
    merge = pull.get("merge_commit_sha")
    if merge != config["merge_commit"] or merge not in {oid for oid, _subject in history}:
        return "history-unverified", head, f"PR #{config['pull_request']} merge {merge} is absent or differs from the observed merge"
    paths = config["components"]
    adopted = gitlinks(repo, remote, merge, paths)
    if adopted != config["adopted_components"]:
        return "changed", head, f"PR #{config['pull_request']} gitlinks differ from the observed adoption: {adopted}"
    current = gitlinks(repo, remote, head, paths)
    bios_remote = config["bios_remote"]
    bios_history = github_history(repo, bios_remote, config["bios_ref"])
    state, bios_oid, bios_subject, detail = select_publication(bios_history, config["bios_observed_release"])
    if state not in {"published-rc", "new-release"}:
        return "adoption-unverified", head, f"CIX release cannot be resolved: {detail}"
    bios = gitlinks(repo, bios_remote, bios_oid, {key: key for key in paths})
    if state == "published-rc" and bios != adopted:
        return "changed", head, f"observed CIX marker {bios_oid} no longer matches the verified adoption gitlinks"
    links = ", ".join(f"{key}={target}" for key, target in current.items())
    if current != bios:
        return "adoption-drift", head, f"ODP main ({subject}) differs from {bios_subject} ({bios_oid}); {links}"
    return "adopted", head, (
        f"ODP main matches {bios_subject} ({bios_oid}); PR #{config['pull_request']} merged at {merge}; {links}"
    )


def radxa_board_files(board: str) -> tuple[str, str]:
    path = f"Platform/Radxa/Orion/{board}/{board}"
    return f"{path}.dsc", f"{path}.fdf"


def radxa_supports_board(repo: Path, remote: str, platforms: str, oid: str, board: str) -> bool:
    links = gitlinks(repo, remote, oid, {"platforms": "src/edk2-platforms"})
    tree = github_tree(repo, platforms, links["platforms"])
    files = radxa_board_files(board)
    present = [name for name in files if name in tree]
    if not present:
        return False
    if len(present) != len(files) or any(tree[name][0] != "100644" for name in present):
        raise ReconstructionError(f"{platforms} {links['platforms']}: incomplete board files for {board}")
    return True
