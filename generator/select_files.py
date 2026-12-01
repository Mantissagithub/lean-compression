"""Cut whole files into frozen and free text, for the whole-file task.

The model may rewrite everything free and nothing frozen:
  frozen: everything that is not a theorem (imports, `open`, `variable`, namespaces, definitions,
          instances, structures, notation), and each public theorem's header (docstring,
          attributes, statement, up to its `:=`). A definition fixes what a statement means and an
          attribute changes how other files see a theorem, so neither may move.
  free:   each public theorem's proof, and every private theorem whole (no other file sees it, so it
          may be rewritten, merged or deleted).
Public is Lean's module-system sense: inside a `public section` and not marked `private`.
`measure_files.py` checks this list against what Lean itself says before a file becomes a task.

Run: uv run generator/select_files.py --rev SHA --paths paths.json > files.jsonl
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lean_compression.lean_text import free_length, normalized_length  # noqa: E402

# the theorem-level helpers live in select.py (loaded by path: `select` is a stdlib module name)
_spec = importlib.util.spec_from_file_location("theorem_select", ROOT / "generator" / "select.py")
theorem_select = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(theorem_select)

MODIFIERS = r"(?:(?:private|protected|noncomputable|public|nonrec|partial|unsafe|scoped|local)\s+)*"
DECLARATION = re.compile(
    rf"^(?:@\[[^\]]*\]\s*)?{MODIFIERS}"
    r"(theorem|lemma|def|abbrev|instance|structure|class|inductive|opaque|axiom|example|notation"
    r"|infix|infixl|infixr|prefix|postfix|macro|macro_rules|syntax|elab|irreducible_def|alias)\b"
)
THEOREM_NAME = re.compile(rf"^(?:@\[[^\]]*\]\s*)?{MODIFIERS}(?:theorem|lemma)\s+([^\s:({{\[]+)")
PUBLIC_SECTION = re.compile(r"^(?:@\[[^\]]*\]\s*)?public\s+(?:noncomputable\s+)?section\b")
# files whose declarations don't sit one per top-level block
UNSUPPORTED = re.compile(r"^mutual\b", re.MULTILINE)

MIN_LINES, MAX_LINES, MIN_THEOREMS = 100, 600, 3


def block_end(lines: list[str], i: int) -> int:
    """one past the declaration's last line: the next line at column 0, blank lines dropped."""
    end = i + 1
    while end < len(lines) and (not lines[end].strip() or lines[end][0].isspace()):
        end += 1
    while not lines[end - 1].strip():
        end -= 1
    return end


def in_public_section(lines: list[str]) -> bool:
    """whether a `public section` is open after these lines (sections and namespaces nest)."""
    stack: list[bool] = []
    for line in lines:
        if theorem_select.NAMESPACE.match(line):
            stack.extend([False] * len(line.split()[1].split(".")))
        elif theorem_select.SECTION.match(line):
            stack.append(bool(PUBLIC_SECTION.match(line)))
        elif m := theorem_select.END.match(line):
            depth = len(m.group(1).split(".")) if m.group(1) else 1
            del stack[len(stack) - depth :]
    return any(stack)


def cut(text: str) -> dict | None:
    """the file as alternating frozen and free pieces, or None if it doesn't fit the task."""
    lines = text.splitlines()
    if UNSUPPORTED.search(text) or not MIN_LINES <= len(lines) <= MAX_LINES:
        return None
    pieces: list[tuple[str, str]] = []  # (kind, text), kind "frozen" or "free"
    public: list[str] = []
    commented = theorem_select.in_comment(lines)
    cursor = 0
    for i, line in enumerate(lines):
        if i < cursor or commented[i] or not DECLARATION.match(line):
            continue
        start = theorem_select.declaration_start(lines, i)
        end = block_end(lines, i)
        name = THEOREM_NAME.match(line)
        if name is None:
            continue  # not a theorem: stays inside the frozen text around it
        block = "\n".join(lines[start:end])
        private = re.match(rf"^(?:@\[[^\]]*\]\s*)?{MODIFIERS}", line).group(0).find("private") >= 0
        is_public = not private and in_public_section(lines[:start])
        pieces.append(("frozen", "\n".join(lines[cursor:start])))
        if is_public:
            split = theorem_select.split_statement(block)
            if split is None:
                pieces.append(("frozen", block))  # no `:=` to cut at (pattern-matching proof)
            else:
                header, proof = split
                pieces.append(("frozen", header + ":="))
                pieces.append(("free", proof))
            short = name.group(1)
            public.append(
                short.removeprefix("_root_.")
                if short.startswith("_root_.")
                else ".".join([*theorem_select.scope_names(lines[:start]), short])
            )
        else:
            pieces.append(("free", block))
        cursor = end
    pieces.append(("frozen", "\n".join(lines[cursor:])))
    if len(public) < MIN_THEOREMS:
        return None
    frozen = [p.strip() for kind, p in pieces if kind == "frozen" and p.strip()]
    return {
        "public_theorems": public,
        "frozen": frozen,
        # measured the way grading measures a submission: the text around the frozen pieces
        "free_length": free_length(text, frozen),
        "file_length": normalized_length(text),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rev", required=True)
    parser.add_argument("--paths", required=True, help="a json list of file paths in the repo")
    args = parser.parse_args()
    for path in json.loads(Path(args.paths).read_text()):
        text = theorem_select.fetch(args.rev, path)
        if (parts := cut(text)) is None:
            print(f"skipped {path}", file=sys.stderr)
            continue
        module = path.removesuffix(".lean").replace("/", ".")
        print(
            json.dumps(
                {
                    "id": module,
                    "repo": theorem_select.REPO,
                    "rev": args.rev,
                    "path": path,
                    "module": module,
                    "file": text,
                    **parts,
                }
            )
        )


if __name__ == "__main__":
    main()
