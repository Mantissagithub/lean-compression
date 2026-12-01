"""Build a sandbox image for one Lean project at a pinned commit.

The image holds the project's checkout in /root/project with its toolchain, its Mathlib cache and the
given modules built, plus bubblewrap, which `lake comparator` (Lean >= 4.35) sandboxes the solution
with. The original proofs go to the model anyway, so the project's sources stay in the image.

It also holds documentation in /root/docs, since the sandbox has no internet: the Lean language
reference at the image's own Lean version, Theorem Proving in Lean 4 and Mathematics in Lean (the
guide to using Mathlib), at pinned commits. Mathlib's and the project's sources, with every
docstring, are in the checkout.

A big project (Tau Ceti is 51k files) can't be built whole, so only the given modules, and what they
import, are built. For Tau Ceti they are downloaded from its public cache rather than compiled.

Builds run on Prime's builders and are asynchronous: this starts the build, then polls.

Run: uv run images/build.py --repo URL --rev SHA --module M [--module M ...] [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

IMAGE_NAME = "lean-compression"
POLL_S = 20

BASE_IMAGE = "ubuntu:24.04@sha256:fe81560990fae86dc4743202b2cb4d3df98d0bcf949173cecef15ce1127ef852"
# elan's release binary, checked against its sha256 rather than piping a script from master
ELAN_URL = "https://github.com/leanprover/elan/releases/download/v4.2.4/elan-x86_64-unknown-linux-gnu.tar.gz"
ELAN_SHA256 = "42b94d4244e8353142c456ec0e4ca6528fd898a6c604d4059f494e706e431f63"

# the books have no per-version tags, so they are pinned to one commit; the reference manual is tagged
# per lean release and is taken at the commit of the image's own toolchain version tag
TPIL_REPO, TPIL_COMMIT = (
    "https://github.com/leanprover/theorem_proving_in_lean4",
    "4e28129fdd58037f8f5857548d5e99fe4fb0cc57",
)
MIL_REPO, MIL_COMMIT = (
    "https://github.com/leanprover-community/mathematics_in_lean",
    "dd6d752fedb14082f557913c2dccb2d4851e5173",
)
REFERENCE_REPO = "https://github.com/leanprover/reference-manual"

DOCS_README = """\
Lean documentation (sources; the prose lives in the .lean / .md files):
  lean-reference/             the Lean language reference, at this image's Lean version ({version})
  theorem-proving-in-lean4/   Theorem Proving in Lean 4
  mathematics-in-lean/        Mathematics in Lean (worked Mathlib examples)
Mathlib's sources, with every definition's and lemma's docstring: /root/project/.lake/packages/mathlib
The project's sources: /root/project. Lean core: the toolchain under /root/.elan/toolchains.
Search with rg (ripgrep) or grep.
"""

# the toolchain check fails the build on a project older than `lake comparator`
DOCKERFILE = """\
FROM {base_image}
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \\
    curl git ca-certificates ripgrep bubblewrap gcc libc6-dev
RUN curl -sSfL {elan_url} -o /tmp/elan.tar.gz \\
    && echo "{elan_sha256}  /tmp/elan.tar.gz" | sha256sum -c - \\
    && tar xzf /tmp/elan.tar.gz -C /tmp && /tmp/elan-init -y --default-toolchain none \\
    && rm /tmp/elan.tar.gz /tmp/elan-init
ENV PATH=/root/.elan/bin:$PATH
WORKDIR /root/project
RUN git init -q . && git remote add origin {repo} && git fetch -q --depth 1 origin {rev} \\
    && git checkout -q FETCH_HEAD
RUN lake comparator --help > /dev/null
RUN lake exe cache get
{project_cache}RUN lake build {modules}
WORKDIR /root/docs
RUN git init -q lean-reference && cd lean-reference && git fetch -q --depth 1 {reference_repo} \\
    {reference_commit} && git checkout -q FETCH_HEAD && rm -rf .git
RUN git init -q theorem-proving-in-lean4 && cd theorem-proving-in-lean4 \\
    && git fetch -q --depth 1 {tpil_repo} {tpil_commit} && git checkout -q FETCH_HEAD && rm -rf .git
RUN git init -q mathematics-in-lean && cd mathematics-in-lean \\
    && git fetch -q --depth 1 {mil_repo} {mil_commit} && git checkout -q FETCH_HEAD && rm -rf .git
COPY README.txt /root/docs/README.txt
RUN test -d lean-reference && test -d theorem-proving-in-lean4 && test -d mathematics-in-lean
WORKDIR /root/project
"""

# tau ceti's outputs live in its own public lake cache. as the root package here, lake fetches them
# with --repo; --mappings-only fetches just the index, and `lake build` then downloads only the
# modules it needs. a failed fetch fails the image: the fallback is compiling for hours
TAUCETI_CACHE = """\
[cache]
defaultService = "tauceti-public"

