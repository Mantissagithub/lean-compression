"""Pick candidate theorems from a Lean project at a pinned commit.

A task's file is the original file up to the end of the theorem: every import, `variable`, `open`,
notation and earlier declaration stays exactly as it was, so the theorem means what it meant. Lean
accepts a file that ends inside a namespace or section, so nothing after the theorem is needed.

Candidates are tactic proofs of 10 to 80 lines (enough to compress, short enough to read), at most
one per file. `measure.py` then compiles them in a sandbox and drops what doesn't fit.

Run: uv run generator/select.py --rev SHA [--count 80] [--seed 0] > candidates.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lean_compression.lean_text import normalized_length, strip_comments  # noqa: E402

REPO = "TauCetiProject/TauCeti"
MIN_LINES, MAX_LINES = 10, 80

DECL = re.compile(r"^(?:@\[[^\]]*\]\s*)?(?:protected\s+)?(theorem|lemma)\s+([^\s:({\[]+)")
NAMESPACE = re.compile(r"^namespace\s+(\S+)")
SECTION = re.compile(r"^(?:@\[[^\]]*\]\s*)?(?:public\s+|noncomputable\s+)*section\b")
END = re.compile(r"^end(?:\s+(\S+))?\s*$")
# proofs these would make hard to cut out or to splice back
AWKWARD = re.compile(r"\b(where|termination_by|decreasing_by)\b")


def lean_files(rev: str) -> list[str]:
    tree = subprocess.run(
        ["gh", "api", f"repos/{REPO}/git/trees/{rev}?recursive=1", "-q", ".tree[].path"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    return sorted(p for p in tree if p.startswith("TauCeti/") and p.endswith(".lean"))


def fetch(rev: str, path: str) -> str:
    url = f"https://raw.githubusercontent.com/{REPO}/{rev}/{path}"
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read().decode()


def split_statement(decl: str) -> tuple[str, str] | None:
    """the declaration cut at the `:=` that ends its statement (the first one outside brackets)."""
    depth = 0
    for i, char in enumerate(decl):
        if char in "([{⟨":
            depth += 1
        elif char in ")]}⟩":
            depth -= 1
        elif depth == 0 and decl.startswith(":=", i):
            return decl[:i], decl[i + 2 :]
    return None


def scope_names(lines: list[str]) -> list[str]:
    """the namespaces open after these lines (sections push a blank so `end` pops the right one)."""
    stack: list[str] = []
    for line in lines:
        if m := NAMESPACE.match(line):
            stack.extend(m.group(1).split("."))
        elif SECTION.match(line):
            stack.append("")
        elif m := END.match(line):
            closing = m.group(1).split(".") if m.group(1) else [""]
            del stack[len(stack) - len(closing) :]
    return [name for name in stack if name]


def in_comment(lines: list[str]) -> list[bool]:
    """for each line, whether it starts inside a `/- ... -/` comment or docstring (a docstring line
    can begin with the word `theorem`)."""
    inside = []
    depth = 0
    for line in lines:
        inside.append(depth > 0)
        depth += line.count("/-") - line.count("-/")
        depth = max(depth, 0)
    return inside


def declaration_start(lines: list[str], i: int) -> int:
    """the first line of the declaration at line i, with what attaches to it: its docstring,
    attributes (one line or several), `--` comments and `set_option`/`omit`/`include ... in`
    lines. a command put before the theorem has to go above all of them (a docstring must sit
    right on its declaration)."""
    start = i
    while start > 0:
        above = lines[start - 1].rstrip()
        if above.startswith(("@[", "--")) or re.match(
            r"(?:set_option|omit|include)\s.*\sin$", above
        ):
            start -= 1
        elif above.endswith("-/"):
            # the docstring's last line: back to its `/--` (a docstring may hold blank lines)
            first = start - 1
            while first >= 0 and not lines[first].lstrip().startswith("/-"):
                first -= 1
            if first < 0 or not lines[first].lstrip().startswith("/--"):
                return start
            start = first
        elif above.endswith("]"):
            # an attribute's last line: back to its `@[` (an attribute holds no blank line)
            first = start - 1
            while first >= 0 and lines[first].strip() and not lines[first].startswith("@["):
                first -= 1
            if first < 0 or not lines[first].startswith("@["):
                return start
            start = first
        else:
            return start
    return start


def candidates(path: str, text: str) -> list[dict]:
    lines = text.splitlines()
    commented = in_comment(lines)
    found = []
    for i, line in enumerate(lines):
        if commented[i] or not (m := DECL.match(line)):
            continue
        start = declaration_start(lines, i)
        end = i + 1
        while end < len(lines) and (not lines[end].strip() or lines[end][0].isspace()):
            end += 1
        while not lines[end - 1].strip():
            end -= 1
        decl = "\n".join(lines[start:end])
        split = split_statement(decl)
        if split is None or AWKWARD.search(strip_comments(decl)):
            continue
        statement, proof = split
        if not proof.lstrip().startswith("by"):
            continue
        proof_lines = decl.count("\n") - statement.count("\n")
        if not MIN_LINES <= proof_lines <= MAX_LINES:
            continue
        name = m.group(2)
        full = (
            name.removeprefix("_root_.")
            if name.startswith("_root_.")
            else ".".join([*scope_names(lines[:start]), name])
        )
        found.append(
            {
                "path": path,
                "module": path.removesuffix(".lean").replace("/", "."),
                "theorem": full,
                "prefix": "\n".join(lines[:start]) + "\n",
                "statement": statement,
                "proof": proof,
                "proof_lines": proof_lines,
                "proof_length": normalized_length(proof),
            }
        )
    return found


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rev", required=True)
    parser.add_argument("--count", type=int, default=80)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    files = lean_files(args.rev)
    random.Random(args.seed).shuffle(files)
    picked: list[dict] = []
    with ThreadPoolExecutor(16) as pool:
        for batch_start in range(0, len(files), 64):
            batch = files[batch_start : batch_start + 64]
            for path, text in zip(batch, pool.map(lambda p: fetch(args.rev, p), batch)):
                found = candidates(path, text)
                if found:
                    picked.append(random.Random(f"{args.seed}{path}").choice(found))
            if len(picked) >= args.count:
                break
    for candidate in picked[: args.count]:
        candidate["rev"] = args.rev
        print(json.dumps(candidate))


if __name__ == "__main__":
    main()
