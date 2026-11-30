# lean-compression

An RL environment where a model gets a Lean theorem with its existing proof and has to make the proof
shorter.

## Grading

1. `lake comparator --paranoid` (built into Lean since v4.35): the statement is unchanged, no axiom
   beyond `propext`, `Quot.sound` and `Classical.choice`, and Lean's kernel plus nanoda, lean4lean,
   con-leche and con-ron all accept the proof.
2. The proof may use at most 2x the original's heartbeats.
3. Score: `1 - new_length / original_length`, clipped at 0, with length counted on the proof after
   comments are stripped and whitespace collapsed.

## Sandbox images

One image per Lean project at a pinned commit (Lean >= 4.35, for `lake comparator`), with the
modules the tasks need already built:

```bash
uv run images/build.py --repo https://github.com/TauCetiProject/TauCeti \
  --rev 75c8aed5fea63047615a25a9763fd5b68a86e891 --module TauCeti.FieldTheory.Trace
```

Add `--dry-run` to print the Dockerfile without building.

## Tasks

`lean_compression/tasks.jsonl` holds 50 theorems from Tau Ceti at `75c8aed`, made in two steps:

```bash
uv run generator/select.py --rev 75c8aed5fea63047615a25a9763fd5b68a86e891 > candidates.jsonl
uv run images/build.py --repo https://github.com/TauCetiProject/TauCeti \
  --rev 75c8aed5fea63047615a25a9763fd5b68a86e891 --module <each candidate's module> ...
uv run generator/measure.py candidates.jsonl \
  --image prime/pradheep/lean-compression:tauceti-75c8aed5fe-bc9a037b4d > lean_compression/tasks.jsonl
```

`select.py` takes one tactic proof of 10 to 80 lines per file. `measure.py` compiles each in a
sandbox, records its heartbeats with `#count_heartbeats in`, and drops any that don't compile, use
non-standard axioms, or close by plain automation (`grind`, `simp_all`, `aesop`).
