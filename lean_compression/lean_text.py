"""text helpers the generator and grading share, so both measure a proof the same way."""

from __future__ import annotations

import re

COUNT_HEARTBEATS = "Mathlib.Util.CountHeartbeats"


def strip_comments(code: str) -> str:
    code = re.sub(r"/-.*?-/", " ", code, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", " ", code)


def normalized_length(code: str) -> int:
    """the length the score compares: comments gone, every run of whitespace one space."""
    return len(" ".join(strip_comments(code).split()))


def with_import(prefix: str, module: str) -> str:
    """the prefix with one more import after its last one (imports have to stay at the top)."""
    lines = prefix.splitlines(keepends=True)
    last = max(i for i, line in enumerate(lines) if re.match(r"(?:public\s+)?import\s", line))
    return "".join(lines[: last + 1] + [f"import {module}\n"] + lines[last + 1 :])


def heartbeats_file(prefix: str, statement: str, proof: str, theorem: str) -> str:
    """the theorem under `#count_heartbeats in`, then `#print axioms` on its full name."""
    return (
        with_import(prefix, COUNT_HEARTBEATS)
        + "#count_heartbeats in\n"
        + statement
        + ":="
        + proof
        + f"\n\n#print axioms {theorem}\n"
    )


def _after_imports(text: str, insert: str) -> str:
    lines = text.splitlines(keepends=True)
    last = max(
        i for i, line in enumerate(lines) if re.match(r"(?:public\s+)?(?:meta\s+)?import\s", line)
    )
    return "".join(lines[: last + 1] + [insert] + lines[last + 1 :])


_HEARTBEAT_MARK = '#eval show IO Unit from do IO.println s!"HB_{} {{← IO.getNumHeartbeats}}"\n'

# after the file: every public theorem it declares, with the axioms it depends on
_PUBLIC_PROBE = """
open Lean Elab Command in
#eval show CommandElabM Unit from do
  for (name, info) in (← getEnv).constants.map₂.toList do
    if info matches .thmInfo _ && !isPrivateName name && !name.isInternalDetail then
      let axioms ← liftCoreM <| collectAxioms name
      IO.println s!"PUBLIC_THM {name} AXIOMS {axioms.toList}"
"""


def whole_file_probe(text: str) -> str:
    """the file with its whole heartbeat count (synchronous elaboration, so proofs on other threads
    don't go uncounted; HB_START after the imports, HB_END at the end), then its public theorems."""
    marked = _after_imports(
        text, "\nset_option Elab.async false\n" + _HEARTBEAT_MARK.format("START")
    )
    return marked + "\n" + _HEARTBEAT_MARK.format("END") + _PUBLIC_PROBE


def free_pieces(text: str, frozen: list[str]) -> list[str] | None:
    """the text around the frozen pieces, which must all appear in order; None if one doesn't."""
    pieces, at = [], 0
    for piece in frozen:
        found = text.find(piece, at)
        if found < 0:
            return None
        pieces.append(text[at:found])
        at = found + len(piece)
    return [*pieces, text[at:]]


def free_length(text: str, frozen: list[str]) -> int | None:
    pieces = free_pieces(text, frozen)
    return None if pieces is None else sum(normalized_length(p) for p in pieces)


def in_comment(lines: list[str]) -> list[bool]:
    """for each line, whether it starts inside a `/- ... -/` comment or docstring (a docstring line
    can begin with the word `theorem`)."""
    inside = []
    depth = 0
    for line in lines:
        inside.append(depth > 0)
        depth = max(depth + line.count("/-") - line.count("-/"), 0)
    return inside


# what may start a new top-level line in free text: a private theorem (with its attributes,
# docstring and `... in` lines), a local attribute, or a comment. anything else (a public theorem, a
# definition, a global attribute, an instance) would change how other files see this one
FREE_COMMAND = re.compile(
    r"(?:@\[[^\]]*\]\s*)*(?:(?:protected|nonrec|noncomputable)\s+)*private\s+(?:theorem|lemma)\b"
    r"|(?:set_option|omit|include)\s.*\sin\s*$"
    r"|attribute\s+\[local\b"
    r"|@\[|/-|--"
)


def free_commands_ok(text: str, frozen: list[str]) -> bool:
    """whether every top-level line the free text starts is one `FREE_COMMAND` allows."""
    pieces = free_pieces(text, frozen)
    if pieces is None:
        return False
    for piece in pieces:
        # a piece's first line continues the frozen text before it (a proof after `:=`)
        lines = piece.split("\n")[1:]
        commented = in_comment(lines)
        for line, inside in zip(lines, commented):
            if line and not line[0].isspace() and not inside and not FREE_COMMAND.match(line):
                return False
    return True
