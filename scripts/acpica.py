#!/usr/bin/env python3
"""Resolve one stable ACPICA source release and provision a matched tool pair."""

import argparse
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

UPSTREAM = "open-acpica/acpica"
API = f"https://api.github.com/repos/{UPSTREAM}"
TOOLS = ("iasl", "acpiexec")
YFLAGS = "-y -Werror -Wno-yacc"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch(url):
    headers = {"User-Agent": "orion-acpica"}
    if url.startswith(API + "/") and os.environ.get("ACPICA_API_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["ACPICA_API_TOKEN"]
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
                return response.read()
        except (OSError, urllib.error.URLError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def source_url(version):
    return f"https://github.com/{UPSTREAM}/releases/download/{version}/acpica-unix-{version}.tar.gz"


def version_check(version):
    if not re.fullmatch(r"[0-9]{8}", version):
        raise ValueError(f"invalid ACPICA release {version!r}")
    datetime.datetime.strptime(version, "%Y%m%d")


def identity():
    explicit = os.getenv("ACPICA_IDENTITY", "")
    requested = os.getenv("ACPICA_VERSION", "")
    if requested:
        version_check(requested)
    if explicit:
        version, revision, sha = explicit.split(":")
    else:
        endpoint = f"tags/{requested}" if requested else "latest"
        release = json.loads(fetch(f"{API}/releases/{endpoint}"))
        version = release["tag_name"]
        version_check(version)
        if release["prerelease"] is not False or release["draft"] is not False:
            raise ValueError("expected a published stable release")
        asset, = [a for a in release["assets"] if a["browser_download_url"] == source_url(version)]
        if not str(asset.get("digest")).startswith("sha256:"):
            raise ValueError("missing upstream SHA-256, provide an independently verified ACPICA_IDENTITY")
        sha = asset["digest"][7:]
        revision = json.loads(fetch(f"{API}/commits/refs/tags/{version}"))["sha"]
    version_check(version)
    if ((requested and requested != version) or not re.fullmatch("[0-9a-f]{40}", revision)
            or not re.fullmatch("[0-9a-f]{64}", sha)):
        raise ValueError("inconsistent ACPICA release, source commit or digest")
    return f"{version}:{revision}:{sha}"


def checked_archive(root, pin):
    version, _, sha = pin.split(":")
    root.mkdir(parents=True, exist_ok=True)
    archive = root / (sha + ".tar.gz")
    path = os.getenv("ACPICA_ARCHIVE")
    if path or not archive.exists():
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as f:
            tmp = Path(f.name)
        try:
            tmp.write_bytes(Path(path).read_bytes() if path else fetch(source_url(version)))
            if digest(tmp) != sha:
                raise ValueError("wrong ACPICA source archive SHA-256")
            tmp.replace(archive)
        finally:
            tmp.unlink(missing_ok=True)
    if digest(archive) != sha:
        raise ValueError(f"corrupt ACPICA cache {archive}")
    return archive


def verify(tool, version):
    out = subprocess.check_output([tool, "-v"], stderr=subprocess.STDOUT, text=True)
    match = re.search(r"\bversion (\d+)\b", out)
    if not match or match[1] != version:
        raise ValueError(f"{tool} requires {version}, got {out.strip()}")


def unpack(archive, workspace, version):
    # Bookworm's Python 3.11.2 lacks tarfile.data_filter. Unix releases
    # need only directories and regular files under one versioned root.
    root = f"acpica-unix-{version}"
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            path = Path(member.name)
            if (not path.parts or path.parts[0] != root or ".." in path.parts
                    or not (member.isdir() or member.isfile())):
                raise ValueError(f"unexpected ACPICA archive member {member.name!r}")
            dest = workspace / path
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out)
            if member.mode & 0o111:
                dest.chmod(0o755)


def provision(root, pin):
    version = pin.split(":")[0]
    env = {k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR") if k in os.environ}
    env["LC_ALL"] = "C"
    config = dict(source=pin, recipe=digest(Path(__file__)), system=platform.system(),
                  arch=platform.machine(), libc=platform.libc_ver(), yflags=YFLAGS)
    for tool in ("gcc", "make", "bison", "flex"):
        config[tool] = subprocess.check_output([tool, "--version"], text=True, env=env).splitlines()[0]
    key = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    dest = root / version / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (dest.parent / (key + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not dest.exists():
            archive = checked_archive(root, pin)
            with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
                workspace = Path(folder)
                unpack(archive, workspace, version)
                build = workspace / f"acpica-unix-{version}/generate/unix"
                subprocess.run(["make", "-C", build, "-j4", *TOOLS, "YFLAGS=" + YFLAGS, "NOWERROR=FALSE"],
                               stdout=sys.stderr, env=env, check=True)
                stage = workspace / "install"
                stage.mkdir()
                for tool in TOOLS:
                    shutil.copy2(build / "bin" / tool, stage / tool)
                    verify(stage / tool, version)
                (stage / "tools.json").write_text(json.dumps({t: digest(stage / t) for t in TOOLS}))
                stage.rename(dest)
        if json.loads((dest / "tools.json").read_text()) != {t: digest(dest / t) for t in TOOLS}:
            raise ValueError(f"damaged ACPICA tools in {dest}")
        for tool in TOOLS:
            verify(dest / tool, version)
    return dest / "iasl"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--resolve", action="store_true")
    modes.add_argument("--prepare", type=Path, metavar="CACHE")
    modes.add_argument("--print-path", action="store_true")
    args = parser.parse_args()
    pin = identity()
    if args.prepare:
        checked_archive(args.prepare, pin)
    if args.print_path:
        root = Path(os.getenv("EDK2_CIX_ACPICA_CACHE_ROOT", Path(__file__).resolve().parents[1] / "build-cache/acpica"))
        print(provision(root.resolve(), pin))
    else:
        print(pin)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, tarfile.TarError) as error:
        sys.exit(f"ACPICA: {error}")
