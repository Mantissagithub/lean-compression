"""Check candidates in a sandbox and keep the ones that make tasks.

Per candidate, two files are compiled with `lake env lean` (so none of the project's lakefile options,
like Tau Ceti's warnings-as-errors, apply):
  main: the original proof under `#count_heartbeats in`, then `#print axioms` on the theorem's full
        name. It must compile, name the theorem right and use only the standard axioms; its heartbeat
        count is the budget the model's proof is capped against.
  auto: the statement closed by plain automation on a small budget. A theorem it closes has nothing
        to compress, so it is dropped.

Run: uv run generator/measure.py candidates.jsonl --image IMAGE [--keep 50] > tasks.jsonl
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lean_compression.lean_text import heartbeats_file  # noqa: E402

STANDARD_AXIOMS = {"propext", "Quot.sound", "Classical.choice"}
AUTO_TACTIC = "first | grind | simp_all | aesop"
AUTO_HEARTBEATS = 400_000
HEARTBEATS = re.compile(r"Used (\d+) heartbeats")
AXIOMS = re.compile(r"depends on axioms: \[([^\]]*)\]")
NO_AXIOMS = "does not depend on any axioms"
PARSE_ERROR = re.compile(r"error: unexpected (?:token|identifier)")

RUN = """\
cd /root/project
mkdir -p /root/out
ls /root/in/*.lean | xargs -P 4 -I{} sh -c \\
  'f={}; b=$(basename $f .lean); timeout 900 lake env lean $f > /root/out/$b.out 2>&1; echo $? > /root/out/$b.code'
tar czf /root/out.tgz -C /root out
"""


def main_file(c: dict) -> str:
    return heartbeats_file(c["prefix"], c["statement"], c["proof"], c["theorem"])


def auto_file(c: dict) -> str:
    return (
        c["prefix"]
        + f"set_option maxHeartbeats {AUTO_HEARTBEATS} in\n"
        + c["statement"]
        + f":= by\n  {AUTO_TACTIC}\n"
    )


def sandbox(image: str) -> str:
    out = subprocess.run(
        [
            "prime",
            "sandbox",
            "create",
            image,
            "--name",
            "lc-measure",
            "--cpu-cores",
            "8",
            "--memory-gb",
            "32",
            "--disk-size-gb",
            "60",
            "--yes",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    sandbox_id = re.search(r"created sandbox (\w+)", out).group(1)
    while (
        "RUNNING"
        not in subprocess.run(
            ["prime", "sandbox", "get", sandbox_id], capture_output=True, text=True
        ).stdout
    ):
        time.sleep(10)
    return sandbox_id


def judge(c: dict, main_out: str, main_code: int, auto_out: str, auto_code: int) -> dict:
    axioms_line = AXIOMS.search(main_out)
    axioms = (
        {a.strip() for a in axioms_line.group(1).split(",")}
        if axioms_line
        else set()
        if NO_AXIOMS in main_out
        else None
    )
    heartbeats = HEARTBEATS.search(main_out)
    reason = None
    if main_code != 0 or " error:" in main_out or main_out.startswith("error"):
        reason = "original does not compile"
    elif axioms is None:
        reason = "theorem name not found"
    elif not axioms <= STANDARD_AXIOMS:
        reason = f"non-standard axioms {sorted(axioms - STANDARD_AXIOMS)}"
    elif heartbeats is None:
        reason = "no heartbeat count"
    elif auto_code == 0:
        reason = "automation closes it"
    elif PARSE_ERROR.search(auto_out):
        # the automation file itself is broken, so it says nothing about the theorem
        reason = "automation file does not parse"
    errors = [line for line in main_out.splitlines() if "error" in line][:3]
    return {
        "reason": reason,
        "heartbeats": int(heartbeats.group(1)) if heartbeats else None,
        "errors": errors,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("candidates")
    parser.add_argument("--image", required=True)
    parser.add_argument("--keep", type=int, default=50)
    args = parser.parse_args()

    rows = [json.loads(line) for line in open(args.candidates)]
    with tempfile.TemporaryDirectory() as work:
        work = Path(work)
        (work / "in").mkdir()
        for i, c in enumerate(rows):
            (work / "in" / f"c{i:03d}_main.lean").write_text(main_file(c))
            (work / "in" / f"c{i:03d}_auto.lean").write_text(auto_file(c))
        (work / "run.sh").write_text(RUN)
        with tarfile.open(work / "in.tgz", "w:gz") as tar:
            tar.add(work / "in", arcname="in")

        sandbox_id = sandbox(args.image)
        print(f"sandbox {sandbox_id}", file=sys.stderr)
        try:
            for name in ("in.tgz", "run.sh"):
                subprocess.run(
                    ["prime", "sandbox", "upload", sandbox_id, str(work / name), f"/root/{name}"],
                    check=True,
                    capture_output=True,
                )
            subprocess.run(
                [
                    "prime",
                    "sandbox",
                    "run",
                    sandbox_id,
                    "--timeout",
                    "7200",
                    "tar xzf /root/in.tgz -C /root",
                ],
                check=True,
                capture_output=True,
            )
            started = time.monotonic()
            subprocess.run(
                [
                    "prime",
                    "sandbox",
                    "run",
                    sandbox_id,
                    "--timeout",
                    "7200",
                    "bash",
                    "/root/run.sh",
                ],
                check=True,
                capture_output=True,
            )
            print(f"checked in {time.monotonic() - started:.0f}s", file=sys.stderr)
            subprocess.run(
                [
                    "prime",
                    "sandbox",
                    "download",
                    sandbox_id,
                    "/root/out.tgz",
                    str(work / "out.tgz"),
                ],
                check=True,
                capture_output=True,
            )
        finally:
            subprocess.run(["prime", "sandbox", "delete", sandbox_id, "--yes"], capture_output=True)
        with tarfile.open(work / "out.tgz") as tar:
            tar.extractall(work, filter="data")

        kept = 0
        for i, c in enumerate(rows):

            def read(kind: str, ext: str) -> str:
                return (work / "out" / f"c{i:03d}_{kind}.{ext}").read_text()

            verdict = judge(
                c,
                read("main", "out"),
                int(read("main", "code")),
                read("auto", "out"),
                int(read("auto", "code")),
            )
            print(
                f"{c['theorem'][:70]:70s} {verdict['heartbeats']!s:>8} "
                f"{verdict['reason'] or 'kept'}",
                file=sys.stderr,
            )
            for error in (
                verdict["errors"] if verdict["reason"] == "original does not compile" else []
            ):
                print(f"    {error[:160]}", file=sys.stderr)
            if verdict["reason"] is None and kept < args.keep:
                kept += 1
                print(
                    json.dumps(
                        {
                            **c,
                            "heartbeats": verdict["heartbeats"],
                            "image": args.image.rsplit("/", 1)[-1],
                        }
                    )
                )
        print(f"kept {kept} of {len(rows)}", file=sys.stderr)


if __name__ == "__main__":
    main()
