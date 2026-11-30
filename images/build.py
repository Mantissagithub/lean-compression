"""Build a sandbox image for one Lean project at a pinned commit.

The image holds the project's checkout in /root/project with its toolchain, its Mathlib cache and the
given modules built, plus bubblewrap, which `lake comparator` (Lean >= 4.35) sandboxes the solution
with. The original proofs go to the model anyway, so the project's sources stay in the image.

A big project (Tau Ceti is 51k files) can't be built whole, so only the given modules, and what they
import, are built. For Tau Ceti they are downloaded from its public cache rather than compiled.

Builds run on Prime's builders and are asynchronous: this starts the build, then polls.

Run: uv run images/build.py --repo URL --rev SHA --module M [--module M ...] [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
import time
from pathlib import Path

IMAGE_NAME = "lean-compression"
POLL_S = 20

BASE_IMAGE = "ubuntu:24.04@sha256:fe81560990fae86dc4743202b2cb4d3df98d0bcf949173cecef15ce1127ef852"
# elan's release binary, checked against its sha256 rather than piping a script from master
ELAN_URL = "https://github.com/leanprover/elan/releases/download/v4.2.4/elan-x86_64-unknown-linux-gnu.tar.gz"
ELAN_SHA256 = "42b94d4244e8353142c456ec0e4ca6528fd898a6c604d4059f494e706e431f63"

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


def image_tag(repo: str, rev: str, modules: list[str]) -> str:
    name = repo.rstrip("/").removesuffix(".git").rsplit("/", 1)[-1].lower()
    built = hashlib.sha256(",".join(sorted(modules)).encode()).hexdigest()[:10]
    return f"{name}-{rev[:10]}-{built}"


def dockerfile(repo: str, rev: str, modules: list[str]) -> str:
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

    tag = image_tag(args.repo, args.rev, args.modules)
    text = dockerfile(args.repo, args.rev, args.modules)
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
