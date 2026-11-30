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
