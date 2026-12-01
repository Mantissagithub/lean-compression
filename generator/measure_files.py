"""Check cut files in a sandbox and keep the ones that make whole-file tasks.

Each file is compiled once as it is, with two additions:
  - the heartbeat count of the whole file: elaboration made synchronous (`Elab.async false`, or
    proofs run on other threads and go uncounted) and the counter read after the imports and at
    the end. The same file gives the same count, run after run.
  - a probe after it that lists every public theorem Lean sees in the file, with its axioms.
A file is kept if it compiles, every theorem `select_files.py` called public is public to Lean,
none it called private is, and every public theorem uses only the standard axioms. Grading checks
the theorems the source states: Lean's list also holds ones it generates from frozen definitions,
some only on demand (`congr_simp` lemmas appear when a `simp` call needs one), so a shorter proof
could legitimately leave them out.

Run: uv run generator/measure_files.py files.jsonl --image IMAGE > file_tasks.jsonl
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lean_compression.lean_text import whole_file_probe  # noqa: E402

_spec = importlib.util.spec_from_file_location("theorem_measure", ROOT / "generator" / "measure.py")
theorem_measure = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(theorem_measure)

STANDARD_AXIOMS = {"propext", "Quot.sound", "Classical.choice"}
HEARTBEATS = re.compile(r"HB_(START|END) (\d+)")
PUBLIC = re.compile(r"^PUBLIC_THM (\S+) AXIOMS \[(.*)\]$", re.MULTILINE)
PRIVATE_THEOREM = re.compile(
    r"^(?:@\[[^\]]*\]\s*)?(?:[a-z]+\s+)*private\s+(?:[a-z]+\s+)*(?:theorem|lemma)\s+([^\s:({\[]+)",
    re.MULTILINE,
)

RUN = """\
tar xzf /root/in.tgz -C /root
cd /root/project
mkdir -p /root/out
ls /root/in/*.lean | xargs -P 4 -I{} sh -c \\
  'f={}; b=$(basename $f .lean); timeout 1800 lake env lean $f > /root/out/$b.out 2>&1; echo $? > /root/out/$b.code'
tar czf /root/out.tgz -C /root out
"""


def judge(row: dict, out: str, code: int) -> tuple[str | None, dict]:
    counts = dict(HEARTBEATS.findall(out))
    lean_public = {
        name: {a.strip() for a in axioms.split(",") if a.strip()}
        for name, axioms in PUBLIC.findall(out)
    }
    private_names = set(PRIVATE_THEOREM.findall(row["file"]))
    if code != 0 or re.search(r"^\S+:\d+:\d+: error", out, re.MULTILINE):
        return "does not compile", {}
    if "START" not in counts or "END" not in counts or not lean_public:
        return "probe did not run", {}
    missing = set(row["public_theorems"]) - set(lean_public)
    if missing:
        return f"not public to lean: {sorted(missing)[:3]}", {}
    leaked = [n for n in lean_public if n.rsplit(".", 1)[-1] in private_names]
    if leaked:
        return f"called private but public to lean: {leaked[:3]}", {}
    odd = {n: sorted(a - STANDARD_AXIOMS) for n, a in lean_public.items() if a - STANDARD_AXIOMS}
    if odd:
        return f"non-standard axioms: {dict(list(odd.items())[:2])}", {}
    heartbeats = (int(counts["END"]) - int(counts["START"])) // 1000
    return None, {"heartbeats": heartbeats}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("files")
    parser.add_argument("--image", required=True)
    args = parser.parse_args()

    rows = [json.loads(line) for line in open(args.files)]
    with tempfile.TemporaryDirectory() as work:
        work = Path(work)
        (work / "in").mkdir()
        for i, row in enumerate(rows):
            (work / "in" / f"f{i:03d}.lean").write_text(whole_file_probe(row["file"]))
        (work / "run.sh").write_text(RUN)
        with tarfile.open(work / "in.tgz", "w:gz") as tar:
            tar.add(work / "in", arcname="in")

        sandbox_id = theorem_measure.sandbox(args.image)
        print(f"sandbox {sandbox_id}", file=sys.stderr)
        try:
            for name in ("in.tgz", "run.sh"):
                subprocess.run(
                    ["prime", "sandbox", "upload", sandbox_id, str(work / name), f"/root/{name}"],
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
        for i, row in enumerate(rows):
            out = (work / "out" / f"f{i:03d}.out").read_text()
            code = int((work / "out" / f"f{i:03d}.code").read_text())
            reason, measured = judge(row, out, code)
            print(
                f"{row['path'][-70:]:70s} {measured.get('heartbeats', '')!s:>8} {reason or 'kept'}",
                file=sys.stderr,
            )
            if reason == "does not compile":
                for line in [ln for ln in out.splitlines() if "error" in ln][:2]:
                    print(f"    {line[:160]}", file=sys.stderr)
            if reason is None:
                kept += 1
                print(json.dumps({**row, **measured, "image": args.image.rsplit("/", 1)[-1]}))
        print(f"kept {kept} of {len(rows)}", file=sys.stderr)


if __name__ == "__main__":
    main()
