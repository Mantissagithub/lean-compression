# lean-compression

[![Hugging Face dataset](https://img.shields.io/badge/Hugging%20Face-lean--compression--tauceti-FFD21E?logo=huggingface&logoColor=000)](https://huggingface.co/datasets/Pradheep1647/lean-compression-tauceti)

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

## Whole-file dataset

[![Hugging Face dataset](https://img.shields.io/badge/Hugging%20Face-lean--compression--tauceti-FFD21E?logo=huggingface&logoColor=000)](https://huggingface.co/datasets/Pradheep1647/lean-compression-tauceti)

The harder version of the task gives the model a whole file to shorten.
[`Pradheep1647/lean-compression-tauceti`](https://huggingface.co/datasets/Pradheep1647/lean-compression-tauceti)
holds 52 Tau Ceti files (599 public theorems), each cut into frozen text (definitions, imports,
each public theorem's docstring, attributes and statement) and free text (proofs, and private
theorems, which may be merged or deleted), with the file's heartbeat count. Its dataset card is
`hf/README.md`, kept out of git and uploaded to the dataset repo. Made with:

```bash
uv run generator/select_files.py --rev 75c8aed5fea63047615a25a9763fd5b68a86e891 --paths paths.json > files.jsonl
uv run generator/measure_files.py files.jsonl \
  --image prime/pradheep/lean-compression:tauceti-75c8aed5fe-bc9a037b4d > file_tasks.jsonl
```

The whole-file grader is in progress.