[[cache.service]]
name = "tauceti-public"
kind = "s3"
artifactEndpoint = "https://cache.taucetiproject.org/artifacts"
revisionEndpoint = "https://cache.taucetiproject.org/revisions"
"""
TAUCETI_DOCKERFILE = """\
COPY tauceti-cache.toml /root/tauceti-cache.toml
ENV LAKE_CONFIG=/root/tauceti-cache.toml LAKE_CACHE_DIR=/root/project/.lake/cache LAKE_ARTIFACT_CACHE=true
RUN for attempt in 1 2 3; do lake cache get --service tauceti-public --repo TauCetiProject/TauCeti \\
      --rev {rev} --mappings-only && exit 0; sleep 60; done; exit 1
"""


def image_tag(repo: str, rev: str, text: str) -> str:
    """named for the project and commit, hashed over the whole Dockerfile: any change to what goes
    in the image (modules, docs, tools) is a new tag, never a stale image under an old one."""
    name = repo.rstrip("/").removesuffix(".git").rsplit("/", 1)[-1].lower()
    return f"{name}-{rev[:10]}-{hashlib.sha256(text.encode()).hexdigest()[:10]}"


def lean_version(repo: str, rev: str) -> str:
    """the project's lean version at this commit (v4.37.0-rc1), from its lean-toolchain."""
    path = repo.rstrip("/").removesuffix(".git").removeprefix("https://github.com/")
    url = f"https://raw.githubusercontent.com/{path}/{rev}/lean-toolchain"
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read().decode().strip().split(":")[-1]


def reference_commit(version: str) -> str:
    """the commit the reference manual's tag for this lean version points at. a patch release
    (v4.34.1) the manual never tagged reads the manual of its minor version (v4.34.0)."""
    candidates = [version]
    if patch := re.fullmatch(r"(v\d+\.\d+)\.[1-9]\d*", version):
        candidates.append(f"{patch.group(1)}.0")
    listing = subprocess.run(
        ["git", "ls-remote", "--tags", REFERENCE_REPO], check=True, capture_output=True, text=True
    ).stdout
    refs = dict(reversed(line.split("\t")) for line in listing.splitlines())
    for tag in candidates:
        # an annotated tag's own sha is the tag object; the peeled ^{} entry is the commit
        if commit := refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}"):
            return commit
    raise SystemExit(f"reference manual has no tag {' or '.join(candidates)}")


def dockerfile(repo: str, rev: str, modules: list[str], reference: str) -> str:
    project_cache = ""
    if repo.rstrip("/").removesuffix(".git").endswith("TauCetiProject/TauCeti"):
        project_cache = TAUCETI_DOCKERFILE.format(rev=rev)
    return DOCKERFILE.format(
        base_image=BASE_IMAGE,
        elan_url=ELAN_URL,
        elan_sha256=ELAN_SHA256,
        repo=repo,
        rev=rev,
        project_cache=project_cache,
        modules=" ".join(modules),
        reference_repo=REFERENCE_REPO,
        reference_commit=reference,
        tpil_repo=TPIL_REPO,
        tpil_commit=TPIL_COMMIT,
        mil_repo=MIL_REPO,
        mil_commit=MIL_COMMIT,
    )


def vm_status(tag: str) -> str | None:
    """status of the VM artifact for this tag, or None if it has never been pushed."""
    listing = subprocess.run(
        ["prime", "images", "list", "--plain", "--output", "json"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    for image in json.loads(listing)["data"]:
        if (
            image["artifactType"] == "VM_SANDBOX"
            and image["imageName"] == IMAGE_NAME
            and image["imageTag"] == tag
        ):
            return image["status"]
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--rev", required=True, help="a full commit sha")
    parser.add_argument("--module", action="append", required=True, dest="modules")
    parser.add_argument(
        "--dry-run", action="store_true", help="print the Dockerfile, build nothing"
    )
    args = parser.parse_args()

    version = lean_version(args.repo, args.rev)
    text = dockerfile(args.repo, args.rev, args.modules, reference_commit(version))
    tag = image_tag(args.repo, args.rev, text)
    if args.dry_run:
        print(f"{IMAGE_NAME}:{tag}\n\n{text}")
        return
    status = vm_status(tag)
    print(f"{IMAGE_NAME}:{tag} {status or 'missing'}")
    if status in ("BUILDING", "COMPLETED"):
        return

    started = time.monotonic()
    with tempfile.TemporaryDirectory() as context:
        (Path(context) / "Dockerfile").write_text(text)
        (Path(context) / "tauceti-cache.toml").write_text(TAUCETI_CACHE)
        (Path(context) / "README.txt").write_text(DOCS_README.format(version=version))
        subprocess.run(
            [
                "prime",
                "images",
                "push",
                f"{IMAGE_NAME}:{tag}",
                "--context",
                context,
                "--dockerfile",
                str(Path(context) / "Dockerfile"),
                "--public",
                "--plain",
            ],
            check=True,
            capture_output=True,
        )
    while (status := vm_status(tag)) == "BUILDING" or status is None:
        time.sleep(POLL_S)
    print(f"{IMAGE_NAME}:{tag} {status} after {time.monotonic() - started:.0f}s")


if __name__ == "__main__":
    main()
