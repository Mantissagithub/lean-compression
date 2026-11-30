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
